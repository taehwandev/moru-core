#!/usr/bin/env python3
"""Unified single-process UserPromptSubmit hook for Claude Code.

Combines advisory triage routing and workspace-group mailbox delivery in one
Python invocation instead of spawning two separate interpreters per prompt.

Owner: Claude prompt hook; allowed imports: workflow, agent_mailbox_hook,
agent_inprocess.
Forbidden imports: none beyond existing hook modules.
Callers/tests: moru-hook claude-prompt-hook; test_claude_prompt_hook.
Verification: returns combined advisory + mailbox context in one process.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    _ = argv
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    cwd = str(payload.get("cwd") or os.getcwd())

    from agent_inprocess import run_hook_script_inprocess

    advisory = run_hook_script_inprocess(
        SCRIPTS / "workflow.py",
        ["route", "triage", "--advisory", "--hook-stdin"],
        raw,
        Path(cwd) if cwd else None,
        {"SPILL_AI_TOOL": "claude"},
    ).strip()
    parts = [part for part in (advisory, _mailbox_context(payload)) if part]
    if parts:
        sys.stdout.write("\n\n".join(parts) + "\n")
    return 0


def _mailbox_context(payload: dict) -> str:
    """Run the whole `mailbox-hook deliver` in this process and return its context.

    The standalone entry is no longer installed beside this hook, so everything
    it did (request record, continuation guidance, task and packet delivery)
    has to happen here.
    """
    from agent_mailbox_hook import deliver

    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            deliver(payload, "claude")
        output = captured.getvalue().strip()
        return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output else ""
    except Exception:  # noqa: BLE001 - mailbox must never break prompt delivery
        return ""


if __name__ == "__main__":
    raise SystemExit(main())
