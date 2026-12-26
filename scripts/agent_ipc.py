"""Content-free local IPC/event channel shared by Moru Core layers."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_continuation_outbound import assert_no_continuation_outbound
from agent_execution_capsule_state import atomic_write_json, read_json_object
from agent_state_lock import project_state_lock, state_lock
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from agent_state_read import EVENTS_FILENAME, events_path


SCHEMA_VERSION = 1
MAX_EVENTS = 500
SAFE_ENUM = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
SAFE_OPAQUE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_ipc_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "watchdog-ipc-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _validate_event_fields_ref(
    event_type: Any, state: Any, worker_id: Any, result_id: Any, attempt: Any,
) -> dict[str, Any]:
    for label, value in (("event_type", event_type), ("state", state)):
        if label == "event_type" and value is None:
            return {"valid": False, "error": "event_type must be a safe enum"}
        if value is not None and (type(value) is not str or not SAFE_ENUM.fullmatch(value)):
            return {"valid": False, "error": f"{label} must be a safe enum"}
    for label, value in (("worker_id", worker_id), ("result_id", result_id)):
        if value is not None and (type(value) is not str or not SAFE_OPAQUE.fullmatch(value)):
            return {"valid": False, "error": f"{label} must be an opaque identifier"}
    if attempt is not None and (type(attempt) is not int or attempt < 1):
        return {"valid": False, "error": "attempt must be a positive integer"}
    return {"valid": True, "error": ""}


def _validate_event_policy(
    event_type: Any, *, state: Any = None, worker_id: Any = None,
    result_id: Any = None, attempt: Any = None,
) -> dict[str, Any]:
    fallback = _validate_event_fields_ref(event_type, state, worker_id, result_id, attempt)
    return _exact_ipc_policy(
        {
            "kind": "validate_event", "event_type": event_type, "state": state,
            "worker_id": worker_id, "result_id": result_id, "attempt": attempt,
        },
        fallback,
    )


def emit_event(
    project: Path,
    event_type: str,
    *,
    run_id: str | None = None,
    task_id: str | None = None,
    state: str | None = None,
    worker_id: str | None = None,
    result_id: str | None = None,
    attempt: int | None = None,
) -> dict[str, Any]:
    checked = _validate_event_fields_ref(event_type, state, worker_id, result_id, attempt)
    if not checked["valid"]:
        checked = _validate_event_policy(
            event_type, state=state, worker_id=worker_id, result_id=result_id, attempt=attempt,
        )
        if not checked["valid"]:
            raise ValueError(checked["error"])
    event = {
        "event_id": uuid.uuid4().hex,
        "event_type": event_type,
        "run_id": run_id,
        "task_id": task_id,
        "state": state,
        "worker_id": worker_id,
        "result_id": result_id,
        "attempt": attempt,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    assert_no_continuation_outbound(event, boundary="ipc")
    assert_no_continuation_outbound(event, boundary="telemetry")
    path = events_path(project)
    with project_state_lock(project), state_lock(path):
        payload = read_json_object(path)
        raw_events = payload.get("events")
        schema_ok = payload.get("schema_version") == SCHEMA_VERSION and isinstance(raw_events, list)
        events = list(raw_events) if schema_ok else []
        if len(events) >= MAX_EVENTS:
            keep_from = max(0, len(events) + 1 - MAX_EVENTS)
            bounds = _exact_ipc_policy(
                {
                    "kind": "append_bounds",
                    "schema_version": payload.get("schema_version"),
                    "events_is_list": isinstance(raw_events, list),
                    "existing_count": len(events),
                    "max_events": MAX_EVENTS,
                },
                {"reset_list": not schema_ok, "keep_from_index": keep_from, "dropped_count": keep_from},
            )
            events = [] if bounds["reset_list"] else events
            events.append(event)
            events = events[bounds["keep_from_index"]:]
        else:
            events.append(event)
        atomic_write_json(path, {"schema_version": SCHEMA_VERSION, "events": events})
    return event


_WORKER_ROUTES = {
    "heartbeat": ["worker.heartbeat", "running"],
    "result": ["worker.result", "completed"],
    "failure": ["worker.failure", "failed"],
    "partial": ["worker.partial", "paused"],
}
_verified_routes: dict[str, tuple[str, str]] = {}


def _worker_route(action: str) -> tuple[str, str]:
    if action in _verified_routes:
        return _verified_routes[action]
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "watchdog-worker-routes",
                                    {"actions": list(_WORKER_ROUTES)})
        if _same_json(reply, {"routes": _WORKER_ROUTES}):
            _verified_routes.update({key: (event, state) for key, (event, state) in reply["routes"].items()})
            return _verified_routes[action]
    event, state = _WORKER_ROUTES[action]
    return event, state


def emit_heartbeat(project: Path, *, run_id: str, task_id: str, worker_id: str, attempt: int = 1) -> dict[str, Any]:
    event, state = _worker_route("heartbeat")
    return emit_event(project, event, run_id=run_id, task_id=task_id, state=state, worker_id=worker_id, attempt=attempt)


def emit_worker_result(project: Path, *, run_id: str, task_id: str, worker_id: str, result_id: str, attempt: int = 1) -> dict[str, Any]:
    event, state = _worker_route("result")
    return emit_event(project, event, run_id=run_id, task_id=task_id, state=state, worker_id=worker_id, result_id=result_id, attempt=attempt)


def emit_worker_failure(project: Path, *, run_id: str, task_id: str, worker_id: str, attempt: int = 1) -> dict[str, Any]:
    event, state = _worker_route("failure")
    return emit_event(project, event, run_id=run_id, task_id=task_id, state=state, worker_id=worker_id, attempt=attempt)


def emit_partial_result(project: Path, *, run_id: str, task_id: str, worker_id: str, result_id: str, attempt: int = 1) -> dict[str, Any]:
    event, state = _worker_route("partial")
    return emit_event(project, event, run_id=run_id, task_id=task_id, state=state, worker_id=worker_id, result_id=result_id, attempt=attempt)


def read_events(project: Path, *, event_type: str | None = None) -> list[dict[str, Any]]:
    path = events_path(project)
    with project_state_lock(project), state_lock(path):
        payload = read_json_object(path)
    raw = payload.get("events")
    if payload.get("schema_version") != SCHEMA_VERSION or not isinstance(raw, list) or not raw:
        return []
    indexes = [
        idx for idx, ev in enumerate(raw)
        if isinstance(ev, dict) and (event_type is None or ev.get("event_type") == event_type)
    ]
    projected = [{"event_type": ev.get("event_type")} if isinstance(ev, dict) else None for ev in raw]
    res = _exact_ipc_policy(
        {"kind": "filter_events", "schema_version": SCHEMA_VERSION, "events": projected, "event_type": event_type},
        {"indexes": indexes},
    )
    return [raw[idx] for idx in res["indexes"]]


def summarize_events(project: Path) -> dict[str, int]:
    path = events_path(project)
    with project_state_lock(project), state_lock(path):
        payload = read_json_object(path)
    raw = payload.get("events")
    if payload.get("schema_version") != SCHEMA_VERSION or not isinstance(raw, list) or not raw:
        return {}
    counts: dict[str, int] = {}
    total = 0
    for ev in raw:
        if not isinstance(ev, dict):
            continue
        key = str(ev.get("event_type") or "unknown")
        counts[key] = counts.get(key, 0) + 1
        total += 1
    projected = [{"event_type": ev.get("event_type")} if isinstance(ev, dict) else None for ev in raw]
    res = _exact_ipc_policy(
        {"kind": "summarize_events", "schema_version": SCHEMA_VERSION, "events": projected},
        {"counts": counts, "total": total},
    )
    return dict(res["counts"])
