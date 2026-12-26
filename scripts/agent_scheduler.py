"""Content-free queue and capacity primitives for the Moru Core scheduler."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from agent_execution_capsule_state import atomic_write_json, read_json_object
from agent_ipc import emit_event
from agent_state_lock import project_state_lock, state_lock
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from agent_state_read import SCHEDULER_FILENAME, scheduler_path


SCHEMA_VERSION = 1
TASK_STATES = frozenset({"queued", "running", "completed", "failed", "cancelled"})
MAX_TASKS = 200


def choose_capacity(independent_slices: int, requested_workers: int = 1) -> int:
    """Choose a bounded worker capacity; small or dependent work stays serial."""

    expected = 1 if independent_slices < 2 else max(2, min(3, requested_workers))
    if type(independent_slices) is int and type(requested_workers) is int:
        reply = NativeProbe.request("--completion-probe", "watchdog-scheduler-policy", {
            "kind": "capacity",
            "independent_slices": independent_slices,
            "requested_workers": requested_workers,
        })
        if isinstance(reply, dict) and set(reply) == {"capacity"} and reply["capacity"] == expected and type(reply["capacity"]) is int:
            return reply["capacity"]
    return expected


def _select_claim_next_index(tasks: list[dict[str, Any]], capacity: int) -> int | None:
    running = sum(1 for task in tasks if task.get("state") == "running")
    if running >= capacity:
        expected_idx: int | None = None
    else:
        queued = [(i, task) for i, task in enumerate(tasks) if task.get("state") == "queued"]
        expected_idx = (
            max(queued, key=lambda pair: (int(pair[1].get("priority", 0)), pair[1].get("queued_at", "")))[0]
            if queued else None
        )
    if (
        tasks
        and len(tasks) <= 512
        and type(capacity) is int
        and all(
            isinstance(t, dict) and type(t.get("state")) is str
            and type(t.get("priority", 0)) is int and type(t.get("queued_at", "")) is str
            for t in tasks
        )
    ):
        reply = NativeProbe.request("--completion-probe", "watchdog-scheduler-policy", {
            "kind": "claim_next",
            "capacity": capacity,
            "tasks": [
                {"state": t["state"], "priority": t.get("priority", 0), "queued_at": t.get("queued_at", "")}
                for t in tasks
            ],
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"ok", "error", "selected_index"}
            and reply["ok"] is True
            and reply["error"] == ""
            and reply["selected_index"] == expected_idx
            and (reply["selected_index"] is None or type(reply["selected_index"]) is int)
        ):
            return reply["selected_index"]
    return expected_idx


def _guard_task_action(
    *,
    action: str,
    task: dict[str, Any],
    capacity: int | None = None,
    running_count: int = 0,
    target_state: str | None = None,
    expected_state: str | None = None,
    expected_attempt: int | None = None,
) -> bool:
    task_state = task.get("state")
    attempt_raw = task.get("attempt", 1)
    attempt = int(attempt_raw)
    attempt_ok = expected_attempt is None or attempt == expected_attempt
    if action == "claim":
        admit = capacity is not None and running_count < capacity and task_state == "queued" and attempt_ok
        next_state: str | None = "running"
    elif action == "transition":
        admit = (expected_state is None or task_state == expected_state) and attempt_ok
        next_state = target_state
    elif action == "heartbeat":
        admit = task_state == "running" and attempt_ok
        next_state = "running"
    else:
        admit = task_state in {"queued", "running"}
        next_state = "cancelled"
    if (
        type(task_state) is str
        and type(attempt_raw) is int
        and (capacity is None or type(capacity) is int)
        and (expected_attempt is None or type(expected_attempt) is int)
    ):
        reply = NativeProbe.request("--completion-probe", "watchdog-scheduler-policy", {
            "kind": "guard_transition",
            "action": action,
            "task_state": task_state,
            "attempt": attempt_raw,
            "capacity": capacity,
            "running_count": running_count,
            "target_state": target_state,
            "expected_state": expected_state,
            "expected_attempt": expected_attempt,
        })
        expected_next = next_state if admit else None
        if (
            isinstance(reply, dict)
            and set(reply) == {"ok", "error", "admit", "next_state"}
            and reply["ok"] is True
            and reply["error"] == ""
            and reply["admit"] is admit
            and reply["next_state"] == expected_next
        ):
            return reply["admit"]
    return admit


def _exact_scheduler_state(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "watchdog-scheduler-state-policy", payload)
    if not isinstance(reply, dict) or reply != fallback:
        return fallback
    return reply if all(type(reply[k]) is type(fallback[k]) for k in fallback) else fallback


def enqueue_task(
    project: Path,
    run_id: str,
    *,
    priority: int = 0,
    independent_slices: int = 1,
    requested_workers: int = 1,
    max_retries: int = 0,
    partial_result_id: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        valid = bool(run_id) and isinstance(run_id, str)
        partial = str(partial_result_id) if partial_result_id else None
        keep_from = max(0, len(payload["tasks"]) + 1 - MAX_TASKS)
        expected = {
            "ok": valid, "error": "" if valid else "run_id is required",
            "record_fields": None if not valid else {
                "run_id": run_id, "priority": int(priority),
                "independent_slices": max(0, int(independent_slices)),
                "requested_workers": max(1, int(requested_workers)),
                "attempt": 1, "max_attempts": max(1, int(max_retries) + 1),
                "state": "queued", "partial_result_id": partial,
            },
            "keep_from_index": keep_from if valid else 0,
        }
        plan = _exact_scheduler_state({
            "kind": "plan_enqueue", "run_id": run_id if isinstance(run_id, str) else None,
            "priority": int(priority), "independent_slices": int(independent_slices),
            "requested_workers": int(requested_workers), "max_retries": int(max_retries),
            "partial_result_id": partial, "existing_count": len(payload["tasks"]), "max_tasks": MAX_TASKS,
        }, expected)
        if not plan["ok"] or plan["record_fields"] is None:
            raise ValueError(plan["error"])
        f = plan["record_fields"]
        task = {
            "task_id": uuid.uuid4().hex, "run_id": f["run_id"],
            "project_id": _opaque_project_id(project), "priority": f["priority"],
            "independent_slices": f["independent_slices"], "requested_workers": f["requested_workers"],
            "attempt": f["attempt"], "max_attempts": f["max_attempts"], "state": f["state"],
            "queued_at": now, "updated_at": now,
        }
        if f["partial_result_id"]:
            task["partial_result_id"] = f["partial_result_id"]
        payload["tasks"] = [*payload["tasks"], task][plan["keep_from_index"]:]
        _write_scheduler(path, payload)
    _safe_event(project, "task.queued", run_id=run_id, task_id=task["task_id"], state="queued")
    return task


def claim_next(project: Path, *, capacity: int = 1) -> dict[str, Any] | None:
    """Claim the highest-priority queued task when capacity is available."""

    if capacity < 1:
        raise ValueError("capacity must be positive")
    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        selected = _select_claim_next_index(payload["tasks"], capacity)
        if selected is None:
            return None
        target = payload["tasks"][selected]
        target["state"] = "running"
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_scheduler(path, payload)
    _safe_event(project, "task.claimed", run_id=str(target["run_id"]), task_id=str(target["task_id"]), state="running")
    return target


def claim_task(project: Path, task_id: str, *, capacity: int = 1, expected_attempt: int | None = None) -> dict[str, Any] | None:
    """Claim one specific queued task without allowing another task to win the race."""

    if capacity < 1:
        raise ValueError("capacity must be positive")
    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        running = [task for task in payload["tasks"] if task.get("state") == "running"]
        if len(running) >= capacity:
            return None
        for task in payload["tasks"]:
            if task.get("task_id") != task_id or task.get("state") != "queued":
                continue
            if not _guard_task_action(
                action="claim", task=task, capacity=capacity,
                running_count=len(running), expected_attempt=expected_attempt,
            ):
                return None
            task["state"] = "running"
            task["updated_at"] = datetime.now(timezone.utc).isoformat()
            _write_scheduler(path, payload)
            break
        else:
            return None
    _safe_event(project, "task.claimed", run_id=str(task["run_id"]), task_id=task_id, state="running")
    return task


def transition_task(
    project: Path,
    task_id: str,
    state: str,
    *,
    expected_state: str | None = None,
    expected_attempt: int | None = None,
) -> dict[str, Any] | None:
    """Transition a task; with expectations, skip a task another owner has since moved."""

    if state not in TASK_STATES:
        raise ValueError(f"unsupported task state: {state}")
    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        for task in payload["tasks"]:
            if task.get("task_id") != task_id:
                continue
            if not _guard_task_action(
                action="transition", task=task, target_state=state,
                expected_state=expected_state, expected_attempt=expected_attempt,
            ):
                return None
            task["state"] = state
            task["updated_at"] = datetime.now(timezone.utc).isoformat()
            _write_scheduler(path, payload)
            break
        else:
            return None
    _safe_event(project, "task.transitioned", run_id=str(task["run_id"]), task_id=task_id, state=state)
    return task


def heartbeat_task(project: Path, task_id: str, *, expected_attempt: int | None = None) -> dict[str, Any] | None:
    """Refresh a running task lease without changing its lifecycle state."""

    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        for task in payload["tasks"]:
            if task.get("task_id") != task_id or task.get("state") != "running":
                continue
            if not _guard_task_action(action="heartbeat", task=task, expected_attempt=expected_attempt):
                return None
            task["updated_at"] = datetime.now(timezone.utc).isoformat()
            _write_scheduler(path, payload)
            break
        else:
            return None
    _safe_event(project, "task.heartbeat", run_id=str(task["run_id"]), task_id=task_id, state="running")
    return task


def checkpoint_task(project: Path, task_id: str, result_id: str) -> dict[str, Any] | None:
    """Record an opaque partial-result checkpoint for later retry/resume."""

    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        valid = bool(result_id) and isinstance(result_id, str)
        target_idx = next(
            (i for i, t in enumerate(payload["tasks"]) if t.get("task_id") == task_id and t.get("state") == "running"),
            None,
        ) if valid else None
        plan = _exact_scheduler_state({
            "kind": "plan_checkpoint", "task_id": task_id,
            "result_id": result_id if isinstance(result_id, str) else None,
            "tasks": [{"task_id": t.get("task_id"), "state": t.get("state")} for t in payload["tasks"]],
        }, {"ok": valid, "error": "" if valid else "result_id is required", "target_index": target_idx})
        if not plan["ok"]:
            raise ValueError(plan["error"])
        if plan["target_index"] is None:
            return None
        task = payload["tasks"][plan["target_index"]]
        now_iso = datetime.now(timezone.utc).isoformat()
        task.update(partial_result_id=result_id, partial_updated_at=now_iso, updated_at=now_iso)
        _write_scheduler(path, payload)
    _safe_event(project, "worker.partial", run_id=str(task["run_id"]), task_id=task_id, state="paused", result_id=result_id)
    return task


def cancel_task(project: Path, task_id: str) -> dict[str, Any] | None:
    """Cancel a queued or running task through the standard terminal transition."""

    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        for task in payload["tasks"]:
            if task.get("task_id") != task_id or not _guard_task_action(action="cancel", task=task):
                continue
            task["state"] = "cancelled"
            task["updated_at"] = datetime.now(timezone.utc).isoformat()
            _write_scheduler(path, payload)
            break
        else:
            return None
    _safe_event(project, "task.cancelled", run_id=str(task["run_id"]), task_id=task_id, state="cancelled")
    return task


def _requeue_target(tasks, task_id):
    """Stop at the first failed match, even if its attempt budget is exhausted."""
    rows = []
    index = None
    for i, task in enumerate(tasks):
        matches = task.get("task_id") == task_id
        state = task.get("state")
        if len(tasks) <= MAX_TASKS:
            rows.append([matches, state if isinstance(state, str) and state in TASK_STATES else ""])
        if matches and state == "failed":
            index = i
            break
    try:
        if rows and NativeProbe.available():
            reply = NativeProbe.request("--completion-probe", "watchdog-requeue-target", {"rows": rows})
            if type(reply) is dict and reply == {"index": index} and type(reply["index"]) is type(index):
                index = reply["index"]
    except (OSError, RuntimeError, ValueError):
        pass
    return None if index is None else tasks[index]


def retry_task(project: Path, task_id: str, *, expected_attempt: int | None = None) -> dict[str, Any] | None:
    """Requeue a failed task only while its bounded retry budget remains."""

    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        task = _requeue_target(payload["tasks"], task_id)
        if task is None:
            return None
        next_attempt = _next_attempt(task, expected_attempt, require_partial=False)
        if next_attempt is None:
            return None
        task["attempt"] = next_attempt
        task["state"] = "queued"
        task["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_scheduler(path, payload)
    _safe_event(
        project,
        "task.requeued",
        run_id=str(task["run_id"]),
        task_id=task_id,
        state="queued",
        result_id=str(task.get("partial_result_id")) if task.get("partial_result_id") else None,
    )
    return task


def resume_task(project: Path, task_id: str, *, expected_attempt: int | None = None) -> dict[str, Any] | None:
    """Requeue a failed task and retain its opaque partial-result resume token."""

    path = scheduler_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        task = _requeue_target(payload["tasks"], task_id)
        if task is None:
            return None
        next_attempt = _next_attempt(task, expected_attempt, require_partial=True)
        if next_attempt is None:
            return None
        task["attempt"] = next_attempt
        task["state"] = "queued"
        task["resume_requested_at"] = datetime.now(timezone.utc).isoformat()
        task["updated_at"] = task["resume_requested_at"]
        _write_scheduler(path, payload)
    _safe_event(
        project,
        "task.resumed",
        run_id=str(task["run_id"]),
        task_id=task_id,
        state="queued",
        result_id=str(task["partial_result_id"]),
    )
    return task


def _next_attempt(task: dict, expected_attempt: int | None, *, require_partial: bool) -> int | None:
    if NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "scheduler-next-attempt", {
            "attempt": task.get("attempt", 1), "max_attempts": task.get("max_attempts", 1),
            "expected_attempt": expected_attempt, "require_partial": require_partial,
            "has_partial": bool(task.get("partial_result_id")),
        })
        if result is not None and set(result) == {"next_attempt"}:
            attempt = result["next_attempt"]
            if attempt is None or type(attempt) is int:
                return attempt
    return _next_attempt_reference(task, expected_attempt, require_partial=require_partial)


def _next_attempt_reference(
    task: dict, expected_attempt: int | None, *, require_partial: bool,
) -> int | None:
    if expected_attempt is not None and int(task.get("attempt", 1)) != expected_attempt:
        return None
    if require_partial and not task.get("partial_result_id"):
        return None
    attempt = int(task.get("attempt", 1))
    return attempt + 1 if attempt < int(task.get("max_attempts", 1)) else None


def recover_stale_tasks(project: Path, *, stale_after_seconds: int = 3600) -> list[dict[str, Any]]:
    """Mark queued/running tasks stale so maintenance can apply bounded retry."""

    if stale_after_seconds < 1:
        raise ValueError("stale_after_seconds must be positive")
    path = scheduler_path(project)
    recovered: list[dict[str, Any]] = []
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)
    with project_state_lock(project), state_lock(path):
        payload = _read_scheduler(path)
        for task in _stale_tasks(payload["tasks"], cutoff):
            task["state"] = "failed"
            task["updated_at"] = datetime.now(timezone.utc).isoformat()
            recovered.append(task)
        if recovered:
            _write_scheduler(path, payload)
    for task in recovered:
        _safe_event(project, "task.recovered", run_id=str(task["run_id"]), task_id=str(task["task_id"]), state="failed")
    return recovered


def _stale_tasks(tasks: list[dict[str, Any]], cutoff: datetime) -> Iterable[dict[str, Any]]:
    if tasks and NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "scheduler-stale-tasks", {
            "tasks": tasks, "cutoff": cutoff.isoformat(),
        })
        if result is not None and set(result) == {"indexes"}:
            indexes = result["indexes"]
            if (type(indexes) is list
                    and all(type(index) is int and 0 <= index < len(tasks) for index in indexes)
                    and indexes == sorted(set(indexes))):
                return [tasks[index] for index in indexes]
    return _stale_tasks_reference(tasks, cutoff)


def _stale_tasks_reference(tasks: list[dict[str, Any]], cutoff: datetime) -> Iterable[dict[str, Any]]:
    for task in tasks:
        if task.get("state") not in {"queued", "running"}:
            continue
        try:
            updated = datetime.fromisoformat(str(task.get("updated_at")))
        except (TypeError, ValueError):
            continue
        if updated < cutoff:
            yield task


def _read_scheduler(path: Path) -> dict[str, Any]:
    payload = read_json_object(path)
    valid = payload.get("schema_version") == SCHEMA_VERSION and isinstance(payload.get("tasks"), list)
    if payload:
        res = _exact_scheduler_state(
            {"kind": "normalize_state", "schema_version": payload.get("schema_version"),
             "tasks_is_list": isinstance(payload.get("tasks"), list)},
            {"valid": valid, "reset_empty": not valid},
        )
        valid = res["valid"]
    return payload if valid else {"schema_version": SCHEMA_VERSION, "tasks": []}


def _write_scheduler(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_json(path, payload)


def _opaque_project_id(project: Path) -> str:
    return hashlib.sha256(str(project.resolve()).encode("utf-8")).hexdigest()


def _safe_event(project: Path, event_type: str, *, run_id: str, task_id: str, state: str, result_id: str | None = None) -> None:
    try:
        emit_event(project, event_type, run_id=run_id, task_id=task_id, state=state, result_id=result_id)
    except (OSError, ValueError):
        return
