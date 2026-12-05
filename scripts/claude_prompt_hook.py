#!/usr/bin/env python3
"""Unified single-process UserPromptSubmit hook for Claude Code.

Combines advisory triage routing and workspace-group mailbox delivery in one
Python invocation instead of spawning two separate interpreters per prompt.

Owner: Claude prompt hook; allowed imports: workflow, agent_mailbox_hook,
agent_inprocess.
Forbidden imports: none beyond existing hook modules.
Callers/tests: moru-hook claude-prompt-hook; test_mailbox_memory_sharing.
Verification: returns combined advisory + mailbox context in one process.
"""

from __future__ import annotations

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
    sid = str(payload.get("session_id") or "")

    from agent_inprocess import run_hook_script_inprocess
    from agent_mailbox_hook import deliver_mailbox_text

    advisory = run_hook_script_inprocess(
        SCRIPTS / "workflow.py",
        ["route", "triage", "--advisory", "--hook-stdin"],
        raw,
        Path(cwd) if cwd else None,
        {"SPILL_AI_TOOL": "claude"},
    ).strip()
    mailbox = ""
    try:
        mailbox = deliver_mailbox_text(Path(cwd), "claude", sid) if (cwd and sid) else ""
    except Exception:  # noqa: BLE001 - mailbox must never break prompt delivery
        mailbox = ""

    parts = [part for part in (advisory, mailbox) if part]
    if parts:
        sys.stdout.write("\n\n".join(parts) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
