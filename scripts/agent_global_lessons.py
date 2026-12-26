"""Local cross-agent lesson storage for missed workflow gates."""

from __future__ import annotations


import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agent_block_lessons import (
    MIN_SEEN_OFFSET, SURFACE_LIMIT, SURFACE_THRESHOLD, native_recurrence_facts, recurrence_entry,
    recurring_candidates, seen_offset,
)
from agent_lesson_store import promote_repaired_candidates, upsert_retrospective_candidate
from agent_skill_retention import checked_skill_summary, skill_learning_summary
from support.global_state import STATE_HOME_ENV, global_state_dir
from workflow_common import (
    REPAIR_CYCLE_LIMIT,
    REPAIR_POLICY,
    REPAIR_STOP_CONDITION,
    RESUME_SCOPE,
)
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths
from support.stage_timing import stage

SCHEMA_VERSION = 1
SAFE_SLUG_RE = re.compile(r"[^a-z0-9_]+")
LESSON_STATUSES = ("accepted", "promoted")
LESSON_SUMMARY_FIELDS = (
    "lesson_id", "failure_type", "root_cause", "next_action", "promotion_status",
)

# A bare `candidates=37` reads as bookkeeping, so a signature that had already
# recurred 89 times stayed invisible while agents reported a clean finish. At or
# above this many occurrences the summary names the signature instead of only
# counting it.
RECURRENCE_NOTICE_THRESHOLD = 3
MAX_NATIVE_RECURRENCE_ROWS = 4096


def state_home() -> Path:
    # Single definition, shared with the gates' global-vs-project discriminator
    # so the two can never disagree about which directory is the global install.
    return global_state_dir()


def lesson_summary(limit: int = 10) -> dict[str, Any]:
    with stage("lesson_summary"):
        return _lesson_summary(limit)


def _lesson_summary(limit: int) -> dict[str, Any]:
    root = state_home()
    summary: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "state_home": "env" if os.environ.get(STATE_HOME_ENV, "") else "default",
        "available": root.exists(),
        "accepted": [],
        "promoted": [],
    }
    records = None
    try:
        learning_present = (root / "skill-learning").is_dir()
        has_records = learning_present or (root / "lessons").is_dir()
    except OSError:
        learning_present = has_records = True
    if has_records and type(limit) is int and 0 <= limit <= 256 and NativeProbe.available():
        records = {"root": str(root), "limit": limit}
    inbox, native = _summary_parts(root / "lessons" / "inbox", records)
    summary.update(inbox)
    if not learning_present and native is None:
        summary["skill_learning"] = checked_skill_summary(root, None)
    elif native is not None and "skill_learning" in native:
        summary["skill_learning"] = checked_skill_summary(root, native["skill_learning"])
    else:
        # Older launchers return just the two lesson lists.
        summary["skill_learning"] = skill_learning_summary(root)
    for status in LESSON_STATUSES:
        summary[status] = native[status] if native is not None else _read_lessons(root / "lessons" / status, limit)
    return summary


def _native_summary_parts(inbox: dict | None, records: dict | None) -> tuple[dict | None, dict | None]:
    """Use one guarded read when both parts qualify. Never retry a declined group."""
    if inbox is None and records is None:
        return None, None
    if records is None:
        operation, payload = "lesson-inbox-summary", inbox
    elif inbox is None:
        operation, payload = "lesson-summary-records", records
    else:
        operation, payload = "lesson-summary-group", {"inbox": inbox, "records": records}
    try:
        reply = NativeProbe.request("--registry-read-probe", operation, payload)
    except UnicodeError:
        return None, None
    if type(reply) is not dict or reply.keys() != {"value"} or type(reply["value"]) is not dict:
        return None, None
    value = reply["value"]
    if records is None:
        return value, None
    if inbox is None:
        return None, _checked_records(value, records["limit"])
    if value.keys() != {"inbox", "records"}:
        return None, None
    return value["inbox"], _checked_records(value["records"], records["limit"])


def _checked_records(value, limit: int) -> dict | None:
    if type(value) is not dict or value.keys() - {"skill_learning"} != set(LESSON_STATUSES):
        return None
    for status in LESSON_STATUSES:
        rows = value[status]
        if type(rows) is not list or len(rows) > limit or not all(
            type(row) is dict and tuple(row) == LESSON_SUMMARY_FIELDS
            and all(type(field) is str for field in row.values())
            for row in rows
        ):
            return None
    return value


def write_retrospective_candidate(finish_result: dict[str, Any]) -> dict[str, Any]:
    if not finish_result.get("retrospective_required"):
        return {"created": False, "reason": "retrospective_not_required"}

    return upsert_retrospective_candidate(
        state_home(),
        retrospective_candidate(finish_result),
        occurrence_id=str(finish_result.get("occurrence_id") or ""),
    )


def promote_lessons_for_repair(occurrence_id: str, receipt_id: str) -> dict[str, Any]:
    """Promote this run's lesson candidates once a repair receipt verifies."""

    return promote_repaired_candidates(
        state_home(), occurrence_id=occurrence_id, receipt_id=receipt_id
    )


def retrospective_candidate(finish_result: dict[str, Any]) -> dict[str, Any]:
    missed_gates = [_slug(gate) for gate in finish_result.get("missed_gates", []) if gate]
    policy_failures = _policy_failure_count(finish_result)
    failure_type = _failure_type(missed_gates, policy_failures)
    root_cause = _root_cause(missed_gates, policy_failures)
    created_at = datetime.now(timezone.utc).isoformat()
    seed = {
        "failure_type": failure_type,
        "missed_gates": missed_gates,
        "policy_failure_count": policy_failures,
        "root_cause": root_cause,
        "next_action": "repair_verify_then_resume_failed_checkpoint",
    }
    lesson_id = hashlib.sha256(json.dumps(seed, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return {
        "schema_version": SCHEMA_VERSION,
        "lesson_id": lesson_id,
        "created_at": created_at,
        "created_at_compact": created_at.replace(":", "").replace("-", "").split(".")[0].replace("T", "-"),
        "source": "agent_finish_check",
        "status": "candidate",
        "failure_type": failure_type,
        "missed_gates": missed_gates,
        "policy_failure_count": policy_failures,
        "root_cause": root_cause,
        "next_action": "repair_verify_then_resume_failed_checkpoint",
        "required_retrospective_output": "immediate_correction_plan",
        "repair_rule": "improve_moru_doc_hook_validator_or_test_before_resume",
        "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
        "repair_policy": REPAIR_POLICY,
        "resume_rule": f"resume_{RESUME_SCOPE}_after_verified_improvement",
        "stop_rule": REPAIR_STOP_CONDITION,
        "durable_fix_rule": "apply_safe_scoped_fix_immediately_else_stop_for_owner",
        "promotion_target": "shared_doc_or_hook_or_test",
        "promotion_status": "repair_required",
        "privacy": "safe_slugs_only",
    }


def _policy_failure_count(finish_result: dict[str, Any]) -> int:
    return sum(
        1
        for signal in finish_result.get("gate_signals", [])
        if signal.get("gate") == "gate evidence policy" and signal.get("signal") == "FAIL"
    )


def _failure_type(missed_gates: list[str], policy_failures: int) -> str:
    if missed_gates and policy_failures:
        return "missed_gate_and_policy_failure"
    if missed_gates:
        return "missed_required_gate"
    if policy_failures:
        return "gate_evidence_policy_failure"
    return "finish_gate_failure"


def _root_cause(missed_gates: list[str], policy_failures: int) -> str:
    if missed_gates:
        return "missing_required_gate_evidence"
    if policy_failures:
        return "weak_gate_evidence"
    return "finish_failed_before_completion"


def _slug(value: str) -> str:
    normalized = SAFE_SLUG_RE.sub("_", value.strip().lower().replace("-", "_")).strip("_")
    return normalized or "unknown"


def _read_lessons(path: Path, limit: int) -> list[dict[str, Any]]:
    lessons: list[dict[str, Any]] = []
    if not path.exists():
        return lessons
    for lesson_path in sorted(path.glob("*.json"), reverse=True)[:limit]:
        try:
            lesson = json.loads(lesson_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        lessons.append({field: lesson.get(field, "") for field in LESSON_SUMMARY_FIELDS})
    return lessons


def _inbox_summary(path: Path) -> dict[str, Any]:
    return _summary_parts(path, None)[0]


def _summary_parts(path: Path, record_request: dict | None) -> tuple[dict[str, Any], dict | None]:
    """Read the candidate inbox once, for both numbers a summary reports.

    Counting the candidates and finding the most-repeated one each used to walk
    and parse the whole inbox. On this machine that is 905 files and 3.5 MB,
    read twice on every preflight -- profiled at 51 ms with a warm filesystem
    cache and 206 ms without, and it grows with the store rather than with the
    work. One pass answers both.
    """

    lesson_ids: dict[str, int] = {}
    source_rows: list[tuple[int | None, bool, int | None, int | None]] = []
    records: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    if path.exists():
        for lesson_path in ordered_paths(path, "*.json"):
            try:
                lesson = json.loads(lesson_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(lesson, dict):
                continue
            lesson_id = str(lesson.get("lesson_id") or "")
            # Intern identities locally so even legacy IDs never cross the probe.
            identity = lesson_ids.setdefault(lesson_id, len(lesson_ids)) if lesson_id else None
            marked = lesson.get("status") == "stale"
            count = lesson.get("occurrence_count")
            source_rows.append((identity, marked, count if type(count) is int else None,
                                None if marked else seen_offset(lesson, now)))
            records.append(lesson)
    eligible = _native_inbox_rows(source_rows)
    facts = native_recurrence_facts(records, source_rows, now) if eligible else None
    native = None
    if facts is not None:
        value, projected = _native_summary_parts(facts, record_request)
        native = _select_recent_inbox(source_rows, facts, value)
    if native is not None:
        candidate_count, top, ranked = native
        recurring = [recurrence_entry(records[index], count) for index, count in ranked]
    else:
        rows = [(row[0], _stale_row(row), row[2]) for row in source_rows]
        candidates = recurring_candidates([record for record, row in zip(records, rows) if not row[1]], now)
        if facts is not None:
            # Declined or older launcher: no second request or disk scan.
            candidate_count, top, ranked = _inbox_selection_python(rows, candidates)
        else:
            inbox = {"rows": rows, **_recurrence_payload(candidates)} if eligible else None
            value, projected = _native_summary_parts(inbox, record_request)
            candidate_count, top, ranked = _select_inbox_summary(rows, candidates, inbox, value)
        recurring = [candidates[index][2] for index in ranked]
    best = records[top] if top is not None else {}
    best_count = (source_rows[top][2] or 0) if top is not None else 0
    return {
        "candidate_count": candidate_count,
        "top_recurrence": _recurrence_notice(best, best_count),
        "recurring": recurring,
    }, projected


def _stale_row(row) -> bool:
    return row[1] or (row[3] is not None and row[3] < MIN_SEEN_OFFSET)


def _native_inbox_rows(rows: list[tuple[int | None, bool, int | None, int | None]]) -> bool:
    return bool(rows) and all(count is None or -(1 << 63) <= count < (1 << 63)
                              for _, _, count, _ in rows)


def _select_recent_inbox(rows, facts, value):
    if type(value) is not dict or value.keys() != {"candidate_count", "top", "recent_ranked"}:
        return None
    count, top, ranked = value["candidate_count"], value["top"], value["recent_ranked"]
    admitted = {index for index, _ in facts["recent_rows"]}
    if (type(count) is not int or not 0 <= count <= len(rows)
            or (top is not None and (type(top) is not int or not 0 <= top < len(rows)
                                     or _stale_row(rows[top]) or (rows[top][2] or 0) <= 0))
            or type(ranked) is not list or len(ranked) > SURFACE_LIMIT
            or any(type(pair) is not list or len(pair) != 2
                   or type(pair[0]) is not int or pair[0] not in admitted
                   or _stale_row(rows[pair[0]])
                   or type(pair[1]) is not int or pair[1] < SURFACE_THRESHOLD for pair in ranked)
            or len({index for index, _ in ranked}) != len(ranked)):
        return None
    return count, top, ranked


def _recurrence_payload(candidates) -> dict[str, Any]:
    if (0 < len(candidates) <= MAX_NATIVE_RECURRENCE_ROWS
            and all(0 <= count < (1 << 64) for count, _, _ in candidates)):
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        microsecond = timedelta(microseconds=1)
        return {
            "recurrence": [(count, (seen - epoch) // microsecond) for count, seen, _ in candidates],
            "recurrence_limit": SURFACE_LIMIT,
        }
    return {}


def _select_inbox_summary(
    rows: list[tuple[int | None, bool, int | None]],
    candidates: list[tuple[int, datetime, dict[str, Any]]],
    payload: dict | None,
    value: dict | None,
) -> tuple[int, int | None, list[int]]:
    if payload is not None:
        if type(value) is dict and value.keys() in (
            {"candidate_count", "top"}, {"candidate_count", "top", "ranked"},
        ):
            candidate_count, top = value["candidate_count"], value["top"]
            if (type(candidate_count) is int and 0 <= candidate_count <= len(rows)
                    and (top is None or (type(top) is int and 0 <= top < len(rows)
                          and not rows[top][1] and (rows[top][2] or 0) > 0))):
                ranked = value.get("ranked")
                if ("recurrence" in payload and type(ranked) is list
                        and len(ranked) == min(SURFACE_LIMIT, len(candidates))
                        and all(type(index) is int and 0 <= index < len(candidates)
                                for index in ranked)
                        and len(set(ranked)) == len(ranked)):
                    return candidate_count, top, ranked
                return candidate_count, top, _rank_recurring(candidates)

    return _inbox_selection_python(rows, candidates)


def _inbox_selection_python(rows, candidates):
    identities = set()
    top = None
    best_count = 0
    for ordinal, (identity, stale, count) in enumerate(rows):
        if identity is not None:
            identities.add(identity)
        if not stale and count is not None and count > best_count:
            top, best_count = ordinal, count
    return len(identities), top, _rank_recurring(candidates)


def _rank_recurring(candidates: list[tuple[int, datetime, dict[str, Any]]]) -> list[int]:
    ranked = sorted(range(len(candidates)), key=lambda index: candidates[index][:2], reverse=True)
    return ranked[:SURFACE_LIMIT]


def _recurrence_notice(best: dict[str, Any], best_count: int) -> dict[str, Any]:
    """Name the most-repeated candidate so a count cannot stand in for a repair.

    Only safe slugs, an opaque lesson id and a number are returned; the lesson
    records themselves hold no request content.
    """

    if best_count < RECURRENCE_NOTICE_THRESHOLD:
        return {}
    return {
        "lesson_id": str(best.get("lesson_id") or ""),
        "failure_type": str(best.get("failure_type") or ""),
        "occurrence_count": best_count,
        "promotion_status": str(best.get("promotion_status") or ""),
    }
