"""The judge backend for page verification: which model answers, and the paid-call gate."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from support.native_probe_transport import NativeProbe  # noqa: E402
from support.provider_http import open_provider_request  # noqa: E402

_LOOPBACK_HOSTS = frozenset(("127.0.0.1", "localhost", "::1", "host.docker.internal"))
_URL_ERROR = "MORU_VERIFY_JUDGE_URL must be https, or http on a loopback or container-host name"


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_page_verify_policy(operation: str, payload: dict, fallback: dict, *, native: bool = True) -> dict:
    if not native or not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_parse_policy_python(argv: list[str]) -> dict:
    err = lambda act, msg: {
        "status": "error", "action": act, "url": None, "request": None, "out": None,
        "viewport": None, "seconds": None, "checklist": None, "error": msg,
    }
    url = req = out = checklist = None
    viewport, seconds, idx = "desktop", 75, 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("-h", "--help"):
            return {"status": "help", "action": "help", "url": None, "request": None, "out": None,
                    "viewport": None, "seconds": None, "checklist": None, "error": None}
        flag, inline = tok.split("=", 1) if "=" in tok else (tok, None)
        if flag not in ("--url", "--request", "--out", "--viewport", "--seconds", "--checklist"):
            return err("unrecognized_option", f"unrecognized arguments: {' '.join(argv[idx:])}")
        if inline is not None:
            val, idx = inline, idx + 1
        elif idx + 1 < len(argv):
            val, idx = argv[idx + 1], idx + 2
        else:
            return err("missing_value", f"argument {flag}: expected one argument")
        if flag == "--url":
            url = val
        elif flag == "--request":
            req = val
        elif flag == "--out":
            out = val
        elif flag == "--checklist":
            checklist = val
        elif flag == "--viewport":
            if val not in ("desktop", "mobile"):
                return err("invalid_viewport", f"argument --viewport: invalid choice: '{val}' (choose from 'desktop', 'mobile')")
            viewport = val
        elif flag == "--seconds":
            try:
                seconds = int(val.strip())
            except ValueError:
                return err("invalid_seconds", f"argument --seconds: invalid int value: '{val}'")
    missing = [n for n, v in (("--url", url), ("--request", req), ("--out", out)) if v is None]
    if missing:
        return err("missing_required", f"the following arguments are required: {', '.join(missing)}")
    return {"status": "ok", "action": "run", "url": url, "request": req, "out": out,
            "viewport": viewport, "seconds": seconds, "checklist": checklist, "error": None}


def _cli_parse_policy(argv: list[str], *, native: bool = True) -> dict:
    payload = {"argv": list(argv)}
    return _exact_page_verify_policy("page-verify-cli-parse", payload, _cli_parse_policy_python(payload["argv"]), native=native)


def _remote_url_policy_python(base_url: str, path: str) -> dict:
    trimmed = base_url.rstrip("/")
    bad = lambda s: any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in s)
    if not trimmed or not path.startswith("/") or bad(trimmed) or bad(path) or "://" not in trimmed:
        return {"allowed": False, "endpoint": None, "scheme": None, "hostname": None, "error": _URL_ERROR}
    parts = urllib.parse.urlsplit(trimmed)
    scheme, host = parts.scheme.lower(), parts.hostname.lower() if parts.hostname else None
    allowed = host is not None and (scheme == "https" or (scheme == "http" and host in _LOOPBACK_HOSTS))
    if not allowed:
        return {"allowed": False, "endpoint": None, "scheme": scheme, "hostname": host, "error": _URL_ERROR}
    return {"allowed": True, "endpoint": trimmed + path, "scheme": scheme, "hostname": host, "error": None}


def _remote_url_policy(base_url: str, path: str, *, native: bool = True) -> dict:
    return _exact_page_verify_policy(
        "page-verify-remote-url-guard", {"base_url": base_url, "path": path},
        _remote_url_policy_python(base_url, path), native=native,
    )


def _backend_policy_python(payload: dict) -> dict:
    pick = lambda ek, sk, d: payload[ek].strip() or payload[sk] or d
    raw = pick("env_backend", "saved_backend", "none")
    chosen = raw if raw in BACKENDS else "none"
    model, effort = pick("env_model", "saved_model", ""), pick("env_effort", "saved_effort", "medium")
    judge_url, allow_paid = payload["judge_url"], payload["allow_paid"].strip() == "1"
    codex_ok, has_key = bool(payload["codex_available"]), bool(payload["has_api_key"])
    configured = bool(judge_url) or chosen != "none"
    can = (True if judge_url else codex_ok if chosen == "codex"
           else (allow_paid and has_key) if chosen == "openrouter" else False)
    req_err = (
        "no judge is configured: set MORU_VERIFY_BACKEND or ~/.moru/verify.json" if chosen == "none" else
        f"paid model calls are off; set {ALLOW_PAID_ENV}=1 to allow them for this run"
        if chosen == "openrouter" and not allow_paid else
        "OPENROUTER_API_KEY is not set and ~/.moru/research.env has none"
        if chosen == "openrouter" and not has_key else
        "the local codex CLI is not installed or not on PATH" if chosen == "codex" and not codex_ok else None
    )
    return {"backend": chosen, "model": model, "effort": effort, "paid_calls_allowed": allow_paid,
            "judge_configured": configured, "can_judge": can, "require_error": req_err}


def _backend_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_page_verify_policy("page-verify-backend-policy", payload, _backend_policy_python(payload), native=native)


def _effect_record_policy_python(payload: dict) -> dict:
    c = payload["counts"]
    p, ct, u, uc = int(c["pass"]), int(c["contradicted"]), int(c["unverified"]), int(c["unchecked"])
    total = p + ct + u + uc
    all_unv = total > 0 and u == total
    has_obs = bool(payload["has_observer_error"])
    exit_status = int(ct > 0 or has_obs or all_unv)
    stage = (
        "blocked_contradicted" if ct > 0 else "observer_failed" if has_obs else "all_unverified" if all_unv else
        "unverified_only" if u > 0 else "unchecked_only" if uc > 0 else "clean_pass"
    )
    entry = {"at": payload["at"], "judged": bool(payload["judged"]),
             "backend": payload["backend"] if payload["judged"] else "none", "model": payload["model"],
             "seconds": int(payload["seconds"]),
             "counts": {"pass": p, "contradicted": ct, "unverified": u, "unchecked": uc},
             "failing": list(payload["failing"])}
    return {"entry": entry, "outcome_stage": stage, "exit_status": exit_status}


def _effect_record_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_page_verify_policy("page-verify-effect-record", payload, _effect_record_policy_python(payload), native=native)


ALLOW_PAID_ENV = "MORU_VERIFY_ALLOW_PAID"


def paid_calls_allowed() -> bool:
    """Paid model calls happen only when the person running the check turned them on, never because a key exists."""

    return os.environ.get(ALLOW_PAID_ENV, "").strip() == "1"


def require_paid_calls() -> None:
    if not paid_calls_allowed():
        raise RuntimeError(f"paid model calls are off; set {ALLOW_PAID_ENV}=1 to allow them for this run")


def api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        env = Path.home() / ".moru" / "research.env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                match = re.match(r"\s*(?:export\s+)?OPENROUTER_API_KEY\s*=\s*(.+)", line)
                if match:
                    key = match.group(1).strip().strip("\"'")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set and ~/.moru/research.env has none")
    return key


# The judge runs on the local Codex CLI by default: it is a different model from the one that built the page,
# it uses the person's own Codex plan, and nothing is billed per call. OpenRouter is opt-in on top of that.
CODEX_DEFAULT_MODEL = "gpt-6.1-terra"
CODEX_TIMEOUT_SECONDS = 600
CODEX_ANSWER_RULE = ("\n\nAnswer from this prompt and the attached images only. Do not run commands, read files or use "
                     "any tool. Reply with the requested JSON only.")
BACKENDS = ("none", "codex", "openrouter")


def _backend_inputs(*, check_codex: bool = False, check_key: bool = False) -> dict:
    path = Path(os.environ.get("MORU_VERIFY_CONFIG") or Path.home() / ".moru" / "verify.json")
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    has_key = False
    if check_key:
        try:
            api_key()
            has_key = True
        except RuntimeError:
            has_key = False
    return {
        "env_backend": os.environ.get("MORU_VERIFY_BACKEND", ""),
        "env_model": os.environ.get("MORU_VERIFY_MODEL", ""),
        "env_effort": os.environ.get("MORU_VERIFY_EFFORT", ""),
        "saved_backend": str(saved.get("backend") or ""),
        "saved_model": str(saved.get("model") or ""),
        "saved_effort": str(saved.get("effort") or ""),
        "judge_url": os.environ.get("MORU_VERIFY_JUDGE_URL", ""),
        "allow_paid": os.environ.get(ALLOW_PAID_ENV, ""),
        "codex_available": codex_available() if check_codex else False,
        "has_api_key": has_key,
    }


def judge_settings() -> dict:
    """Which judge to use, chosen by the person running the check and never by a key or a CLI merely being present.

    Order: environment (this run only), then ``~/.moru/verify.json`` (set once, e.g. {"backend": "codex",
    "model": "<cheap model>", "effort": "low"}), then no judge at all. Without a judge only the checks that
    need no model run, and the builder is asked to look at its own page.
    """

    res = _backend_policy(_backend_inputs(), native=False)
    return {"backend": res["backend"], "model": res["model"], "effort": res["effort"]}


def backend() -> str:
    return judge_settings()["backend"]


def judge_configured() -> bool:
    """Whether a model will judge the acceptance items: a judge service, or a backend chosen by the person."""

    return _backend_policy(_backend_inputs(), native=False)["judge_configured"]


def codex_available() -> bool:
    return shutil.which("codex") is not None


def split_content(content: object) -> tuple[str, list[bytes]]:
    """Chat-style content as one prompt text plus the images in order, each marked in the text as [image N]."""

    parts = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    texts, images = [], []
    for part in parts:
        if part.get("type") == "image_url":
            images.append(base64.b64decode(part["image_url"]["url"].split(",", 1)[1]))
            texts.append(f"[image {len(images)}]")
        else:
            texts.append(str(part.get("text", "")))
    return "\n".join(texts), images


def chat_codex(content: object) -> str:
    """One judgement from the local Codex CLI: no tools, no user config, no session kept, images attached."""

    import tempfile

    prompt, images = split_content(content)
    settings = judge_settings()
    with tempfile.TemporaryDirectory(prefix="moru-codex-judge-") as tmp:
        work = Path(tmp)
        command = ["codex", "exec", "--sandbox", "read-only", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                   "--skip-git-repo-check", "-C", str(work), "-m", settings["model"] or CODEX_DEFAULT_MODEL,
                   "-c", f'model_reasoning_effort="{settings["effort"]}"', "-o", str(work / "answer.txt")]
        for number, data in enumerate(images, 1):
            path = work / f"image-{number}.jpg"
            path.write_bytes(data)
            command += ["-i", str(path)]
        done = subprocess.run([*command, "-"], input=prompt + CODEX_ANSWER_RULE, capture_output=True, text=True,
                              timeout=CODEX_TIMEOUT_SECONDS, check=False)
        answer = (work / "answer.txt").read_text(encoding="utf-8") if (work / "answer.txt").is_file() else ""
    if done.returncode != 0 or not answer.strip():
        raise RuntimeError(f"codex judge failed (exit {done.returncode}): {done.stderr.strip()[-200:]}")
    return answer


def require_backend() -> None:
    """Refuse early when the chosen judge cannot run here; paid use must have been allowed on purpose."""

    chosen = backend()
    if chosen == "none":
        raise RuntimeError("no judge is configured: set MORU_VERIFY_BACKEND or ~/.moru/verify.json")
    if chosen == "openrouter":
        require_paid_calls()
        api_key()
    elif not codex_available():
        raise RuntimeError("the local codex CLI is not installed or not on PATH")


def chat(model: str, content: object, *, max_tokens: int = 3000) -> str:
    chosen = backend()
    if chosen == "none":
        raise RuntimeError("no judge is configured: set MORU_VERIFY_BACKEND or ~/.moru/verify.json")
    if chosen == "codex":
        return chat_codex(content)
    require_paid_calls()
    model = judge_settings()["model"] or model
    body = json.dumps({"model": model, "temperature": 0, "max_tokens": max_tokens,
                       "messages": [{"role": "user", "content": content}]}).encode()
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions", data=body,
        headers={"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json",
                 "User-Agent": "moru-page-verify"})
    with open_provider_request(request, timeout=240) as response:
        return json.load(response)["choices"][0]["message"].get("content") or ""


def can_judge() -> bool:
    """Whether a derive-and-judge backend is reachable from this process."""

    if os.environ.get("MORU_VERIFY_JUDGE_URL"):
        return True
    if backend() == "none":
        return False
    if backend() == "codex":
        return codex_available()
    if not paid_calls_allowed():
        return False
    try:
        api_key()
    except RuntimeError:
        return False
    return True
