#!/usr/bin/env python3
"""Command building and stream-json parsing for tracked background workers.

owner: BgWorkerProtocol; allowed imports: Python stdlib only;
forbidden imports: workflow mutators, subprocess execution, network;
callers/tests: scripts/support/bg_worker.py, tests/test_agent_lab_worker.py;
verification: python3 -m unittest tests.test_agent_lab_worker.
"""

from __future__ import annotations

import json
import os
import shlex

RUNTIMES = ("claude", "codex", "agy", "grok")


def clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[:limit - 3]}..."


def resume_command(runtime: str, conversation_id: str | None) -> str | None:
    if not conversation_id:
        return None
    quoted = shlex.quote(conversation_id)
    if runtime == "claude":
        return f"claude --resume {quoted}"
    if runtime == "codex":
        return f"codex resume {quoted}"
    if runtime == "agy":
        return f"agy --conversation {quoted}"
    if runtime == "grok":
        return f"grok --resume {quoted}"
    return None


def build_command(
    runtime: str,
    prompt: str,
    *,
    model: str | None = None,
    conversation_id: str | None = None,
    environ: dict[str, str] | None = None,
) -> tuple[list[str], str | None]:
    env = os.environ if environ is None else environ
    binary = env.get(f"MORU_WORKER_BIN_{runtime.upper()}", "").strip() or runtime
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


def parse_stream_line(runtime: str, line: str, state: dict) -> str | None:
    try:
        obj = json.loads(line)
    except ValueError:
        if runtime == "grok" and line.strip():
            state["plain"].append(line)
            return clip(line, 120)
        return None
    if not isinstance(obj, dict):
        return None
    cid = obj.get("session_id") or obj.get("conversation_id") or obj.get("conversationId") or obj.get("thread_id")
    if isinstance(cid, str) and cid:
        state["conversationId"] = cid
    if runtime == "agy":
        body = obj.get(str(obj.get("event") or ""))
        if isinstance(body, dict):
            if isinstance(body.get("conversation_id"), str) and body["conversation_id"]:
                state["conversationId"] = body["conversation_id"]
            if obj.get("event") == "result" and isinstance(body.get("response"), str):
                state["result"] = body["response"]
            elif obj.get("event") == "step_update":
                if body.get("step_type") == "tool" and body.get("tool_name"):
                    return clip(str(body["tool_name"]), 120)
                if body.get("step_type") == "agent_response" and isinstance(body.get("text_delta"), str):
                    state["lastText"] = (state.get("lastText") or "") + body["text_delta"]
                    return clip(state["lastText"].splitlines()[0] if state["lastText"] else "", 120)
        return None
    if runtime == "codex":
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        if obj.get("type") == "item.completed" and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            state["lastText"] = item["text"]
            return clip(item["text"].splitlines()[0] if item["text"] else "", 120)
        if obj.get("type") == "item.started" and item.get("type"):
            return clip(str(item.get("command") or item.get("type")), 120)
        return None
    if obj.get("type") == "assistant":
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                state["lastText"] = block["text"]
                return clip(block["text"].splitlines()[0], 120)
            if block.get("type") == "tool_use" and block.get("name"):
                return clip(str(block["name"]), 120)
    elif obj.get("type") == "result":
        if isinstance(obj.get("result"), str):
            state["result"] = obj["result"]
        denials = obj.get("permission_denials")
        if isinstance(denials, list):
            state["denials"] = [item for item in denials if isinstance(item, dict)][:20]
    return None
