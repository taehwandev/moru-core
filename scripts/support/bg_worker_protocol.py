#!/usr/bin/env python3
"""Command building and stream-json parsing for tracked background workers.

owner: BgWorkerProtocol; allowed imports: Python stdlib and guarded native JSON probe;
forbidden imports: workflow mutators, subprocess execution, network;
callers/tests: scripts/support/bg_worker.py, scripts/agent_lab_worker.py, support.moru_launcher_check,
tests/test_agent_lab_worker.py, tests/test_bg_worker_moru_launcher.py;
verification: python3 -m unittest tests.test_agent_lab_worker tests.test_bg_worker_moru_launcher.

Managed workers require the `moru` launcher. A deliberate runtime binary override is a raw launch.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
from functools import lru_cache
from pathlib import Path

try:
    from .native_probe_transport import NativeProbe
except ImportError:
    from native_probe_transport import NativeProbe

RUNTIMES = ("claude", "codex", "agy", "grok")
MORU_INSTALL_HINT = (
    "Install moru to start workers with the Moru Core harness: "
    "see https://github.com/getmoru/moru-cli (README, Quick Start)."
)


@lru_cache(maxsize=8)
def _resolve_launcher(explicit: str, home: str, path: str) -> str | None:
    def runnable(candidate: str) -> bool:
        return bool(candidate) and os.path.isfile(candidate) and os.access(candidate, os.X_OK)

    if runnable(explicit):
        return explicit
    local = str(Path(home) / ".local" / "bin" / "moru") if home else ""
    if runnable(local):
        return local
    return shutil.which("moru", path=path) if path else None


def moru_launcher(environ: dict[str, str] | None = None) -> str | None:
    """The `moru` launcher every worker starts through: $MORU_CLI_BIN, else ~/.local/bin/moru, else `moru` on PATH.
    Resolved once per process (per distinct environment); None when it is not installed."""

    env = os.environ if environ is None else environ
    return _resolve_launcher(env.get("MORU_CLI_BIN", "").strip(), env.get("HOME", ""), env.get("PATH", ""))


def require_moru_launcher(environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    reply = NativeProbe.request("--completion-probe", "managed-worker-launcher", {
        "explicit": env.get("MORU_CLI_BIN", "").strip(), "home": env.get("HOME", ""), "path": env.get("PATH", ""),
    })
    if isinstance(reply, dict):
        launcher = reply.get("launcher")
        if isinstance(launcher, str) and Path(launcher).is_absolute():
            return launcher
        if "launcher" in reply and launcher is None:
            raise FileNotFoundError(MORU_INSTALL_HINT)
    launcher = moru_launcher(environ)
    if not launcher:
        raise FileNotFoundError(MORU_INSTALL_HINT)
    return str(Path(launcher).resolve())


def clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[:limit - 3]}..."


def _exact_bg_reply(operation: str, payload: dict, expected: dict) -> dict:
    try:
        reply = NativeProbe.request("--completion-probe", operation, payload)
    except (TypeError, ValueError):
        return expected
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[key]) is type(expected[key]) for key in expected)
    ):
        return reply
    return expected


def resume_command(runtime: str, conversation_id: str | None, launcher: str | None = None) -> str | None:
    expected_cmd = None
    if conversation_id:
        quoted = shlex.quote(conversation_id)
        prefix = f"moru {runtime} -- " if launcher else ""
        if runtime == "claude":
            expected_cmd = f"{prefix or 'claude '}--resume {quoted}"
        elif runtime == "codex":
            expected_cmd = f"{prefix or 'codex '}resume {quoted}"
        elif runtime == "agy":
            expected_cmd = f"{prefix or 'agy '}--conversation {quoted}"
        elif runtime == "grok":
            expected_cmd = f"{prefix or 'grok '}--resume {quoted}"
    verdict = _exact_bg_reply(
        "bg-worker-resume-command",
        {"runtime": runtime, "conversation_id": conversation_id, "has_launcher": bool(launcher)},
        {"command": expected_cmd},
    )
    return verdict["command"]


def build_command(
    runtime: str,
    prompt: str,
    *,
    model: str | None = None,
    conversation_id: str | None = None,
    environ: dict[str, str] | None = None,
) -> tuple[list[str], str | None]:
    """Keep the runtime arguments intact and require the harness for managed launches."""

    env = os.environ if environ is None else environ
    override = env.get(f"MORU_WORKER_BIN_{runtime.upper()}", "").strip()
    cmd, stdin_text = _runtime_command(runtime, prompt, model=model, conversation_id=conversation_id)
    if override:
        return [override, *cmd[1:]], stdin_text
    return [require_moru_launcher(env), runtime, "--harness", "--", *cmd[1:]], stdin_text


def _runtime_command(
    runtime: str,
    prompt: str,
    *,
    model: str | None = None,
    conversation_id: str | None = None,
) -> tuple[list[str], str | None]:
    binary = runtime
    if runtime == "claude":
        # A background worker has no screen to ask on: it runs with full permissions, as codex/agy workers do
        # (owner decision 2026-12-08). Moru's PreToolUse hooks still apply.
        cmd = [binary, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions"]
        if model:
            cmd += ["--model", model]
        if conversation_id:
            cmd += ["--resume", conversation_id]
        return cmd, prompt
    if runtime == "codex":
        # Full access like the claude worker; `exec resume` has no --sandbox flag, so it is set through -c.
        cmd = [binary, "exec"]
        if conversation_id:
            cmd += ["resume", "--json", "-c", 'sandbox_mode="danger-full-access"']
            if model:
                cmd += ["-m", model]
            cmd += [conversation_id, "-"]
        else:
            cmd += ["--json", "--sandbox", "danger-full-access"]
            if model:
                cmd += ["-m", model]
            cmd += ["-"]
        return cmd, prompt
    if runtime == "agy":
        cmd = [binary, "--output-format", "stream-json", "--dangerously-skip-permissions"]
        if model:
            cmd += ["--model", model]
        if conversation_id:
            cmd += ["--conversation", conversation_id]
        cmd.append(f"-p={prompt}")
        return cmd, None
    if runtime == "grok":
        cmd = [binary, "-p", "--always-approve"]
        if model:
            cmd += ["--model", model]
        if conversation_id:
            cmd += ["--resume", conversation_id]
        return cmd, prompt
    raise ValueError(f"Unsupported runtime: {runtime}")


def _parse_stream_reference(runtime: str, line: str, prev_last: str | None) -> dict:
    update: dict = {
        "conversation_id": None, "last_text": None, "result": None,
        "append_plain": None, "denials": None, "step": None,
    }
    try:
        obj = json.loads(line)
    except ValueError:
        if runtime == "grok" and line.strip():
            update["append_plain"] = line
            update["step"] = clip(line, 120)
        return update
    if not isinstance(obj, dict):
        return update
    cid = obj.get("session_id") or obj.get("conversation_id") or obj.get("conversationId") or obj.get("thread_id")
    if isinstance(cid, str) and cid:
        update["conversation_id"] = cid
    if runtime == "agy":
        body = obj.get(str(obj.get("event") or ""))
        if isinstance(body, dict):
            if isinstance(body.get("conversation_id"), str) and body["conversation_id"]:
                update["conversation_id"] = body["conversation_id"]
            if obj.get("event") == "result" and isinstance(body.get("response"), str):
                update["result"] = body["response"]
            elif obj.get("event") == "step_update":
                if body.get("step_type") == "tool" and body.get("tool_name"):
                    update["step"] = clip(str(body["tool_name"]), 120)
                elif body.get("step_type") == "agent_response" and isinstance(body.get("text_delta"), str):
                    combined = (prev_last or "") + body["text_delta"]
                    update["last_text"] = combined
                    update["step"] = clip(combined.splitlines()[0] if combined else "", 120)
        return update
    if runtime == "codex":
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        if obj.get("type") == "item.completed" and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            update["last_text"] = item["text"]
            update["step"] = clip(item["text"].splitlines()[0] if item["text"] else "", 120)
        elif obj.get("type") == "item.started" and item.get("type"):
            update["step"] = clip(str(item.get("command") or item.get("type")), 120)
        return update
    if obj.get("type") == "assistant":
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                update["last_text"] = block["text"]
                update["step"] = clip(block["text"].splitlines()[0], 120)
                break
            if block.get("type") == "tool_use" and block.get("name"):
                update["step"] = clip(str(block["name"]), 120)
                break
    elif obj.get("type") == "result":
        if isinstance(obj.get("result"), str):
            update["result"] = obj["result"]
        denials = obj.get("permission_denials")
        if isinstance(denials, list):
            update["denials"] = [item for item in denials if isinstance(item, dict)][:20]
    return update


def parse_stream_line(runtime: str, line: str, state: dict) -> str | None:
    prev_last = state.get("lastText") if isinstance(state.get("lastText"), str) else None
    expected = _parse_stream_reference(runtime, line, prev_last)
    verdict = _exact_bg_reply(
        "bg-worker-parse-stream",
        {"runtime": runtime, "line": line, "prev_last_text": prev_last},
        expected,
    )
    if verdict["append_plain"] is not None:
        state["plain"].append(verdict["append_plain"])
    if verdict["conversation_id"] is not None:
        state["conversationId"] = verdict["conversation_id"]
    if verdict["last_text"] is not None:
        state["lastText"] = verdict["last_text"]
    if verdict["result"] is not None:
        state["result"] = verdict["result"]
    if verdict["denials"] is not None:
        state["denials"] = verdict["denials"]
    return verdict["step"]
