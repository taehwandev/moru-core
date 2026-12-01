"""Per-session state for the Grok hook adapter: process-session records and queued guidance.

Owner: Grok hook state under ~/.moru/grok-hook. Allowed imports: stdlib and
agent_run_owner (process identity). Forbidden imports: gate policy, registry and
lifecycle writers. Callers/tests: grok_hook_adapter; agent_runtime_identity reads the
process record by path; tests/test_grok_hook_adapter.py. Verification:
python3 -m unittest tests.test_grok_hook_adapter.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

RUNTIME = "grok"


def state_dir() -> Path:
    return Path.home() / ".moru" / "grok-hook"


def _safe(name: str) -> str:
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_.")


def record_process_session(sid: str) -> None:
    """Name this Grok process's current session so its shells resolve the same ID.

    agent_runtime_identity reads this record when a Grok shell carries no
    GROK_SESSION_ID; a hook and a shell share the Grok process as their ancestor.
    """

    if not sid:
        return
    try:
        import agent_run_owner

        runtime, process_id = agent_run_owner.runtime_ancestor()
        if runtime != RUNTIME or not _safe(process_id):
            return
        target = state_dir() / "process" / _safe(process_id)
        try:
            if target.read_text(encoding="utf-8") == sid:
                return
        except OSError:
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(sid, encoding="utf-8")
    except Exception:  # noqa: BLE001 - identity hints are best-effort
        return


def _pending_path(sid: str) -> Path | None:
    safe = _safe(sid)
    return state_dir() / f"{safe}.pending" if safe else None


def _delivered_digest_path(sid: str) -> Path | None:
    safe = _safe(sid)
    return state_dir() / f"{safe}.route.digest" if safe else None


def queue_guidance(sid: str, text: str) -> bool:
    """Queue ``text`` for the next tool call unless this session already received it."""

    pending, digest_path = _pending_path(sid), _delivered_digest_path(sid)
    if pending is None or digest_path is None or not text:
        return False
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    try:
        if digest_path.read_text(encoding="utf-8") == digest:
            return False
    except OSError:
        pass
    try:
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(text, encoding="utf-8")
    except OSError:
        return False
    return True


def take_guidance(sid: str) -> str:
    """The queued guidance for this session, marked delivered once taken."""

    pending, digest_path = _pending_path(sid), _delivered_digest_path(sid)
    if pending is None or digest_path is None:
        return ""
    try:
        text = pending.read_text(encoding="utf-8")
    except OSError:
        return ""
    try:
        pending.unlink()
        digest_path.write_text(hashlib.sha256(text.encode("utf-8")).hexdigest(), encoding="utf-8")
    except OSError:
        pass
    return text
