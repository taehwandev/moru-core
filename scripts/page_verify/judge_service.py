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


def _native_archive(rows, ensure_ascii):
    if type(rows) is not list or not 1024 <= len(rows) <= 4096 or not verify.NativeProbe.available():
        return None
    shape = _archive_shape(rows[0])
    if not shape or any(_archive_shape(row) != shape for row in rows):
        return None
    reply = verify.NativeProbe.request("--completion-probe", "page-verify-output",
                                       {"mode": "archive_row", "shape": shape})
    if type(reply) is not dict or set(reply) != {"row"}:
        return None
    layout = reply["row"]
    # Only punctuation and anonymous slots are allowed. Prove exact indentation
    # and field order once with a tiny local sample before formatting real rows.
    if type(layout) is not str or len(layout) > 4096 or set(layout) - set(" \n{}[]:,\0"):
        return None
    sample = {str(i): "" if n is None else [""] * n for i, n in enumerate(shape)}
    fields = _archive_fields(sample, json.encoder.encode_basestring_ascii)
    template = layout.replace("\0", "%s")
    if layout.count("\0") != len(fields) or template % fields != json.dumps([sample], indent=2)[2:-2]:
        return None
    quote = json.encoder.encode_basestring_ascii if ensure_ascii else json.encoder.encode_basestring
    chunks = ["[\n"]
    for row in rows:
        chunks.append(template % _archive_fields(row, quote))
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
            if self.headers.get("Authorization") != f"Bearer {token}":
                return self.reply(401, {"error": "unauthorized"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                return self.reply(413, {"error": "body size not accepted"})
            try:
                body = json.loads(self.rfile.read(length))
                if self.path == "/derive":
                    return self.reply(200, {"items": derive(str(body["request"]))})
                if self.path == "/judge":
                    results = judge(body["items"], body["evidence"], body["images"])
                    results = verify._judge_code_into(
                        results, body["items"], str(body.get("source") or ""), ask=verify.chat)
                    if keep_dir is not None:
                        keep_round(keep_dir, body, results)
                    return self.reply(200, {"results": results})
                if self.path == "/state":
                    key = str(body["key"])[:200]
                    if body.get("op") == "put":
                        value = body.get("value")
                        if value is None:
                            STATE.pop(key, None)
                        elif isinstance(value, dict) and (key in STATE or len(STATE) < MAX_STATE_KEYS):
                            STATE[key] = value
                        return self.reply(200, {"ok": True})
                    return self.reply(200, {"value": STATE.get(key)})
                return self.reply(404, {"error": "unknown path"})
            except Exception as error:  # noqa: BLE001 - report, never crash the service
                return self.reply(500, {"error": f"{type(error).__name__}: {str(error)[:200]}"})

    return Handler


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--token-file", help="file holding the bearer token (default: MORU_VERIFY_JUDGE_TOKEN); never pass the token as an argument")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--keep-dir", help="keep a copy of every judged round here (service side, outside the agent's reach)")
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args(argv)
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
