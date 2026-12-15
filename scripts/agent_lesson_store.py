"""Persistence and deduplication for content-free Moru Core lessons."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agent_continuation_outbound import assert_no_continuation_outbound
from agent_execution_capsule_state import atomic_write_json
from agent_lesson_files import (
    existing_candidates,
    native_candidate_snapshot,
    native_repair_matches,
    remove_duplicate_candidates,
    update_index as _update_index,
)
from agent_state_lock import state_lock
from support.path_inventory import ordered_paths


OCCURRENCE_KEY_HISTORY_LIMIT = 20
RECENT_OCCURRENCE_DAYS = 14


def promote_repaired_candidates(
    root: Path,
    *,
    occurrence_id: str,
    receipt_id: str,
) -> dict[str, Any]:
    """Move this run's lesson candidates to `promoted` after a verified repair.

    Only the inbox was ever written, so `accepted=0 promoted=0` was structural
    rather than neglect, and a signature could recur 89 times while the counter
    only grew. A candidate records the opaque occurrence key of every run that
    produced it, and a repair receipt is bound to one run's preflight, so the
    two join exactly: promote the candidates carrying this run's key and leave
    every unrelated historical candidate alone.

    `occurrence_keys` is preserved on the promoted record because
    `existing_candidates` reads promoted records for the occurrence baseline --
    a signature that returns after a repair must keep counting, not restart.
    """

    occurrence_key = _opaque_occurrence_key(occurrence_id)
    if not occurrence_key or not receipt_id.strip():
        return {"promoted": [], "reason": "missing_repair_binding"}
    inbox = root / "lessons" / "inbox"
    if not inbox.is_dir():
        return {"promoted": [], "reason": "no_candidates"}

    promoted: list[str] = []
    paths = ordered_paths(inbox, "*.json")
    selected = native_repair_matches(root, paths, occurrence_key)
    for index, path in enumerate(paths):
        if selected is not None and index not in selected:
            continue
        lesson = _read_lesson(path, expected=selected[index] if selected is not None else None)
        lesson_id = str(lesson.get("lesson_id") or "")
        if not lesson_id:
            continue
        keys = lesson.get("occurrence_keys")
        if not isinstance(keys, list) or occurrence_key not in keys:
            continue
        if _promote_one(root, path, lesson, receipt_id=receipt_id.strip()):
            promoted.append(lesson_id)
    return {"promoted": promoted}


def promote_fixed_candidate(
    root: Path,
    lesson_id: str,
    *,
    receipt_id: str,
    promotion_status: str,
) -> bool:
    """Promote one named inbox candidate, e.g. one a clean finish says it fixed."""

    path = root / "lessons" / "inbox" / f"{lesson_id}.json"
    lesson = _read_lesson(path)
    if lesson.get("lesson_id") != lesson_id or not receipt_id.strip():
        return False
    return _promote_one(
        root, path, lesson, receipt_id=receipt_id.strip(), promotion_status=promotion_status
    )


def _promote_one(
    root: Path,
    inbox_path: Path,
    lesson: dict[str, Any],
    *,
    receipt_id: str,
    promotion_status: str = "repair_verified",
) -> bool:
    relative_path = Path("lessons") / "promoted" / f"{lesson['lesson_id']}.json"
    destination = root / relative_path
    payload = {
        **lesson,
        "status": "promoted",
        "promotion_status": promotion_status,
        "repair_receipt_id": receipt_id,
    }
    try:
        assert_no_continuation_outbound(payload, boundary="global_lesson")
        # Upserts serialize on the canonical inbox path, including when a
        # candidate was discovered under a legacy timestamp-prefixed name.
        inbox_lock = root / "lessons" / "inbox" / f"{lesson['lesson_id']}.json"
        with state_lock(inbox_lock):
            # The repair observed this snapshot, not a recurrence arriving
            # since. Leave a changed candidate open rather than losing it or
            # claiming that the older repair also resolved the new failure.
            if _read_lesson(inbox_path) != lesson:
                return False
            with state_lock(destination):
                atomic_write_json(destination, payload)
                _update_index(root, relative_path, payload)
            inbox_path.unlink(missing_ok=True)
    except (OSError, ValueError):
        return False
    return True


def _read_lesson(path: Path, *, expected: str | None = None) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
            return {}
        lesson = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return lesson if isinstance(lesson, dict) else {}


def upsert_retrospective_candidate(
    root: Path,
    lesson: dict[str, Any],
    *,
    occurrence_id: str = "",
) -> dict[str, Any]:
    relative_path = Path("lessons") / "inbox" / f"{lesson['lesson_id']}.json"
    path = root / relative_path
    try:
        assert_no_continuation_outbound(lesson, boundary="global_lesson")
        with state_lock(path):
            occurrence_key = _opaque_occurrence_key(occurrence_id)
            native = native_candidate_snapshot(
                root, lesson["lesson_id"], occurrence_key, OCCURRENCE_KEY_HISTORY_LIMIT,
            )
            if native is not None:
                inbox_prior, promoted_prior, duplicate_paths, keys, repeated_occurrence = native
                prior = _occurrence_baseline(inbox_prior, promoted_prior)
            else:
                inbox_prior, promoted_prior, duplicate_paths = existing_candidates(root, lesson["lesson_id"])
                prior = _occurrence_baseline(inbox_prior, promoted_prior)
                # With no verifiable occurrence id, never count a prior record again.
                repeated_occurrence = occurrence_key in _merged_occurrence_keys(prior) if occurrence_key else bool(prior)
                keys = _merged_occurrence_keys(prior, occurrence_key)
            occurrence_count = sum(
                max(1, int(item.get("occurrence_count", 1))) for item in prior
            )
            if not repeated_occurrence:
                occurrence_count += 1
            first_seen_at = min(
                [
                    str(
                        item.get("first_seen_at")
                        or item.get("created_at")
                        or lesson["created_at"]
                    )
                    for item in prior
                ]
                or [lesson["created_at"]]
            )
            lesson.update(
                {
                    "first_seen_at": first_seen_at,
                    "last_seen_at": lesson["created_at"],
                    "occurrence_count": occurrence_count,
                    "occurrence_keys": keys,
                    # Only open inbox records carry recency: a verified repair
                    # (promotion) restarts the recurring window, not the count.
                    "recent_occurrences": merged_recent_occurrences(
                        inbox_prior,
                        today=_occurrence_day(lesson["created_at"]),
                        increment=not repeated_occurrence,
                    ),
                    "promotion_status": lesson["promotion_status"],
                }
            )
            atomic_write_json(path, lesson)
            remove_duplicate_candidates(path, duplicate_paths)
            _update_index(root, relative_path, lesson)
    except (OSError, ValueError) as error:
        return {
            "created": False,
            "reason": "write_failed",
            "error": error.__class__.__name__,
        }
    return {
        "created": True,
        "status": lesson["promotion_status"],
        "lesson_id": lesson["lesson_id"],
        "relative_path": str(relative_path),
        "occurrence_count": lesson["occurrence_count"],
        "idempotent": repeated_occurrence,
    }


def _occurrence_baseline(
    inbox_records: list[dict[str, Any]], promoted_records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Pick the occurrence-count source for this write.

    Inbox records already carry forward any promoted baseline, so prefer them.
    Read the promoted record when no inbox record exists: that is both legacy
    history and the state left by `promote_repaired_candidates`, which removes
    the inbox record. A signature that returns after a verified repair therefore
    resumes counting from the promoted baseline instead of restarting at one.
    """
    return inbox_records if inbox_records else promoted_records


def _merged_occurrence_keys(prior: list[dict[str, Any]], new_key: str = "") -> list[str]:
    """Carry forward occurrence keys in append order, capped by recency.

    The previous version stored these in a ``set`` and capped with
    ``sorted(...)[-20:]``, which evicts by hash value rather than recency:
    once more than 20 distinct occurrences existed, an arbitrary (not
    necessarily the oldest) key could be evicted, and a legitimately
    repeated occurrence_id could then be miscounted as new. Deduping via
    dict.fromkeys preserves each key's first-seen position instead.
    """

    keys = list(
        dict.fromkeys(
            str(key)
            for item in prior
            for key in item.get("occurrence_keys", [])
            if isinstance(key, str) and key
        )
    )
    if new_key and new_key not in keys:
        keys.append(new_key)
    return keys[-OCCURRENCE_KEY_HISTORY_LIMIT:]


def merged_recent_occurrences(
    records: list[dict[str, Any]], *, today: str = "", increment: bool = False
) -> dict[str, int]:
    """Sum per-day occurrence buckets, optionally add one for `today`, keep 14 days.

    `occurrence_count` is lifetime, so a "recurring in 7 days" notice needs its
    own recency: `{YYYY-MM-DD: n}`, bounded to the newest days.
    """

    buckets: dict[str, int] = {}
    for item in records:
        raw = item.get("recent_occurrences")
        if not isinstance(raw, dict):
            continue
        for day, count in raw.items():
            if _is_day(day) and isinstance(count, int) and not isinstance(count, bool) and count > 0:
                buckets[day] = buckets.get(day, 0) + count
    if increment and _is_day(today):
        buckets[today] = buckets.get(today, 0) + 1
    anchor = today if _is_day(today) else max(buckets, default="")
    if not anchor:
        return {}
    cutoff = (date.fromisoformat(anchor) - timedelta(days=RECENT_OCCURRENCE_DAYS - 1)).isoformat()
    return {day: buckets[day] for day in sorted(buckets) if day >= cutoff}


def _is_day(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _occurrence_day(created_at: object) -> str:
    try:
        moment = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).date().isoformat()


def _opaque_occurrence_key(occurrence_id: str) -> str:
    value = occurrence_id.strip()
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] if value else ""
