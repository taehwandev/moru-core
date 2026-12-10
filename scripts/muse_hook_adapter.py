"""Translate Muse Code lifecycle events for the shared Moru gates.

Owner: Muse hook transport. Allowed imports: Python stdlib. Forbidden imports:
gate policy and registry writers. Callers/tests: moru-hook muse-hook,
tests.test_muse_setup. Verification: python3 -m unittest tests.test_muse_setup.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


SCRIPTS = Path(__file__).resolve().parent
TOOL_NAMES = {
    "bash": "Bash",
    "shell": "Bash",
    "exec_command": "Bash",
    "write": "Write",
    "write_file": "Write",
    "edit": "Edit",
    "edit_file": "Edit",
    "apply_patch": "ApplyPatch",
}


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


def _pre_tool(payload: dict) -> dict:
    name = str(payload.get("tool_name", "")).lower()
    tool = TOOL_NAMES.get(name)
    if tool is None:
        return {}
    if not payload.get("session_id"):
        return _denied("Muse did not supply a session ID for the Moru workflow gate.")
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, str):
        key = "patch" if tool == "ApplyPatch" else "command"
        tool_input = {key: tool_input}
    if not isinstance(tool_input, dict):
        return _denied("Muse did not supply tool arguments for the Moru workflow gate.")
    if "path" in tool_input and "file_path" not in tool_input:
        tool_input = {**tool_input, "file_path": tool_input["path"]}
    gate = {**payload, "tool_name": tool, "tool_input": tool_input}
    try:
        output = _run_gate("claude_pretool_gate.py", gate, "MORU_PRETOOL_RUNTIME")
    except (ValueError, OSError, subprocess.SubprocessError):
        return _denied("The Moru workflow gate did not return a usable verdict.")
    specific = output.get("hookSpecificOutput", {})
    if specific.get("permissionDecision") == "allow":
        specific.pop("permissionDecision")
        specific.pop("permissionDecisionReason", None)
    return output


def _stop(payload: dict) -> dict:
    try:
        output = _run_gate("claude_stop_gate.py", payload, "MORU_STOP_RUNTIME")
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"systemMessage": "The Moru finish gate did not return a usable verdict."}
    if output.get("decision") == "block" and output.get("reason"):
        return {"decision": "block", "reason": output["reason"]}
    return {}


def main() -> int:
    handlers = {"pre-tool": ("PreToolUse", _pre_tool), "stop": ("Stop", _stop)}
    expected, handle = handlers[sys.argv[1]]
    payload = json.load(sys.stdin)
    if payload.get("hook_event_name") != expected:
        return 2
    print(json.dumps(handle(payload)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
