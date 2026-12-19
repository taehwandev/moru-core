"""Quota signals from rejected provider turns, scoped to the current HQ leader.

Owner: runtime quota observation. Allowed imports: stdlib, moru_project_leader,
agent_execution_capsule_state. Forbidden imports: launchers, dispatchers, network.
Callers/tests: claude_stop_gate, agy_hook_adapter, agent_mailbox_hook,
test_agent_mailbox_delivery. Verification: focused mailbox and stop tests.
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime
from pathlib import Path


def _last_assistant(payload: dict) -> dict:
    session = payload.get("session_id")
    path = Path(payload.get("transcript_path") or "")
    if not session or path.name != f"{session}.jsonl":
        return {}
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if path.resolve().parent.parent != projects.resolve() or path.is_symlink() or not path.is_file():
        return {}
    with path.open("rb") as stream:
        stream.seek(max(0, stream.seek(0, 2) - 65536))
        lines = stream.read(65536).splitlines()
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if (isinstance(row, dict) and row.get("type") == "assistant"
                and row.get("sessionId") == session and not row.get("isSidechain")):
            return row
    return {}


def _publish(payload: dict, runtime: str, until: float) -> None:
    if not payload.get("cwd") or not os.environ.get("MORU_SESSION_ID"):
        return
    from agent_execution_capsule_state import atomic_write_json
    from moru_project_leader import leader_project
    project = leader_project(os.environ, Path(payload["cwd"]).resolve())
    if not project:
        return
    path = project / ".moru" / "hq" / "leader-limit.json"
    sid = os.environ["MORU_SESSION_ID"]
    record = {"schema": 1, "runtime": runtime, "sessionId": sid, "resumeAt": int(until * 1000)}
    try:
        saved = json.loads(path.read_text()) if not path.is_symlink() and path.stat().st_size < 2048 else {}
    except (OSError, ValueError):
        saved = {}
    if saved == record or (not until and (not isinstance(saved, dict) or saved.get("sessionId") != sid)):
        return
    atomic_write_json(path, record)


def rejected_until(payload: dict, runtime: str) -> float:
    """An expired rejection still needs redelivery. A successful turn clears the wait."""
    if runtime == "antigravity":
        runtime = "agy"
    if runtime not in ("claude", "agy") or payload.get("agent_id") or payload.get("subagentType"):
        return 0
    until = 0
    try:
        row = _last_assistant(payload) if runtime == "claude" else {}
        direct = payload.get("error") == "rate_limit"
        if direct or (row.get("isApiErrorMessage") is True and row.get("error") == "rate_limit"):
            limits = (payload.get("quotaLimits") or row.get("quotaLimits") or {})
            at = time.time()
            if row.get("timestamp") and row.get("error") == "rate_limit":
                at = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
            until = at + 900
            reset = limits.get("resetsAt") if isinstance(limits, dict) else None
            if type(reset) in (int, float) and math.isfinite(reset) and at < reset <= at + 8 * 86400:
                until = reset
        if until or (payload.get("hook_event_name") == "Stop" and not row.get("isApiErrorMessage")):
            _publish(payload, runtime, until)
    except (OSError, ValueError, ImportError, TypeError, RuntimeError, OverflowError):
        pass
    return until
