"""Per-session state for the Grok hook adapter: process-session records and queued guidance.

Owner: Grok hook state under ~/.moru/grok-hook. Allowed imports: stdlib and the
private native probe transport. Forbidden imports: gate policy, registry and
lifecycle writers. Callers/tests: grok_hook_adapter; agent_runtime_identity reads the
process record by path; tests/test_grok_hook_adapter.py. Verification:
python3 -m unittest tests.test_grok_hook_adapter.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from support.native_probe_transport import NativeProbe

RUNTIME = "grok"
MAX_SEEN_DIGESTS = 16
_CANDIDATE_SCORE_RE = re.compile(r"^(-\s+.+?)\s+\(\d+\)\s*$")


def state_dir() -> Path:
    return Path.home() / ".moru" / "grok-hook"


def _safe(name: str) -> str:
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_.")


def _read_digests(path: Path) -> list[str]:
    try:
        return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _record_digest(path: Path, digest: str, seen: list[str] | None = None) -> None:
    current = _read_digests(path) if seen is None else seen
    if digest in current:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    updated = [*current, digest][-MAX_SEEN_DIGESTS:]
    path.write_text("\n".join(updated), encoding="utf-8")


def canonical_project_entry(entry: str) -> str:
    """Normalize prompt-dependent candidate scores in ``agent-entry.py`` output for stable dedupe."""

    lines = entry.splitlines()
    ambiguous = any(line.strip() == "status: ambiguous" for line in lines[:4])
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        out.append(line)
        if line.strip() == "candidates:":
            index += 1
            cand_lines: list[str] = []
            while index < len(lines) and lines[index].startswith("- "):
                match = _CANDIDATE_SCORE_RE.match(lines[index])
                cand_lines.append(match.group(1) if match else lines[index])
                index += 1
            if ambiguous:
                cand_lines.sort()
            out.extend(cand_lines)
            continue
        index += 1
    return "\n".join(out)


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


def _advisory_route_digest_path(sid: str) -> Path | None:
    safe = _safe(sid)
    return state_dir() / f"{safe}.advisory_route.digest" if safe else None


def entry_already_delivered(sid: str, entry: str) -> bool:
    """Return True if this canonical Project entry block was already queued in this Grok session."""
    safe = _safe(sid)
    if not safe or not entry:
        return False
    path = state_dir() / f"{safe}.entry.digest"
    digest = hashlib.sha256(canonical_project_entry(entry).encode("utf-8")).hexdigest()
    try:
        seen = _read_digests(path)
        if digest in seen:
            return True
        _record_digest(path, digest, seen)
    except OSError:
        return False
    return False


def has_any_route_delivered(sid: str) -> bool:
    """Return True if this Grok session already queued or received an advisory route."""
    path = _advisory_route_digest_path(sid)
    return bool(path is not None and _read_digests(path))


def route_already_delivered(sid: str, route_text: str) -> bool:
    """Return True if this exact advisory route was already queued in this Grok session."""
    path = _advisory_route_digest_path(sid)
    if path is None or not route_text:
        return False
    digest = hashlib.sha256(route_text.encode("utf-8")).hexdigest()
    try:
        seen = _read_digests(path)
        if digest in seen:
            return True
        _record_digest(path, digest, seen)
    except OSError:
        return False
    return False


def clear_stale_answer_first_pending(sid: str) -> None:
    """Drop an unused read-only answer_first pending notice so it cannot leak into a later turn."""
    pending = _pending_path(sid)
    if pending is None:
        return
    try:
        text = pending.read_text(encoding="utf-8")
    except OSError:
        return
    if "read-only answer_first" in text and "## Project entry" not in text and "[Local agent mailbox" not in text:
        try:
            pending.unlink()
        except OSError:
            pass


def queue_guidance(sid: str, text: str) -> bool:
    """Queue ``text`` for the next tool call unless this session already received it."""

    pending, digest_path = _pending_path(sid), _delivered_digest_path(sid)
    if pending is None or digest_path is None or not text:
        return False
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if digest in _read_digests(digest_path):
        return False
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
        _record_digest(digest_path, hashlib.sha256(text.encode("utf-8")).hexdigest())
    except OSError:
        pass
    return text


# Grok reports a plan limit only by failing a turn (StopFailure `rate_limit`, which also
# covers 503/529 capacity errors); it exposes no remaining percent or reset time outside
# its TUI. The marker records that moment for the status line until a later model reply.
RATE_LIMIT_FILE = "rate-limit.json"
RATE_LIMIT_MAX_AGE_SECONDS = 24 * 60 * 60


def _rate_limit_path() -> Path:
    return state_dir() / RATE_LIMIT_FILE


def record_rate_limit(sid: str, error: str, at: float) -> None:
    try:
        target = _rate_limit_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"at": at, "error": error, "sessionId": sid}), encoding="utf-8")
    except OSError:
        return


def clear_rate_limit(*, older_than: float | None = None) -> None:
    """Drop the marker; with ``older_than``, only a marker recorded before that time."""

    target = _rate_limit_path()
    marker_at: float | None = None
    expected_unlink = True
    if older_than is not None:
        marker = rate_limit_marker(now=older_than)
        if marker and type(marker.get("at")) in (int, float):
            marker_at = float(marker["at"])
            if marker_at >= older_than:
                expected_unlink = False
    reply = NativeProbe.request("--completion-probe", "grok-hook-event-classify", {
        "kind": "limit_clear",
        "older_than": float(older_than) if older_than is not None else None,
        "marker_at": marker_at,
        "max_age": float(RATE_LIMIT_MAX_AGE_SECONDS),
    })
    unlink = (
        reply["unlink"]
        if isinstance(reply, dict) and set(reply) == {"unlink"} and reply["unlink"] is expected_unlink
        else expected_unlink
    )
    if not unlink:
        return
    try:
        target.unlink()
    except OSError:
        return


def rate_limit_marker(*, now: float) -> dict:
    """The current limit marker, or {} when absent, unreadable or older than a day."""

    data, facts = _marker_snapshot(now)
    result = NativeProbe.request("--completion-probe", "grok-limit-marker", facts) if facts else None
    return _select_marker(data, now, result)


def _marker_snapshot(now: float) -> tuple[dict, dict | None]:
    try:
        data = json.loads(_rate_limit_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, None
    if not isinstance(data, dict):
        return {}, None
    at = data.get("at")
    if type(at) not in (int, float) or any(type(value) is int and abs(value) >= 2**53 for value in (at, now)):
        return data, None
    return data, {"now": now, "max_age": RATE_LIMIT_MAX_AGE_SECONDS, "at": at}


def _select_marker(data: dict, now: float, result: dict | None) -> dict:
    at = data.get("at")
    if type(at) not in (int, float):
        return {}
    current = not (now - at > RATE_LIMIT_MAX_AGE_SECONDS)
    if isinstance(result, dict) and set(result) == {"valid"} and result["valid"] is current:
        return data if result["valid"] else {}
    return data if current else {}
