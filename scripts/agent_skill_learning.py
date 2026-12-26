"""Content-free skill state orchestration; no gate, shell/model, or writer imports."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json
from agent_skill_catalog import normalize_feedback_signal
from agent_skill_curator import curate_observations
from agent_skill_history import SkillHistory
from agent_skill_state import (
    CANDIDATE_ID_RE,
    DEFAULT_REVIEW_THRESHOLD,
    SCHEMA_VERSION,
    candidate_id as _candidate_id,
    candidate_lock_path as _candidate_lock_path,
    occurrence_lock_path as _occurrence_lock_path,
    candidate_occurrence_count as _candidate_occurrence_count,
    completed_path as _completed_path,
    json_count as _json_count,
    now as _now,
    observation_dir as _observation_dir,
    opaque_key as _opaque_key,
    read_json as _read_json,
    review_queue_path as _review_queue_path,
    safe_slug as _safe_slug,
    staged_path as _staged_path,
    transition_record as _transition_record,
    valid_candidate_record as _valid_candidate_record,
)
from agent_skill_draft import draft_binding
from agent_state_lock import state_lock
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


MAX_STAGED = 100


def record_observation(
    root: Path,
    *,
    occurrence_id: str,
    skill_id: str,
    signal: str,
    gap_type: str = "",
) -> dict[str, Any]:
    """Record one observation, optionally preserving a safe gap slug."""

    if not _safe_slug(skill_id):
        return {"created": False, "reason": "unsafe_observation_fields"}
    if normalize_feedback_signal(signal) != signal:
        return {"created": False, "reason": "unknown_feedback_signal"}
    gap_type = gap_type.strip()
    if gap_type and not _safe_slug(gap_type):
        return {"created": False, "reason": "unsafe_observation_fields"}
    occurrence_key = _opaque_key(occurrence_id)
    if not occurrence_key:
        return {"created": False, "reason": "missing_occurrence_id"}

    candidate_id = _candidate_id(skill_id, signal)
    observation_id = _opaque_key(f"{candidate_id}:{occurrence_key}")
    relative_path = _observation_dir() / f"{observation_id}.json"
    path = root / relative_path
    try:
        # The occurrence, not the candidate, is the scope of the invariant: a
        # reusable gap may produce at most one observation per run. Locking per
        # candidate let two different skill/signal pairs from the same run each
        # pass their own existence check and store a second observation.
        with state_lock(root / _occurrence_lock_path(occurrence_key)):
            if path.exists():
                return {
                    "created": False,
                    "idempotent": True,
                    "observation_id": observation_id,
                    "candidate_id": candidate_id,
                    "status": "observed",
                    "relative_path": str(relative_path),
                }
            existing = _observation_for_occurrence(root, occurrence_key)
            if existing is not None:
                return {
                    "created": False,
                    "reason": "occurrence_already_observed",
                    "observation_id": str(existing.get("observation_id") or ""),
                    "candidate_id": str(existing.get("candidate_id") or ""),
                    "status": "observed",
                }
            # Distinct occurrences for one candidate may be written in the same
            # clock tick. Serialize a candidate-local order so curation never
            # guesses the active occurrence from a tied wall-clock timestamp.
            with state_lock(root / _candidate_lock_path(candidate_id)):
                payload = {
                    "schema_version": SCHEMA_VERSION,
                    "observation_id": observation_id,
                    "candidate_id": candidate_id,
                    "skill_id": skill_id,
                    "signal": signal,
                    "occurrence_key": occurrence_key,
                    "candidate_order": _next_candidate_order(root, candidate_id),
                    "status": "observed",
                    "created_at": _now(),
                    "privacy": "safe_slugs_and_opaque_ids_only",
                }
                if gap_type:
                    payload["gap_type"] = gap_type
                atomic_write_json(path, payload)
    except (OSError, ValueError) as error:
        return {"created": False, "reason": "write_failed", "error": error.__class__.__name__}
    return {
        "created": True,
        "idempotent": False,
        "observation_id": observation_id,
        "candidate_id": candidate_id,
        "status": "observed",
        "relative_path": str(relative_path),
    }


def _observation_for_occurrence(root: Path, occurrence_key: str) -> dict[str, Any] | None:
    """Return the observation already stored for this run, if any.

    Scanning rather than indexing keeps records written before this invariant
    existed subject to it, and the observation store stays small because one
    run may now contribute at most one file.
    """

    directory = root / _observation_dir()
    if not directory.is_dir():
        return None
    paths = ordered_paths(directory, "*.json")
    first = SkillHistory.selected("skill-history-first", paths, occurrence_key)
    if first == []:
        return None
    if first is not None and len(first) == 1:
        record = _read_json(first[0])
        if record.get("occurrence_key") == occurrence_key:
            return record
    for candidate in paths:
        record = _read_json(candidate)
        if isinstance(record, dict) and record.get("occurrence_key") == occurrence_key:
            return record
    return None


def _next_candidate_order(root: Path, candidate_id: str) -> int:
    """Return the next persisted order while the candidate lock is held."""

    paths = list((root / _observation_dir()).glob("*.json"))
    order = SkillHistory.read("skill-history-order", paths, candidate_id)
    if type(order) is int and 1 <= order < 2**64:
        return order
    latest = 0
    for path in paths:
        payload = _read_json(path)
        value = payload.get("candidate_order")
        if (
            payload.get("candidate_id") == candidate_id
            and isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 1
        ):
            latest = max(latest, value)
    return latest + 1


def _native_review_decision_validate(
    candidate_id: str, decision: str, gap_type: str, change_type: str, promotion_target: str,
    *, occurrences: int, min_occurrences: int, has_draft: bool, staged_full: bool,
    restaging: bool, existing_gaps: list[str],
) -> tuple[str, str, str, list[str]]:
    if not CANDIDATE_ID_RE.fullmatch(candidate_id):
        expected: tuple[str, str, str, list[str]] = ("invalid_candidate_id", "", "", [])
    elif decision not in {"no_change", "stage_patch"}:
        expected = ("invalid_review_decision", "", "", [])
    elif occurrences < max(1, int(min_occurrences)):
        expected = ("candidate_observations_missing", "", "", [])
    elif decision == "stage_patch" and not all(_safe_slug(v) for v in (gap_type, change_type, promotion_target)):
        expected = ("unsafe_review_fields", "", "", [])
    elif decision == "stage_patch" and not has_draft:
        expected = ("skill_draft_required", "", "", [])
    elif decision == "stage_patch" and not restaging and staged_full:
        expected = ("staged_queue_full", "", "", [])
    else:
        merged = (
            [gap_type, *(g for g in existing_gaps if g != gap_type)][:4]
            if gap_type and _safe_slug(gap_type) else existing_gaps[:4]
        )
        status = "no_change" if decision == "no_change" else "staged_patch"
        next_action = "none" if decision == "no_change" else "separate_verified_skill_maintenance"
        expected = ("", status, next_action, merged)
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "hook-skill-feedback-policy", {
            "kind": "review_decision_validate", "candidate_id": candidate_id, "decision": decision,
            "promotion_target_canonical": True, "gap_type": gap_type, "change_type": change_type,
            "promotion_target": promotion_target,
            "context": {
                "occurrences": occurrences, "min_occurrences": int(min_occurrences),
                "has_reviewed_draft": has_draft, "staged_full": staged_full,
                "restaging": restaging, "existing_gaps": existing_gaps,
            },
        })
        if type(reply) is dict:
            if expected[0] and reply == {"ok": False, "reason": expected[0]}:
                return expected
            if not expected[0] and reply == {"ok": True, "status": expected[1], "next_action": expected[2], "merged_gaps": expected[3]}:
                return "", reply["status"], reply["next_action"], reply["merged_gaps"]
    return expected


def review_candidate(
    root: Path,
    candidate_id: str,
    *,
    decision: str,
    gap_type: str = "",
    change_type: str = "",
    promotion_target: str = "",
    min_occurrences: int = DEFAULT_REVIEW_THRESHOLD,
) -> dict[str, Any]:
    if not CANDIDATE_ID_RE.fullmatch(candidate_id):
        return {"updated": False, "reason": "invalid_candidate_id"}
    if decision not in {"no_change", "stage_patch"}:
        return {"updated": False, "reason": "invalid_review_decision"}
    queue_path = root / _review_queue_path(candidate_id)
    staged_file = root / _staged_path(candidate_id)
    with state_lock(root / _candidate_lock_path(candidate_id)):
        queued = _read_json(queue_path)
        restaging = False
        if not _valid_candidate_record(queued, candidate_id, expected_status="review_ready"):
            staged = _read_json(staged_file) if decision == "stage_patch" else {}
            if not _valid_candidate_record(staged, candidate_id, expected_status="staged_patch"):
                return {"updated": False, "reason": "candidate_not_found"}
            queued = staged
            restaging = True
        occurrences = _candidate_occurrence_count(root, candidate_id)
        reviewed_draft = draft_binding(root, candidate_id)
        existing_gaps = [g for g in (queued.get("gap_types") or []) if isinstance(g, str) and _safe_slug(g)]
        cap_lock = (
            state_lock(root / "skill-learning" / "locks" / "staged-cap.json")
            if decision == "stage_patch" and not restaging
            else nullcontext()
        )
        with cap_lock:
            staged_full = (
                decision == "stage_patch" and not restaging
                and _json_count(root / "skill-learning" / "staged") >= MAX_STAGED
            )
            reason, status, next_action, merged_gaps = _native_review_decision_validate(
                candidate_id, decision, gap_type, change_type, promotion_target,
                occurrences=occurrences, min_occurrences=min_occurrences,
                has_draft=bool(reviewed_draft), staged_full=staged_full,
                restaging=restaging, existing_gaps=existing_gaps,
            )
            if reason:
                return {"updated": False, "reason": reason}
            payload = {
                **queued, "gap_types": merged_gaps, "status": status,
                "reviewed_at": _now(), "review_decision": decision, "next_action": next_action,
            }
            if decision == "stage_patch":
                payload.update(
                    gap_type=gap_type, change_type=change_type, promotion_target=promotion_target,
                    **reviewed_draft,
                )
                destination = staged_file
            else:
                destination = root / _completed_path(candidate_id)
            try:
                if restaging:
                    atomic_write_json(destination, payload)
                else:
                    _transition_record(queue_path, destination, payload)
            except (OSError, ValueError) as error:
                return {"updated": False, "reason": "write_failed", "error": error.__class__.__name__}
    return {"updated": True, "candidate_id": candidate_id, "status": status}
