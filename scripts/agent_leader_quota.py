"""Quota signals from rejected provider turns, scoped to the current HQ leader.

Owner: runtime quota observation. Allowed imports: stdlib, moru_project_leader,
agent_execution_capsule_state. Forbidden imports: launchers, dispatchers, network.
Callers/tests: claude_stop_gate, agy_hook_adapter, agent_mailbox_hook,
test_agent_mailbox_delivery. Verification: focused mailbox and stop tests.
"""
from __future__ import annotations

import json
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


def _leader_marker(payload: dict, runtime: str) -> tuple[Path | None, dict]:
    sid = os.environ.get("MORU_SESSION_ID")
    if not sid or not payload.get("cwd"):
        return None, {}
    from moru_project_leader import _read_owner, leader_project
    project = leader_project(os.environ, Path(payload["cwd"]).resolve())
    if not project:
        return None, {}
    owner = _read_owner(project) or {}
    runtimes = ("agy", "antigravity") if runtime == "agy" else (runtime,)
    if owner.get("sessionId") != sid or owner.get("runtime") not in runtimes:
        return None, {}
    path = project / ".moru" / "hq" / "leader-limit.json"
    if path.is_symlink():
        return None, {}
    try:
        saved = json.loads(path.read_text()) if path.is_file() and path.stat().st_size < 2048 else {}
    except (OSError, ValueError):
        saved = {}
    if (isinstance(saved, dict) and saved.get("schema") == 1 and saved.get("runtime") == runtime
            and saved.get("sessionId") == sid and type(saved.get("resumeAt")) is int):
        return path, saved
    return path, {}


def _publish(path: Path, saved: dict, runtime: str, until: float) -> None:
    from agent_execution_capsule_state import atomic_write_json
    record = {"schema": 1, "runtime": runtime, "sessionId": os.environ["MORU_SESSION_ID"],
              "resumeAt": int(until * 1000)}
    if saved != record and (until or saved):
        atomic_write_json(path, record)


def _row_time(row: dict, now: float) -> float:
    try:
        stamp = datetime.fromisoformat(row.get("timestamp", "").replace("Z", "+00:00")).timestamp()
        return stamp if 0 < stamp <= now + 300 else 0
    except (AttributeError, OSError, TypeError, ValueError, OverflowError):
        return 0


def _rejection_deadline(payload: dict, row: dict, now: float, previous: float) -> float:
    limits = payload.get("quotaLimits") or row.get("quotaLimits") or {}
    reset = limits.get("resetsAt") if isinstance(limits, dict) else None
    stamp = _row_time(row, now) if row.get("error") == "rate_limit" else 0
    at = stamp or now
    if type(reset) in (int, float) and max(0, now - 8 * 86400) < reset <= at + 8 * 86400:
        # An expired provider reset must not start another fallback window.
        return reset
    if previous and (previous > now or payload.get("error") != "rate_limit"):
        return previous
    return at + 900


def _claude_row(payload: dict, path: Path | None, saved: dict, now: float) -> dict:
    try:
        row = _last_assistant(payload)
        if path and saved and row:
            # A transcript can still end at the turn preceding StopFailure.
            stamp = _row_time(row, now)
            if stamp and stamp < path.stat().st_mtime:
                return {}
        return row
    except (OSError, ValueError, TypeError, RuntimeError):
        return {}


def rejected_until(payload: dict, runtime: str) -> float:
    """An expired rejection still needs redelivery. A successful turn clears the wait."""
    if runtime == "antigravity":
        runtime = "agy"
    if runtime not in ("claude", "agy") or payload.get("agent_id") or payload.get("subagentType"):
        return 0
    now = time.time()
    try:
        path, saved = _leader_marker(payload, runtime)
    except (OSError, ImportError, ValueError, TypeError, RuntimeError):
        path, saved = None, {}
    resume = saved.get("resumeAt", 0)
    previous = resume / 1000 if runtime == "claude" and 0 < resume <= (now + 8 * 86400) * 1000 else 0
    row = _claude_row(payload, path, saved, now) if runtime == "claude" else {}
    event = payload.get("hook_event_name")
    if payload.get("error") == "rate_limit" or (row.get("isApiErrorMessage") is True and row.get("error") == "rate_limit"):
        until = _rejection_deadline(payload, row, now, previous)
    elif event == "Stop" and not row.get("isApiErrorMessage") and (runtime != "claude" or (row and not row.get("error"))):
        until = 0
    elif event == "UserPromptSubmit" and 0 < previous <= now:
        # Retry outstanding leases once. A later ordinary Stop can acknowledge the retry.
        until = 0
    else:
        return previous if previous > now else 0
    if path:
        try:
            _publish(path, saved, runtime, until)
        except (OSError, ValueError, ImportError, TypeError, RuntimeError, OverflowError):
            pass
    return previous if event == "UserPromptSubmit" and not until else until
