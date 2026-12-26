#!/usr/bin/env python3
"""Adapt Grok Build lifecycle hooks to Moru's shared Claude gates.

Owner: Grok hook translation. Allowed imports: stdlib, adapter_gate_policy, grok_hook_state, support.native_probe_transport, and, lazily, agy_hook_adapter's workspace-entry trim and agent_lead_keyword. Forbidden imports:
gate policy, registry and lifecycle writers -- every decision stays in the gate the
adapter runs as a subprocess. Callers/tests: `moru-hook grok-hook <event>` from
~/.grok/hooks/moru-core.json; tests/test_grok_hook_adapter.py. Verification:
python3 -m unittest tests.test_grok_hook_adapter.

Grok runs a hook command with a camelCase JSON payload on stdin that also carries
Claude's snake_case aliases (session_id, tool_name, tool_input, stop_hook_active),
and reads a JSON verdict from stdout. Grok's tool names and input keys differ from
Claude's, so this module maps them and nothing else.

Events:
- ``user-prompt-submit``: build the advisory workflow route and project entry for the
  prompt. Grok discards an allowing UserPromptSubmit hook's stdout, so the text is
  queued and handed to the model as ``additionalContext`` on the turn's first tool call.
- ``pre-tool``: run the shared pre-mutation gate for shell, edit and write tools. A deny is
  enforced; an ask is passed on only when someone can answer it, otherwise it is a deny that
  names the approval needed. MORU_GROK_GATE=advisory makes both a note (adapter_gate_policy.py).
- ``stop``: run the shared Stop gate on a genuine turn end (``reason == "end_turn"``);
  its block becomes Grok's ``{"decision": "block"}``. Grok caps continuations per turn.
- ``stop-failure``: observe-only; a ``rate_limit`` failure records the plan-limit marker
  that the Grok status line shows until a later model reply clears it.

Every failure allows: a gate that traps a session is worse than one that misses.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import adapter_gate_policy
from grok_hook_state import (
    clear_rate_limit, clear_stale_answer_first_pending, entry_already_delivered, has_any_route_delivered,
    queue_guidance, record_process_session, record_rate_limit, route_already_delivered, take_guidance,
)
from support.native_probe_transport import NativeProbe

SCRIPTS = Path(__file__).resolve().parent
RUNTIME = "grok"
TIMEOUT_SECONDS = 25
UNCHANGED_NOTE = "unchanged since this session already received it"
# A Stop that follows the failed turn's StopFailure must not clear the marker it just wrote.
RATE_LIMIT_CLEAR_GRACE_SECONDS = 60

SHELL_TOOLS = frozenset({"run_terminal_command", "run_terminal_cmd", "Shell", "Bash"})
WRITE_TOOLS = frozenset({"write", "Write", "write_file", "create_file"})
EDIT_TOOLS = frozenset({
    "search_replace", "hashline_edit", "StrReplace", "Edit", "MultiEdit", "edit_file",
    "EditNotebook", "NotebookEdit", "Delete", "delete_file",
})
_PATH_KEYS = ("file_path", "path", "target_file", "filePath", "file", "target_notebook", "notebook_path")
_OLD_KEYS = ("old_string", "old_str", "oldString", "search")
_NEW_KEYS = ("new_string", "new_str", "newString", "replace")
_CONTENT_KEYS = ("content", "contents", "text")


def run_script(name: str, args: list[str], stdin: dict | str, cwd: str, env: dict | None = None) -> str:
    text = stdin if isinstance(stdin, str) else json.dumps(stdin)
    if os.environ.get("MORU_ADAPTER_SUBPROCESS", "").strip() != "1":
        try:
            from agent_inprocess import run_hook_script_inprocess

            return run_hook_script_inprocess(
                SCRIPTS / name, args, text, Path(cwd) if cwd else None, env
            )
        except Exception:  # noqa: BLE001 - fall back to subprocess on unexpected import issues
            pass
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        input=text, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
        cwd=cwd if cwd and Path(cwd).is_dir() else None, env={**os.environ, **(env or {})}, check=False,
    )
    return result.stdout


def parse_json(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def session_id(payload: dict) -> str:
    return str(payload.get("sessionId") or payload.get("session_id") or os.environ.get("GROK_SESSION_ID") or "")


def workspace(payload: dict) -> str:
    return str(payload.get("cwd") or payload.get("workspaceRoot") or os.environ.get("GROK_WORKSPACE_ROOT")
               or os.getcwd())


def _trim_entry(entry: str, cwd: str) -> str:
    """Drop instruction-read prompts for files Grok already auto-loaded from the workspace."""

    try:
        from agy_hook_adapter import _trim_autoloaded_workspace_entry

        return _trim_autoloaded_workspace_entry(entry, {"workspacePaths": [cwd]})
    except Exception:  # noqa: BLE001 - an untrimmed entry is still correct
        return entry


def prompt_guidance(payload: dict) -> str:
    sid = session_id(payload)
    cwd = workspace(payload)
    prompt = str(payload.get("prompt") or payload.get("userPrompt") or payload.get("user_prompt") or "")
    claude = {"session_id": sid, "cwd": cwd, "prompt": prompt, "hook_event_name": "UserPromptSubmit"}
    route = run_script("workflow.py", ["route", "triage", "--advisory", "--hook-stdin"], claude, cwd,
                       {"SPILL_AI_TOOL": RUNTIME, "MORU_LEAD_GUIDANCE_BY_ADAPTER": "1"}).strip()
    try:
        from agent_lead_keyword import deliver_lead_guidance

        lead_text = deliver_lead_guidance(Path(cwd), sid, prompt) if cwd else ""
    except Exception:  # noqa: BLE001 - lead guidance must never break route delivery
        lead_text = ""
    try:
        from agent_mailbox_hook import deliver_mailbox_text

        mailbox_text = deliver_mailbox_text(Path(cwd), RUNTIME, sid) if (cwd and sid) else ""
    except Exception:  # noqa: BLE001 - mailbox must never break route delivery
        mailbox_text = ""
    unchanged = UNCHANGED_NOTE in route
    skip = (not route and not lead_text and not mailbox_text) or (
        unchanged and not prompt.strip() and not lead_text and not mailbox_text
    )
    need_entry = not skip and "read-only answer_first" not in route
    base = "" if unchanged else route
    reply = NativeProbe.request("--completion-probe", "grok-hook-event-classify", {
        "kind": "prompt_assemble", "route": route, "prompt": prompt,
        "lead_text": lead_text, "mailbox_text": mailbox_text,
    })
    if (
        isinstance(reply, dict)
        and set(reply) == {"skip", "unchanged", "need_entry", "base_route"}
        and reply["skip"] is skip and reply["unchanged"] is unchanged
        and reply["need_entry"] is need_entry and reply["base_route"] == base
    ):
        skip, need_entry, base = reply["skip"], reply["need_entry"], reply["base_route"]
    if skip:
        return ""
    entry = run_script(
        "agent-entry.py", ["--runtime", RUNTIME, "--cwd", cwd, "--no-default-search-roots",
                           "--request", prompt], "", cwd).strip() if need_entry else ""
    if entry:
        entry = _trim_entry(entry, str(payload.get("workspaceRoot") or cwd))
        if entry and sid and entry_already_delivered(sid, entry):
            entry = ""
    answer_first = "read-only answer_first" in route
    if base and sid:
        if answer_first and has_any_route_delivered(sid):
            base = ""
        elif route_already_delivered(sid, base):
            base = ""
    parts = [part for part in (base, f"## Project entry\n{entry}" if entry else "", lead_text, mailbox_text) if part]
    return "\n\n".join(parts).strip()


def user_prompt_submit(payload: dict) -> dict:
    sid = session_id(payload)
    record_process_session(sid)
    if payload.get("subagentType"):
        return {}
    text = prompt_guidance(payload)
    if text:
        queue_guidance(sid, text)
    else:
        clear_stale_answer_first_pending(sid)
    return {}


def _first(values: dict, keys: tuple[str, ...]) -> object:
    for key in keys:
        if key in values:
            return values[key]
    return None


def _claude_tool_reference(name: str, tool_input: dict) -> tuple[str, dict] | None:
    if name in SHELL_TOOLS:
        return "Bash", {"command": str(tool_input.get("command") or tool_input.get("cmd") or "")}
    if name not in WRITE_TOOLS and name not in EDIT_TOOLS:
        return None
    path = str(_first(tool_input, _PATH_KEYS) or "")
    old = _first(tool_input, _OLD_KEYS)
    new = _first(tool_input, _NEW_KEYS)
    content = _first(tool_input, _CONTENT_KEYS)
    # A replace with an empty search string creates the file, which is Claude's Write.
    if name in WRITE_TOOLS or (old == "" and content is None):
        body = content if content is not None else new
        return "Write", {"file_path": path, "content": str(body or "")}
    claude = {"file_path": path}
    if old is not None:
        claude["old_string"] = str(old)
    if new is not None:
        claude["new_string"] = str(new)
    if isinstance(tool_input.get("replace_all"), bool):
        claude["replace_all"] = tool_input["replace_all"]
    if isinstance(tool_input.get("edits"), list):
        claude["edits"] = tool_input["edits"]
    return "Edit", claude


def claude_tool(name: str, tool_input: dict) -> tuple[str, dict] | None:
    """Grok's tool call in Claude's shape, or None when the gate does not govern it."""

    expected = _claude_tool_reference(name, tool_input)
    reply = NativeProbe.request("--completion-probe", "grok-hook-tool-map", {
        "name": name, "tool_input": tool_input,
    })
    if isinstance(reply, dict) and set(reply) == {"governed", "tool_name", "tool_input"}:
        if expected is None and reply["governed"] is False and reply["tool_name"] is None and reply["tool_input"] is None:
            return None
        if expected is not None and reply["governed"] is True and (reply["tool_name"], reply["tool_input"]) == expected:
            return reply["tool_name"], reply["tool_input"]
    return expected


def _with_context(verdict: dict, context: str) -> dict:
    if not context:
        return verdict
    return {**verdict, "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": context}}


# Grok reads an explicit "allow" as an approval that skips its own permission prompt, so a
# call the gate has no objection to gets no decision at all and keeps Grok's normal flow.
NO_OPINION: dict = {}


def gate_verdict(payload: dict, name: str, tool_input: dict) -> tuple[str, str]:
    """(decision, reason) from the shared pre-mutation gate; ("allow", "") when ungoverned."""

    mapped = claude_tool(name, tool_input)
    if mapped is None:
        return "allow", ""
    tool, claude_input = mapped
    cwd = workspace(payload)
    claude = {"session_id": session_id(payload), "cwd": cwd, "tool_name": tool, "tool_input": claude_input,
              "hook_event_name": "PreToolUse"}
    transcript = str(payload.get("transcriptPath") or payload.get("transcript_path") or "")
    if transcript:
        claude["transcript_path"] = transcript
    out = parse_json(run_script("claude_pretool_gate.py", [], claude, cwd, {"MORU_PRETOOL_RUNTIME": RUNTIME}))
    specific = out.get("hookSpecificOutput") if isinstance(out.get("hookSpecificOutput"), dict) else {}
    decision = str(specific.get("permissionDecision") or out.get("decision") or "allow")
    reason = str(specific.get("permissionDecisionReason") or specific.get("additionalContext")
                 or out.get("reason") or "")
    reply = NativeProbe.request("--completion-probe", "grok-hook-event-classify", {
        "kind": "gate_output", "event": "pre_tool", "output": out,
    })
    if isinstance(reply, dict) and set(reply) == {"decision", "reason"} and (reply["decision"], reply["reason"]) == (decision, reason):
        return reply["decision"], reply["reason"]
    return decision, reason


def _pretool_response(decision: str, reason: str, guidance: str = "") -> dict:
    if decision == "allow":
        context = "\n\n".join(part for part in (guidance, reason) if part)
        if not context:
            return NO_OPINION
        expected = _with_context(NO_OPINION, context)
    else:
        expected = {"decision": decision, "reason": reason}
    if (decision not in {"deny", "ask", "allow"} or type(reason) is not str
            or type(guidance) is not str or len(reason) + len(guidance) > 16384):
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "grok-pretool-response", {
            "decision": decision, "reason": reason, "guidance": guidance,
        })
    except (OSError, ValueError, RuntimeError):
        return expected
    return reply if type(reply) is dict and reply == expected else expected


def _pretool_fields(payload: dict) -> tuple[str, dict]:
    # Names use truthiness, but an empty input object still wins over its alias.
    flags = {
        "toolName": bool(payload.get("toolName")),
        "tool_name": bool(payload.get("tool_name")),
        "toolInput": isinstance(payload.get("toolInput"), dict),
        "tool_input": isinstance(payload.get("tool_input"), dict),
    }
    expected = {
        "name": "toolName" if flags["toolName"] else "tool_name" if flags["tool_name"] else "",
        "input": "toolInput" if flags["toolInput"] else "tool_input" if flags["tool_input"] else "",
    }
    try:
        reply = NativeProbe.request("--completion-probe", "grok-pretool-fields", flags)
    except Exception:  # noqa: BLE001 - probe failure must not skip the gate
        reply = None
    keys = reply if type(reply) is dict and reply == expected else expected
    name = str(payload[keys["name"]]) if keys["name"] else ""
    return name, payload[keys["input"]] if keys["input"] else {}


def pre_tool(payload: dict) -> dict:
    sid = session_id(payload)
    record_process_session(sid)
    # A tool call is a model reply, so the plan is usable again.
    clear_rate_limit()
    name, tool_input = _pretool_fields(payload)
    # An HQ project leader only delegates; enforced even when the rest of the gate only advises.
    mapped = claude_tool(name, tool_input)
    if mapped is not None:
        from moru_project_leader import denial as project_leader_denial
        from moru_visible_workers import denial as worker_launch_denial

        cwd = workspace(payload)
        workdir = Path(cwd) if cwd else None
        reason = project_leader_denial(mapped[0], mapped[1], os.environ, workdir)
        if reason:
            return {"decision": "deny", "reason": reason}
        reason = worker_launch_denial(mapped[0], mapped[1], os.environ, workdir, session_id=sid)
        if reason:
            return {"decision": "deny", "reason": reason}
    try:
        decision, reason = gate_verdict(payload, name, tool_input)
    except Exception as error:  # noqa: BLE001 - a gate that could not run allows, visibly
        decision, reason = "allow", adapter_gate_policy.failure_note(error)
    if decision in {"deny", "ask"}:
        decision, reason = adapter_gate_policy.apply(RUNTIME, decision, reason)
        if decision != "allow":
            # A deny drops additionalContext, so queued guidance waits for the next call.
            return _pretool_response(decision, reason)
    return _pretool_response("allow", reason, take_guidance(sid))


def stop(payload: dict) -> dict:
    # Grok also fires an observe-only Stop at session end; only a genuine turn end is gated.
    reason_raw = str(payload.get("reason") or "end_turn")
    subagent = str(payload.get("subagentType") or "")
    tasks = payload.get("backgroundTasks")
    has_bg = isinstance(tasks, list) and bool(tasks)
    now = time.time()
    expected_action = "noop" if (reason_raw != "end_turn" or subagent) else ("clear_only" if has_bg else "gate")
    expected_cutoff = None if expected_action == "noop" else now - RATE_LIMIT_CLEAR_GRACE_SECONDS
    reply = NativeProbe.request("--completion-probe", "grok-hook-event-classify", {
        "kind": "stop_gate", "reason": reason_raw, "subagent_type": subagent or None,
        "has_background_tasks": has_bg, "now": now, "grace_seconds": float(RATE_LIMIT_CLEAR_GRACE_SECONDS),
    })
    if (
        isinstance(reply, dict) and set(reply) == {"action", "clear_older_than"}
        and reply["action"] == expected_action and reply["clear_older_than"] == expected_cutoff
    ):
        action, cutoff = reply["action"], reply["clear_older_than"]
    else:
        action, cutoff = expected_action, expected_cutoff
    if action == "noop":
        return {}
    clear_rate_limit(older_than=cutoff)
    if action == "clear_only":
        return {}
    cwd = workspace(payload)
    claude = {
        "session_id": session_id(payload), "cwd": cwd, "hook_event_name": "Stop",
        "stop_hook_active": bool(payload.get("stop_hook_active") or payload.get("stopHookActive")),
        "last_assistant_message": str(payload.get("last_assistant_message") or payload.get("lastAssistantMessage")
                                      or ""),
    }
    out = parse_json(run_script("claude_stop_gate.py", [], claude, cwd, {"MORU_STOP_RUNTIME": RUNTIME}))
    expected_stop = ("block", str(out.get("reason") or "")) if out.get("decision") == "block" else ("allow", "")
    stop_reply = NativeProbe.request("--completion-probe", "grok-hook-event-classify", {
        "kind": "gate_output", "event": "stop", "output": out,
    })
    if isinstance(stop_reply, dict) and set(stop_reply) == {"decision", "reason"} and (stop_reply["decision"], stop_reply["reason"]) == expected_stop:
        decision, reason = stop_reply["decision"], stop_reply["reason"]
    else:
        decision, reason = expected_stop
    return {"decision": "block", "reason": reason} if decision == "block" else {}


def stop_failure(payload: dict) -> dict:
    # Observe-only in Grok: output is ignored, so this only records the marker.
    error = str(payload.get("error") or "")
    subagent = str(payload.get("subagentType") or "")
    expected_record = error == "rate_limit" and not subagent
    reply = NativeProbe.request("--completion-probe", "grok-hook-event-classify", {
        "kind": "stop_failure", "error": error or None, "subagent_type": subagent or None,
    })
    should_record = (
        reply["record_rate_limit"]
        if isinstance(reply, dict) and set(reply) == {"record_rate_limit"} and reply["record_rate_limit"] is expected_record
        else expected_record
    )
    if should_record:
        record_rate_limit(session_id(payload), error, time.time())
    return {}


HANDLERS = {"user-prompt-submit": user_prompt_submit, "pre-tool": pre_tool, "stop": stop,
            "stop-failure": stop_failure}
FAIL_OPEN = {"user-prompt-submit": {}, "pre-tool": {}, "stop": {}, "stop-failure": {}}


def main(argv: list[str]) -> int:
    event = argv[1] if len(argv) > 1 else ""
    if event not in HANDLERS:
        return 0
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        verdict = HANDLERS[event](payload if isinstance(payload, dict) else {})
    except Exception:  # noqa: BLE001 - a failing adapter must never trap the session
        verdict = FAIL_OPEN[event]
    print(json.dumps(verdict, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
