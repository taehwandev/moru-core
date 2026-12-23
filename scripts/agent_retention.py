"""Bounded local retention policy for Moru Core runtime state.

Owner: runtime retention. Allowed imports: state, locks, and native transport.
Forbidden imports: workflow dispatch and lifecycle controllers.
Callers/tests: agent_os_maintenance and test_agent_retention.
Verification: compare preview counts, locked application, and Python fallback.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from agent_execution_capsule_state import atomic_write_json, read_json_object
from agent_ipc import events_path
from agent_run_registry import SETTLED_RUN_STATES, registry_path
from agent_scheduler import scheduler_path
from agent_state_lock import project_state_lock, state_lock
from support.native_probe_transport import NativeProbe


# Scheduler tasks end in any of these. Runs do not: a `failed` run is one a
# later session recovers, and pruning its record while its directory stayed
# left a packet nothing could settle. A run record is pruned only once it is
# settled, which is what the run-evidence policy also calls finished.
TERMINAL_STATES = {"completed", "failed", "cancelled"}
RUN_TERMINAL_STATES = frozenset(SETTLED_RUN_STATES)
_RETENTION_FIELDS = {
    "runs": ("run_id", "state", "updated_at", "queued_at"),
    "tasks": ("state", "updated_at", "queued_at"),
    "events": ("created_at",),
}
_MAX_NATIVE_RECORDS = 16_384


def prune_runtime_state(
    project: Path,
    *,
    retention_seconds: int = 30 * 24 * 60 * 60,
    max_records: int = 100,
    apply: bool = True,
    assume_settled: Iterable[str] = (),
    protected_runs: Iterable[str] = (),
) -> dict[str, int]:
    """Prune old terminal records; with ``apply`` false only count them.

    ``assume_settled`` lets a report count run records a settlement pass in the
    same maintenance run would have settled first; ``protected_runs`` names run
    records kept whatever their age (a live owner active moments ago). A report
    takes no lock and writes nothing, so it creates nothing in the checkout it
    inspects.
    """

    if retention_seconds < 1 or max_records < 1:
        raise ValueError("retention_seconds and max_records must be positive")
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=retention_seconds)
    settled = frozenset(assume_settled)
    held = frozenset(protected_runs)
    targets = (
        (registry_path(project), "runs", RUN_TERMINAL_STATES),
        (scheduler_path(project), "tasks", TERMINAL_STATES),
        (events_path(project), "events", TERMINAL_STATES),
    )
    if not apply:
        histories = {}
        for path, key, _ in targets:
            records = read_json_object(path).get(key)
            histories[key] = records if isinstance(records, list) else []
        if any(histories.values()) and NativeProbe.available():
            counts = _preview_counts(histories, cutoff, max_records, settled, held)
            if counts is not None:
                return counts
        return {
            key: _plan_prune_reference(
                histories[key], key, cutoff, max_records, terminal, settled, held
            )[0]
            for _, key, terminal in targets
        }
    with project_state_lock(project):
        return {
            key: _apply_prune_file(path, key, cutoff, max_records, terminal, settled, held)
            for path, key, terminal in targets
        }


def _retention_rows(records: list, key: str) -> list | None:
    """Preserve index positions while keeping unrelated fields in the locked source."""
    fields = _RETENTION_FIELDS.get(key)
    if not fields or len(records) > _MAX_NATIVE_RECORDS:
        return None
    rows = []
    for row in records:
        if not isinstance(row, dict):
            rows.append(None)
            continue
        fields_only = {field: row[field] for field in fields if field in row}
        if any(value is not None and type(value) is not str for value in fields_only.values()):
            return None
        rows.append(fields_only)
    return rows


def _preview_counts(
    histories: dict[str, list], cutoff: datetime, limit: int,
    settled: frozenset[str], held: frozenset[str],
) -> dict[str, int] | None:
    """Count all histories in one request without sending unrelated record data."""
    if sum(map(len, histories.values())) > _MAX_NATIVE_RECORDS:
        return None
    payload = {}
    for key in _RETENTION_FIELDS:
        rows = _retention_rows(histories[key], key)
        if rows is None:
            return None
        payload[key] = rows
    counts = NativeProbe.request("--completion-probe", "maintenance-retention-counts", {
        **payload, "cutoff": cutoff.isoformat(), "limit": limit,
        "run_terminal": sorted(RUN_TERMINAL_STATES), "terminal": sorted(TERMINAL_STATES),
        "settled": sorted(settled), "held": sorted(held),
    })
    if type(counts) is not dict or counts.keys() != histories.keys():
        return None
    if any(type(n) is not int or not 0 <= n <= len(histories[key]) for key, n in counts.items()):
        return None
    return {key: counts[key] for key in histories}


def _apply_prune_file(
    path: Path,
    key: str,
    cutoff: datetime,
    max_records: int,
    terminal_states: frozenset[str] | set[str],
    assume_settled: frozenset[str],
    held: frozenset[str],
) -> int:
    with state_lock(path):
        payload = read_json_object(path)
        removed, kept = _plan_prune(
            payload, key, cutoff, max_records, terminal_states, assume_settled, held
        )
        if removed:
            payload[key] = kept
            atomic_write_json(path, payload)
        return removed


def _plan_prune(
    payload: dict,
    key: str,
    cutoff: datetime,
    max_records: int,
    terminal_states: frozenset[str] | set[str],
    assume_settled: frozenset[str],
    held: frozenset[str],
) -> tuple[int, list]:
    records = payload.get(key)
    if not isinstance(records, list):
        return 0, []
    rows = _retention_rows(records, key) if records and NativeProbe.available() else None
    if rows is not None:
        result = NativeProbe.request("--completion-probe", "maintenance-retention", {
            "records": rows, "key": key, "cutoff": cutoff.isoformat(), "limit": max_records,
            "terminal": sorted(terminal_states), "settled": sorted(assume_settled), "held": sorted(held),
            "compact": True,
        })
        if type(result) is dict and set(result) == {"unchanged"}:
            count = result["unchanged"]
            if (type(count) is int and count == len(records) and None not in rows
                    and (key != "events" or count <= max_records)):
                return 0, records.copy()
        if type(result) is dict and set(result) == {"keep"}:
            indexes = result["keep"]
            if (type(indexes) is list
                    and all(type(index) is int and 0 <= index < len(records) for index in indexes)
                    and indexes == sorted(set(indexes))):
                return len(records) - len(indexes), [records[index] for index in indexes]
    return _plan_prune_reference(records, key, cutoff, max_records, terminal_states, assume_settled, held)


def _plan_prune_reference(
    records: list, key: str, cutoff: datetime, max_records: int,
    terminal_states: frozenset[str] | set[str],
    assume_settled: frozenset[str], held: frozenset[str],
) -> tuple[int, list]:
    active_indexes: list[int] = []
    terminal_indexes: list[int] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            continue
        if key == "events":
            terminal = True
            timestamp = record.get("created_at")
        else:
            terminal = record.get("state") in terminal_states or (
                key == "runs" and str(record.get("run_id") or "") in assume_settled
            )
            timestamp = record.get("updated_at") or record.get("queued_at")
            if key == "runs" and str(record.get("run_id") or "") in held:
                terminal = False
        try:
            old = datetime.fromisoformat(str(timestamp))
        except (TypeError, ValueError):
            old = datetime.now(timezone.utc)
        if old.tzinfo is None:
            old = old.replace(tzinfo=timezone.utc)
        if not terminal:
            active_indexes.append(index)
        elif old >= cutoff:
            terminal_indexes.append(index)
    # max_records bounds retained terminal history only; active state is never
    # discarded merely because the history limit was reached.
    keep_indexes = set(active_indexes + terminal_indexes[-max_records:])
    kept = [record for index, record in enumerate(records) if index in keep_indexes]
    return len(records) - len(kept), kept
