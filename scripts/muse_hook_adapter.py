"""Translate Muse Code lifecycle events for the shared Moru gates.

Owner: Muse hook transport. Allowed imports: Python stdlib. Forbidden imports:
gate policy and registry writers. Callers/tests: moru-hook muse-hook,
tests.test_muse_setup. Verification: python3 -m unittest tests.test_muse_setup.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys


SCRIPTS = Path(__file__).resolve().parent
# Muse Code 1.4.28 canonical tool ids and the hook aliases it accepts, read from
# the binary's tool registry. Lower-cased, as the hook compares them.
TOOL_NAMES = {
    "bash": "Bash",
    "shell": "Bash",
    "powershell": "Bash",
    "exec_command": "Bash",
    "execute_command": "Bash",
    "bash_input": "Bash",
    "write": "Write",
    "write_file": "Write",
    "edit": "Edit",
    "edit_file": "Edit",
    "multiedit": "Edit",
    "multi_edit": "Edit",
    "apply_patch": "ApplyPatch",
}
# Tools that read, search or report and change no file.
READ_ONLY_TOOLS = frozenset({
    "read_file", "read", "search", "search_files", "glob", "grep", "web_search", "websearch", "web_fetch",
    "read_memory", "read_skill", "tool_search", "list_peer_sessions", "work_list", "work_status", "cron_list",
    "get_goal", "subagent_status", "subagent_read_result", "subagent_wait", "code_wait", "monitor",
    "request_user_input", "request_user_input_async", "report_progress", "snooze_reminder", "todo_write",
    "submit_approval_assessment", "exit_session",
})
# Muse's own session state. They write no workspace file, and every tool a
# started agent, workflow or scheduled prompt calls comes back through this gate.
SESSION_TOOLS = frozenset({
    "add_memory", "edit_memory", "create_goal", "update_goal", "cron_create", "cron_delete",
    "send_session_message", "subagent_spawn", "subagent_send_message", "subagent_cancel", "start_session",
    "work_stop", "workflow",
})
_READ_WORDS = ("read", "get", "list", "search", "find", "fetch", "view", "show", "query", "status", "glob", "grep")
_WRITE_WORDS = ("write", "edit", "patch", "delete", "remove", "move", "rename", "create", "exec", "run", "shell",
                "bash", "command", "install", "apply", "update", "set", "put", "post", "commit", "push", "upload",
                "send", "save", "insert", "replace", "kill", "deploy", "generat")
# The words of a tool name, split at `_`, `__`, `.` and `-` alike.
_NAME_PARTS = re.compile(r"[a-z0-9]+")


def _looks_read_only(name: str) -> bool:
    """A name of unknown tool reads as read-only only with a read word and no write word, e.g. `mcp__gh__get_issue`."""
    words = _NAME_PARTS.findall(name)
    if any(word.startswith(_WRITE_WORDS) for word in words):
        return False
    return any(word in _READ_WORDS for word in words)


def _run_gate(script: str, payload: dict, runtime_key: str) -> dict:
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / script)],
        input=json.dumps(payload), capture_output=True, text=True,
        env={**os.environ, runtime_key: "muse"},
        check=True, timeout=8,
    )
    return json.loads(result.stdout) if result.stdout.strip() else {}


def _denied(reason: str) -> dict:
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}


def _unmapped(name: str, payload: dict) -> dict | None:
    """The verdict for a tool the gate has no rule for, or None when it maps to a gated tool.

    Read-only and Muse session tools pass. A tool naming a file is gated as a write of that file. Any other tool is
    denied unless its name reads as read-only: an unknown tool that may change files never runs ungated.
    """
    if name in TOOL_NAMES:
        return None
    if name in READ_ONLY_TOOLS or name in SESSION_TOOLS:
        return {}
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict) and any(isinstance(tool_input.get(key), str) for key in ("path", "file_path")):
        return None
    if name == "code_exec":
        return _denied("Muse code mode can write files through its tool bindings, which the Moru workflow gate cannot "
                       "check; use the shell, edit or write tools instead.")
    if _looks_read_only(name):
        return {}
    return _denied(f"The Moru workflow gate does not know whether the Muse tool `{name}` changes files, so it is not "
                   "run; use the shell, edit or write tools instead.")


def _exact_policy_reply(operation: str, probe_payload: dict, expected: dict) -> dict:
    from support.native_probe_transport import NativeProbe

    try:
        reply = NativeProbe.request("--completion-probe", operation, probe_payload)
    except (TypeError, ValueError, OSError):
        return expected
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[key]) is type(expected[key]) for key in expected)
    ):
        return reply
    return expected


def _plan_pre_tool(payload: dict) -> dict:
    name = str(payload.get("tool_name", "")).lower()
    unmapped = _unmapped(name, payload)
    if unmapped is not None:
        action = "deny" if unmapped else "pass"
        expected = {"action": action, "verdict": unmapped, "tool": None, "tool_input": None}
    else:
        tool = TOOL_NAMES.get(name, "Write")
        if not payload.get("session_id"):
            expected = {
                "action": "deny",
                "verdict": _denied("Muse did not supply a session ID for the Moru workflow gate."),
                "tool": None,
                "tool_input": None,
            }
        else:
            tool_input = payload.get("tool_input")
            if isinstance(tool_input, str):
                key = "patch" if tool == "ApplyPatch" else "command"
                tool_input = {key: tool_input}
            if name == "bash_input" and isinstance(tool_input, dict) and "command" not in tool_input:
                # Text typed into a running shell is a command line to that shell.
                typed = next((tool_input[key] for key in ("input", "chars", "text", "data") if isinstance(tool_input.get(key), str)), None)
                if typed is None:
                    expected = {
                        "action": "deny",
                        "verdict": _denied("Muse did not supply the text it types into the shell for the Moru workflow gate."),
                        "tool": None,
                        "tool_input": None,
                    }
                    tool_input = None
                else:
                    tool_input = {**tool_input, "command": typed}
            if "expected" not in locals():
                if not isinstance(tool_input, dict):
                    expected = {
                        "action": "deny",
                        "verdict": _denied("Muse did not supply tool arguments for the Moru workflow gate."),
                        "tool": None,
                        "tool_input": None,
                    }
                else:
                    if "path" in tool_input and "file_path" not in tool_input:
                        tool_input = {**tool_input, "file_path": tool_input["path"]}
                    expected = {"action": "gate", "verdict": None, "tool": tool, "tool_input": tool_input}
    return _exact_policy_reply(
        "muse-hook-pretool-plan",
        {
            "tool_name": str(payload.get("tool_name", "")),
            "has_session_id": bool(payload.get("session_id")),
            "tool_input": payload.get("tool_input"),
        },
        expected,
    )


def _gate_failure(event: str) -> dict:
    if event == "PreToolUse":
        expected = _denied("The Moru workflow gate did not return a usable verdict.")
    elif event == "Stop":
        expected = {"systemMessage": "The Moru finish gate did not return a usable verdict."}
    else:
        raise ValueError("unsupported Muse gate event")
    try:
        reply = _exact_policy_reply("muse-gate-failure", {"event": event}, expected)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return expected
    # Preserve the original nested JSON field order even for sorted native maps.
    if event == "PreToolUse":
        fields = reply["hookSpecificOutput"]
        return {"hookSpecificOutput": {key: fields[key] for key in expected["hookSpecificOutput"]}}
    return reply


def _pre_tool(payload: dict) -> dict:
    plan = _plan_pre_tool(payload)
    if plan["action"] != "gate":
        return plan["verdict"]
    gate = {**payload, "tool_name": plan["tool"], "tool_input": plan["tool_input"]}
    try:
        output = _run_gate("claude_pretool_gate.py", gate, "MORU_PRETOOL_RUNTIME")
    except (ValueError, OSError, subprocess.SubprocessError):
        return _gate_failure("PreToolUse")
    raw_output = json.loads(json.dumps(output)) if isinstance(output, dict) else output
    specific = output.get("hookSpecificOutput", {})
    if specific.get("permissionDecision") == "allow":
        specific.pop("permissionDecision")
        specific.pop("permissionDecisionReason", None)
    verdict = _exact_policy_reply("muse-hook-pretool-verdict", {"output": raw_output}, {"output": output})
    return verdict["output"]


def _stop(payload: dict) -> dict:
    try:
        output = _run_gate("claude_stop_gate.py", payload, "MORU_STOP_RUNTIME")
    except (ValueError, OSError, subprocess.SubprocessError):
        return _gate_failure("Stop")
    expected = (
        {"decision": "block", "reason": output["reason"]}
        if output.get("decision") == "block" and output.get("reason")
        else {}
    )
    verdict = _exact_policy_reply(
        "muse-hook-stop-verdict",
        {"kind": "stop_output", "output": output},
        {"verdict": expected},
    )
    return verdict["verdict"]


def main() -> int:
    handlers = {"pre-tool": ("PreToolUse", _pre_tool), "stop": ("Stop", _stop)}
    command = sys.argv[1]
    expected, handle = handlers[command]
    payload = json.load(sys.stdin)
    matched = payload.get("hook_event_name") == expected
    check = _exact_policy_reply(
        "muse-hook-stop-verdict",
        {"kind": "event_check", "command": command, "hook_event_name": payload.get("hook_event_name")},
        {"matched": matched, "exit_code": 0 if matched else 2},
    )
    if not check["matched"]:
        return check["exit_code"]
    print(json.dumps(handle(payload)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
