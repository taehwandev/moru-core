#!/usr/bin/env python3
"""A small HTTP service that derives checklists and judges evidence, holding the model key.

The agent session that builds a page must not be able to read the provider key, so
the session sends its request and its observation evidence here and gets items and
verdicts back. The judge is whatever the person starting the service chose (MORU_VERIFY_BACKEND or
~/.moru/verify.json); there is no default and the service refuses to start without a choice. With
the openrouter backend the key stays in this process, every request spends money, and
MORU_VERIFY_ALLOW_PAID=1 must also be set.

POST /derive  {"request": str}                       -> {"items": [...]}
POST /state   {"op": "get"|"put", "key": str, "value": dict|null}  -> {"value": ...}
POST /judge   {"items": [...], "evidence": {...}, "source": "<line-numbered code>",
               "images": {"<file>": "<base64 jpeg>"}} -> {"results": [...]}

Requests need ``Authorization: Bearer <token>``; the token is read from a file or the environment, never an argument (it would show in process lists). The token only limits who may spend
the key; it is not the key.
"""

from __future__ import annotations

import argparse
import base64
import functools
import hmac
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify  # noqa: E402

MAX_BODY_BYTES = 40 * 1024 * 1024
MAX_STATE_KEYS = 256
STATE: dict[str, dict] = {}  # hook state kept here so the checked session cannot rewrite its own rounds


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_judge_policy(operation: str, payload: dict, fallback: dict, *, native: bool = True) -> dict:
    if not native or not verify.NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = verify.NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_parse_policy_python(argv: list[str]) -> dict:
    empty = lambda st, act, err=None: {
        "status": st, "action": act, "token_file": None, "port": None, "keep_dir": None, "bind": None, "error": err,
    }
    token_file = keep_dir = None
    port, bind, idx = 8765, "127.0.0.1", 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("-h", "--help"):
            return empty("help", "help")
        flag, inline = tok.split("=", 1) if "=" in tok else (tok, None)
        if flag not in ("--token-file", "--port", "--keep-dir", "--bind"):
            return empty("error", "unrecognized_option", f"unrecognized arguments: {' '.join(argv[idx:])}")
        if inline is not None:
            val, idx = inline, idx + 1
        elif idx + 1 < len(argv):
            val, idx = argv[idx + 1], idx + 2
        else:
            return empty("error", "missing_value", f"argument {flag}: expected one argument")
        if flag == "--token-file":
            token_file = val
        elif flag == "--keep-dir":
            keep_dir = val
        elif flag == "--bind":
            bind = val
        elif flag == "--port":
            try:
                port = int(val.strip())
            except ValueError:
                return empty("error", "invalid_port", f"argument --port: invalid int value: '{val}'")
            if not 0 <= port <= 65535:
                return empty("error", "invalid_port", "argument --port: must be between 0 and 65535")
    return {"status": "ok", "action": "run", "token_file": token_file,
            "port": port, "keep_dir": keep_dir, "bind": bind, "error": None}


def _cli_parse_policy(argv: list[str], *, native: bool = True) -> dict:
    payload = {"argv": list(argv)}
    return _exact_judge_policy("judge-service-cli-parse", payload, _cli_parse_policy_python(payload["argv"]), native=native)


def _request_guard_policy_python(payload: dict) -> dict:
    if not payload["auth_matched"]:
        return {"allowed": False, "status": 401, "error": "unauthorized", "route": None}
    length, limit = payload["content_length"], int(payload["max_body_bytes"])
    if length is None or length <= 0 or length > limit:
        return {"allowed": False, "status": 413, "error": "body size not accepted", "route": None}
    routes = {"/derive": "derive", "/judge": "judge", "/state": "state"}
    route = routes.get(payload["path"])
    if route is None:
        return {"allowed": False, "status": 404, "error": "unknown path", "route": None}
    return {"allowed": True, "status": 200, "error": None, "route": route}


def _request_guard_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_judge_policy("judge-service-request-guard", payload, _request_guard_policy_python(payload), native=native)


def _state_policy_python(payload: dict) -> dict:
    key = payload["raw_key"][:200]
    if (payload.get("op") or "") == "put":
        if payload["value_is_null"]:
            action = "delete"
        elif payload["value_is_dict"] and (payload["key_exists"] or payload["state_len"] < payload["max_keys"]):
            action = "set"
        else:
            action = "noop"
        return {"key": key, "action": action, "response_status": 200, "response_kind": "ok"}
    return {"key": key, "action": "get", "response_status": 200, "response_kind": "value"}


def _state_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_judge_policy("judge-service-state-policy", payload, _state_policy_python(payload), native=native)


def _response_policy_python(mode: str, payload: dict) -> dict:
    if mode == "keep_plan":
        safe, rejected = [], []
        for raw in payload["image_names"]:
            name = Path(raw).name
            if name and name not in (".", ".."):
                safe.append(name)
            else:
                rejected.append(raw)
        return {
            "safe_images": safe, "rejected_images": rejected,
            "items_archive_eligible": 1024 <= int(payload["items_count"]) <= 4096,
            "results_archive_eligible": 1024 <= int(payload["results_count"]) <= 4096,
        }
    if mode == "error_response":
        return {"status": 500, "body": {"error": f"{payload['error_type']}: {payload['error_message'][:200]}"}}
    raise ValueError(f"unsupported judge response mode: {mode}")


def _response_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_judge_policy(
        "judge-service-response-policy", {"mode": mode, **payload},
        _response_policy_python(mode, payload), native=native,
    )


def _archive_shape(row):
    """Expose only the ordered widths of a plain JSON row, never field names or values."""
    if type(row) is not dict or not 1 <= len(row) <= 16:
        return None
    shape = []
    for key, value in row.items():
        if type(key) is not str:
            return None
        if type(value) is str:
            shape.append(None)
        elif type(value) is list and len(value) <= 16 and all(type(v) is str for v in value):
            shape.append(len(value))
        else:
            return None
    return shape


def _archive_fields(row, quote):
    fields = []
    for key, value in row.items():
        fields.append(quote(key))
        if type(value) is str:
            fields.append(quote(value))
        else:
            fields.extend(map(quote, value))
    return tuple(fields)


def _archive_template(shape, layout):
    # Only punctuation and anonymous slots are allowed. Prove exact indentation
    # and field order once with a tiny local sample before formatting real rows.
    if type(layout) is not str or len(layout) > 4096 or set(layout) - set(" \n{}[]:,\0"):
        return None
    sample = {str(i): "" if n is None else [""] * n for i, n in enumerate(shape)}
    fields = _archive_fields(sample, json.encoder.encode_basestring_ascii)
    template = layout.replace("\0", "%s")
    if layout.count("\0") != len(fields) or template % fields != json.dumps([sample], indent=2)[2:-2]:
        return None
    return template


def _archive_layouts(shapes):
    if len(shapes) == 1:
        reply = verify.NativeProbe.request("--completion-probe", "page-verify-output",
                                           {"mode": "archive_row", "shape": shapes[0]})
        return [reply["row"]] if type(reply) is dict and set(reply) == {"row"} else None
    reply = verify.NativeProbe.request("--completion-probe", "judge-archive-layouts", {"shapes": shapes})
    if type(reply) is dict and set(reply) == {"layouts"} and type(reply["layouts"]) is list:
        return reply["layouts"]
    return None


def _native_archive(rows, ensure_ascii):
    if type(rows) is not list or not 1024 <= len(rows) <= 4096 or not verify.NativeProbe.available():
        return None
    counts = {}
    order = []
    for row in rows:
        shape = tuple(_archive_shape(row) or ())
        if not shape:
            return None
        counts[shape] = counts.get(shape, 0) + 1
        if len(counts) > 8:
            return None
        order.append(shape)
    if min(counts.values()) < 2:
        return None
    try:
        layouts = _archive_layouts([list(shape) for shape in counts])
    except (OSError, ValueError, RuntimeError):
        return None
    if not layouts or len(layouts) != len(counts):
        return None
    templates = {shape: _archive_template(shape, layout) for shape, layout in zip(counts, layouts)}
    if None in templates.values():
        return None
    quote = json.encoder.encode_basestring_ascii if ensure_ascii else json.encoder.encode_basestring
    chunks = ["[\n"]
    for row, shape in zip(rows, order):
        chunks.append(templates[shape] % _archive_fields(row, quote))
        chunks.append(",\n")
    chunks[-1] = "\n]"
    return "".join(chunks)


def _archive_text(rows, *, ensure_ascii=True):
    text = _native_archive(rows, ensure_ascii)
    return text if text is not None else json.dumps(rows, indent=2, ensure_ascii=ensure_ascii)


def keep_round(keep_dir: Path, body: dict, results: list) -> None:
    """A copy of what one judgement saw and answered, on the service side, for the people running the check."""

    folder = keep_dir / time.strftime("%Y%m%dT%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in (body.get("images") or {}).items():
        (folder / Path(name).name).write_bytes(base64.b64decode(data))
    (folder / "evidence.json").write_text(json.dumps(body.get("evidence"), indent=2), encoding="utf-8")
    (folder / "items.json").write_text(_archive_text(body.get("items")), encoding="utf-8")
    (folder / "results.json").write_text(_archive_text(results, ensure_ascii=False), encoding="utf-8")


@functools.lru_cache(maxsize=4)
def _success_envelope(kind: str) -> tuple[int, str]:
    # Cache only fixed protocol metadata, never checklist, verdict or state data.
    fields = {"derive": "items", "judge": "results", "state_ack": "ok", "state_read": "value"}
    envelope = _exact_judge_policy(
        "judge-service-envelope", {"kind": kind}, {"status": 200, "field": fields[kind]},
    )
    return envelope["status"], envelope["field"]


def _success_response(kind: str, value) -> tuple[int, dict]:
    status, field = _success_envelope(kind)
    return status, {field: value}


def make_handler(token: str, *, derive=None, judge=None, keep_dir: Path | None = None):
    derive = derive or verify.derive_checklist
    judge = judge or verify.judge_loaded

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D102 - keep the key holder's console quiet
            return

        def reply(self, status: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):  # noqa: N802 - http.server API
            auth = self.headers.get("Authorization")
            auth_ok = isinstance(auth, str) and hmac.compare_digest(auth, f"Bearer {token}")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = None
            guard = _request_guard_policy({
                "auth_matched": auth_ok, "content_length": length, "path": self.path, "max_body_bytes": MAX_BODY_BYTES,
            }, native=False)
            if not guard["allowed"]:
                return self.reply(guard["status"], {"error": guard["error"]})
            try:
                body = json.loads(self.rfile.read(length))
                if guard["route"] == "derive":
                    return self.reply(*_success_response("derive", derive(str(body["request"]))))
                if guard["route"] == "judge":
                    results = judge(body["items"], body["evidence"], body["images"])
                    results = verify._judge_code_into(
                        results, body["items"], str(body.get("source") or ""), ask=verify.chat)
                    if keep_dir is not None:
                        keep_round(keep_dir, body, results)
                    return self.reply(*_success_response("judge", results))
                if guard["route"] == "state":
                    raw_key, value = str(body["key"]), body.get("value")
                    decision = _state_policy({
                        "op": body.get("op"), "raw_key": raw_key, "value_is_null": value is None,
                        "value_is_dict": isinstance(value, dict), "key_exists": raw_key[:200] in STATE,
                        "state_len": len(STATE), "max_keys": MAX_STATE_KEYS,
                    }, native=False)
                    if decision["action"] == "delete":
                        STATE.pop(decision["key"], None)
                    elif decision["action"] == "set":
                        STATE[decision["key"]] = value
                    if decision["response_kind"] == "ok":
                        return self.reply(*_success_response("state_ack", True))
                    return self.reply(*_success_response("state_read", STATE.get(decision["key"])))
                return self.reply(404, {"error": "unknown path"})
            except Exception as error:  # noqa: BLE001 - report, never crash the service
                err = _response_policy("error_response", {
                    "error_type": type(error).__name__, "error_message": str(error),
                }, native=False)
                return self.reply(err["status"], err["body"])

    return Handler


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--token-file", help="file holding the bearer token (default: MORU_VERIFY_JUDGE_TOKEN); never pass the token as an argument")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--keep-dir", help="keep a copy of every judged round here (service side, outside the agent's reach)")
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args(argv)
    _cli_parse_policy(argv, native=False)
    verify.require_backend()  # fail now: no codex CLI, or a paid backend that was not allowed on purpose
    token = (Path(args.token_file).read_text().strip() if args.token_file else os.environ.get("MORU_VERIFY_JUDGE_TOKEN", ""))
    if not token:
        parser.error("set --token-file or MORU_VERIFY_JUDGE_TOKEN")
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(token, keep_dir=Path(args.keep_dir) if args.keep_dir else None))
    print(f"judge service on {args.bind}:{args.port}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
