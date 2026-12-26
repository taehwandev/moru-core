"""Content-free follow-up checks for the current skill-learning occurrence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_retrospective_observation import (
    _recorded_observation_failures,
    _requires_observation,
    _valid_observation_identity,
)
from agent_skill_history import SkillHistory
from agent_skill_state import (
    CANDIDATE_ID_RE,
    CURRENT_TASK_REVIEW_THRESHOLD,
    candidate_gap_types,
    candidate_occurrence_count,
    completed_path,
    observation_dir,
    opaque_key,
    read_json,
    review_queue_path,
    safe_slug,
    staged_path,
    valid_candidate_record,
)
from support.native_probe_transport import NativeProbe


__all__ = ["skill_followup_failures"]


def skill_followup_failures(
    *,
    state_root: Path,
    preflight: dict[str, Any],
    gate_evidence_ledger: dict[str, Any] | None = None,
) -> list[str]:
    """Report unfinished learning triggered by the current opaque occurrence.

    Historical candidates are deliberately ignored. Returned diagnostics contain
    only fixed labels and opaque candidate identities.
    """

    occurrence_key = opaque_key(str(preflight.get("agent_run_id") or ""))
    if not occurrence_key:
        return ["skill follow-up occurrence unavailable"]

    # Reuse the current selection only within this check. The recorded skill
    # and follow-up state still have independent validation rules.
    fields = _retrospective_fields(gate_evidence_ledger)
    current = list(_current_records(
        state_root / observation_dir(), occurrence_key, require_snapshot=_requires_observation(fields),
    ))
    failures = set(_recorded_observation_failures(
        occurrence_key=occurrence_key,
        fields=fields,
        observations=(row for row, _ in current),
    ))
    candidates: dict[str, set[str]] = {}
    counts: dict[str, int] = {}
    for payload, count in current:
        candidate = str(payload.get("candidate_id") or "")
        if not _valid_current_observation(payload, occurrence_key):
            suffix = f": candidate={candidate}" if CANDIDATE_ID_RE.fullmatch(candidate) else ""
            failures.add(f"skill follow-up current observation invalid{suffix}")
            continue
        gap_type = str(payload.get("gap_type") or "").strip()
        counts[candidate] = count
        candidates.setdefault(candidate, set())
        if gap_type:
            candidates[candidate].add(gap_type)

    for candidate in sorted(candidates):
        # Only a confirmed positive count saves a second history read. A
        # shortcut must never suppress the existing follow-up checks.
        if (counts[candidate] < CURRENT_TASK_REVIEW_THRESHOLD
                and candidate_occurrence_count(state_root, candidate) < CURRENT_TASK_REVIEW_THRESHOLD):
            continue
        failures.update(
            _candidate_failures(state_root, candidate, candidates[candidate])
        )
    return sorted(failures)


def _directory_stamp(directory: Path):
    try:
        meta = directory.stat()
    except OSError:
        return None
    return meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_ctime_ns


def _current_records(directory: Path, occurrence_key: str, *, require_snapshot: bool):
    before = _directory_stamp(directory)
    paths = list(directory.glob("*.json"))
    current = SkillHistory.current(paths, occurrence_key)
    # A legacy ordinal list alone cannot substantiate a recorded observation.
    if current is not None and (not require_snapshot or current[1] is not None):
        selected, snapshot = current
        observed = [(path, read_json(path), count) for path, count in selected.items()]
        if (before is not None
                and all(row.get("occurrence_key") == occurrence_key and row.get("observation_id") == path.stem
                        for path, row, _ in observed)
                and (snapshot is None or SkillHistory.snapshot_matches(paths, snapshot))
                and before == _directory_stamp(directory)):
            for _, row, count in observed:
                yield row, count
            return
    if before is None or before != _directory_stamp(directory):
        paths = list(directory.glob("*.json"))
    for path in paths:
        row = read_json(path)
        if row.get("occurrence_key") == occurrence_key:
            yield row, 0


def _native_followup_policy(mode: str, data: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "hook-skill-state-policy", {"kind": "followup_policy", "mode": mode, "data": data})
    return reply if type(reply) is dict else None


def _retrospective_fields(gate_evidence_ledger: dict[str, Any] | None) -> dict[str, Any]:
    """Read the retrospective fields the agent actually recorded.

    This used to read `preflight["route"]["gate_ledger"]`, which is the route
    snapshot frozen at `start`: its entries carry `gate`, `status`, `signal` and
    `evidence`, and never a `fields` key at all. Across 99 recorded runs not one
    carried fields, so the lookup returned `{}` every time and the observation
    check below could never see a `reusable_gap` to verify. The recorded fields
    live in the gate evidence ledger, which is the file `gate` and `gate-batch`
    write and the finish check has already read and validated by this point.

    The last matching entry wins: re-recording a gate is how a correction is
    made, and the correction is what the finish is judging.
    """

    if not gate_evidence_ledger:
        return {}
    ledger = gate_evidence_ledger
    expected: dict[str, Any] = {}
    entries = ledger.get("entries")
    if isinstance(entries, list):
        fields: dict[str, Any] = {}
        for item in entries:
            if not isinstance(item, dict) or item.get("gate") != "retrospective check":
                continue
            recorded = item.get("fields")
            if isinstance(recorded, dict):
                fields = recorded
        if fields:
            expected = fields
    if not expected:
        entry_fields = ledger.get("entry_fields")
        if isinstance(entry_fields, dict):
            recorded = entry_fields.get("retrospective check")
            if isinstance(recorded, dict):
                expected = recorded
    reply = _native_followup_policy("retrospective_fields", {"gate_evidence_ledger": gate_evidence_ledger})
    if reply is not None and set(reply) == {"fields"} and reply["fields"] == expected:
        return reply["fields"]
    return expected


def _valid_current_observation(payload: dict[str, Any], occurrence_key: str) -> bool:
    gap_type = str(payload.get("gap_type") or "").strip()
    return (
        safe_slug(str(payload.get("skill_id") or ""))
        and (not gap_type or safe_slug(gap_type))
        and _valid_observation_identity(payload, occurrence_key)
    )


def _candidate_failures(
    state_root: Path,
    candidate: str,
    required_gap_types: set[str],
) -> set[str]:
    records = {
        "bounded review": state_root / review_queue_path(candidate),
        "verified maintenance": state_root / staged_path(candidate),
        "completed": state_root / completed_path(candidate),
    }
    existing = {state: path for state, path in records.items() if path.exists()}
    payload = read_json(next(iter(existing.values()))) if len(existing) == 1 else {}
    if len(existing) > 1:
        expected = {f"skill follow-up state invalid: candidate={candidate}"}
    elif not existing:
        expected = {f"skill follow-up curation pending: candidate={candidate}"}
    else:
        state = next(iter(existing))
        if state == "bounded review" and valid_candidate_record(payload, candidate, expected_status="review_ready"):
            expected = {f"skill follow-up curation pending: candidate={candidate}"} if not required_gap_types.issubset(candidate_gap_types(payload)) else {f"skill follow-up bounded review pending: candidate={candidate}"}
        elif state == "verified maintenance" and valid_candidate_record(payload, candidate, expected_status="staged_patch"):
            expected = {f"skill follow-up verified maintenance pending: candidate={candidate}"}
        elif state == "completed" and _valid_completed_record(payload, candidate):
            expected = set() if required_gap_types.issubset(candidate_gap_types(payload)) else {f"skill follow-up curation pending: candidate={candidate}"}
        else:
            expected = {f"skill follow-up state invalid: candidate={candidate}"}
    reply = _native_followup_policy("candidate_failures", {
        "candidate": candidate, "existing_states": list(existing),
        "payload": payload, "required_gap_types": sorted(required_gap_types),
    })
    if reply is not None and set(reply) == {"failures"} and type(reply["failures"]) is list and set(reply["failures"]) == expected:
        return set(reply["failures"])
    return expected


def _valid_completed_record(payload: dict[str, Any], candidate: str) -> bool:
    status = str(payload.get("status") or "")
    if status not in {"no_change", "applied", "rejected"}:
        expected = False
    elif not valid_candidate_record(payload, candidate, expected_status=status) or payload.get("next_action") != "none":
        expected = False
    elif status == "no_change":
        expected = payload.get("review_decision") == "no_change"
    else:
        expected = (
            payload.get("review_decision") == "stage_patch"
            and payload.get("maintenance_outcome") == status
            and safe_slug(str(payload.get("gap_type") or ""))
            and safe_slug(str(payload.get("change_type") or ""))
            and safe_slug(str(payload.get("promotion_target") or ""))
            and safe_slug(str(payload.get("verification_kind") or ""))
        )
    reply = _native_followup_policy("valid_completed", {"payload": payload, "candidate": candidate})
    if reply is not None and set(reply) == {"valid"} and reply["valid"] is expected:
        return reply["valid"]
    return expected
