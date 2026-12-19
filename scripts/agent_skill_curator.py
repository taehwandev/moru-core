"""Deterministic, token-free curation of structured skill observations."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json
from agent_skill_history import SkillHistory
from agent_skill_catalog import (
    LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION,
    normalize_feedback_signal,
)
from agent_skill_state import (
    DEFAULT_REVIEW_THRESHOLD,
    SCHEMA_VERSION,
    candidate_gap_types,
    candidate_id,
    candidate_lock_path,
    completed_path,
    json_count,
    now,
    observation_candidate_ids,
    observation_dir,
    read_json,
    review_queue_path,
    safe_slug,
    staged_path,
    terminal_candidate_exists,
    transition_record,
    valid_candidate_record,
)
from agent_state_lock import state_lock
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


MAX_CURATED_GROUPS = 100
MAX_REVIEW_QUEUE = 100
# A candidate groups occurrences that share skill_id + signal, so its members can
# name different gaps. Carrying all of them keeps a later reviewer from guessing
# which one the representative observation happened to be; the cap keeps the
# record bounded.
MAX_QUEUED_GAP_TYPES = 4


def _observed_gap_type_set(observations: list[dict[str, Any]]) -> set[str]:
    """Return every distinct safe gap named across the candidate observations."""

    return {
        value
        for value in (str(item.get("gap_type") or "").strip() for item in observations)
        if value and safe_slug(value)
    }


def _bounded_gap_types(
    gap_types: set[str], *, priority: list[str] | None = None
) -> list[str]:
    """Bound a queue payload while retaining uncovered gaps before covered ones."""

    prioritized = list(
        dict.fromkeys(value for value in (priority or []) if value in gap_types)
    )
    ordered = prioritized + sorted(gap_types - set(prioritized))
    return ordered[:MAX_QUEUED_GAP_TYPES]


def _observed_gap_types(observations: list[dict[str, Any]]) -> list[str]:
    """Return the bounded safe gap slugs carried by a new review item."""

    return _bounded_gap_types(_observed_gap_type_set(observations))


def _latest_gap_metadata(
    observations: list[dict[str, Any]],
) -> list[tuple[int | None, str, str]] | None:
    """Prepare metadata only. Unsupported history stays on the Python path."""
    rows = []
    ordered = False
    for item in observations:
        order = item.get("candidate_order")
        if order is not None and (type(order) is not int or not 1 <= order < 2**64):
            return None
        ordered = ordered or order is not None
        rows.append((order, item))
    metadata = []
    for order, item in rows:
        timestamp = ""
        if not ordered:
            timestamp = item.get("created_at") or ""
            if timestamp and not _canonical_gap_timestamp(timestamp):
                return None
        gap = str(item.get("gap_type") or "").strip()
        metadata.append((order, timestamp, gap if safe_slug(gap) else ""))
    return metadata


def _canonical_gap_timestamp(value: object) -> bool:
    if not isinstance(value, str) or len(value) not in {25, 32} or not value.endswith("+00:00"):
        return False
    try:
        return datetime.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _latest_gap_types(observations: list[dict[str, Any]]) -> list[str]:
    """Return safe gaps from the newest occurrence so active follow-up can advance.

    New observations carry a candidate-local order because wall-clock timestamps
    may tie. Historical observations fall back to their existing timestamps.
    """

    if NativeProbe.available():
        metadata = _latest_gap_metadata(observations)
        if metadata is not None:
            reply = NativeProbe.request(
                "--completion-probe", "skill-curator-latest-gaps", {"rows": metadata}
            )
            gaps = reply.get("gaps") if reply and set(reply) == {"gaps"} else None
            if isinstance(gaps, list):
                admitted = {gap for _, _, gap in metadata if gap}
                if all(isinstance(gap, str) and gap in admitted for gap in gaps):
                    if gaps == sorted(set(gaps)):
                        return gaps

    orders = [
        value
        for item in observations
        for value in [item.get("candidate_order")]
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1
    ]
    if orders:
        latest_order = max(orders)
        latest = [
            item for item in observations if item.get("candidate_order") == latest_order
        ]
    else:
        latest_at = max(
            (str(item.get("created_at") or "") for item in observations), default=""
        )
        latest = [
            item
            for item in observations
            if str(item.get("created_at") or "") == latest_at
        ]
    return sorted(
        {
            value
            for item in latest
            for value in [str(item.get("gap_type") or "").strip()]
            if value and safe_slug(value)
        }
    )


def _valid_completed_candidate(payload: dict[str, Any], candidate: str) -> bool:
    status = str(payload.get("status") or "")
    return (
        status in {"no_change", "applied", "rejected"}
        and valid_candidate_record(payload, candidate, expected_status=status)
        and payload.get("next_action") == "none"
    )



def _covers_gaps(payload: dict[str, Any], gap_types: set[str]) -> bool:
    """Whether a completed record settles the gaps an observation names.

    Two terminal statuses settle them. `no_change` is a reviewer deciding the
    gap needs nothing; `applied` is the fix landing. `rejected` is neither: the
    review said `stage_patch` -- the gap should be fixed -- and maintenance did
    not apply it. Treating that as settled left an accepted gap unreachable
    forever and told the next closeout a review had already closed it.
    """

    if str(payload.get("status") or "") == "rejected":
        return False
    return gap_types.issubset(candidate_gap_types(payload))


def _terminal_recurrence_metadata(
    admitted: list[dict[str, Any]], gap_types: set[str]
) -> tuple[list[tuple[str, list[str]]], list[str]] | None:
    """Project records only after Python admission. Paths stay with the caller."""
    if any(not safe_slug(gap) or gap != gap.strip() for gap in gap_types):
        return None
    records = []
    for payload in admitted:
        status = payload.get("status")
        if status not in ("no_change", "applied", "rejected"):
            return None
        records.append((status, sorted(candidate_gap_types(payload))))
    return records, sorted(gap_types)


def _terminal_reopen_path(
    root: Path,
    compatible_candidates: set[str],
    gap_types: set[str],
    latest: list[str],
) -> tuple[Path | None, str, list[str] | None]:
    """Return one safe completed record to reopen, or why state blocks queueing.

    The block is named rather than reported as a bare boolean. Curation reports
    only how many items it queued, so a declined group looked exactly like no
    observation at all -- and the way forward, naming the gap, appeared nowhere.
    """

    if any(
        (root / review_queue_path(candidate)).exists()
        or (root / staged_path(candidate)).exists()
        for candidate in compatible_candidates
    ):
        return None, "already_awaiting_review", None
    completed = [
        (candidate, root / completed_path(candidate), read_json(root / completed_path(candidate)))
        for candidate in compatible_candidates
        if (root / completed_path(candidate)).exists()
    ]
    if not completed:
        return None, "", None
    if any(
        not _valid_completed_candidate(payload, candidate)
        for candidate, _path, payload in completed
    ):
        return None, "unreadable_completed_record", None
    if NativeProbe.available():
        metadata = _terminal_recurrence_metadata(
            [payload for _id, _path, payload in completed], gap_types
        )
        if metadata is not None:
            records, gaps = metadata
            reply = NativeProbe.request(
                "--completion-probe", "skill-curator-recurrence",
                {"records": records, "gaps": gaps, "latest": latest, "limit": MAX_QUEUED_GAP_TYPES},
            )
            if (isinstance(reply, dict) and reply.get("verdict") == "reopen_single"
                    and len(completed) == 1 and not _covers_gaps(completed[0][2], gap_types)
                    and isinstance(reply.get("selected"), list)):
                return completed[0][1], "", reply["selected"]
    if any(
        _covers_gaps(payload, gap_types) for _id, _path, payload in completed
    ):
        # An empty gap set is a subset of everything, so a recurrence that names
        # no gap lands here too. Declining is right -- it carries nothing the
        # closed review did not decide -- but the caller has to be told.
        return None, "closed_review_no_new_gap", None
    # Multiple legacy aliases are ambiguous; one state may be reopened safely.
    if len(completed) == 1:
        return completed[0][1], "", None
    return None, "ambiguous_completed_aliases", None


def _valid_gap_selection(selected, observed, uncovered, priority):
    if (not selected or len(selected) != min(len(observed), MAX_QUEUED_GAP_TYPES)
            or any(not isinstance(gap, str) or gap not in observed for gap in selected)
            or len(set(selected)) != len(selected)):
        return False
    ranks = {gap: index for index, gap in enumerate(priority)}

    def rank(gap):
        return gap not in uncovered, ranks.get(gap, len(priority)), gap

    # Only sort the bounded prefix and check its boundary against the tail.
    return (selected == sorted(selected, key=rank)
            and all(rank(gap) > rank(selected[-1]) for gap in observed.difference(selected)))


def _queue_candidate(
    root: Path,
    candidate: str,
    payload: dict[str, Any],
    observed_gap_types: set[str],
    latest_gap_types: list[str],
    reopen_path: Path | None,
    selected: list[str] | None,
) -> bool:
    """Write a new queue state or atomically reopen one completed state."""

    queue_path = root / review_queue_path(candidate)
    try:
        with state_lock(root / candidate_lock_path(candidate)):
            if queue_path.exists() or (root / staged_path(candidate)).exists():
                return False
            if reopen_path is not None:
                if not reopen_path.exists():
                    return False
                current = read_json(reopen_path)
                if not _valid_completed_candidate(current, reopen_path.stem):
                    return False
                # The same question _terminal_reopen_path already answered, and
                # it is asked again here because this is where the write
                # happens. One definition answers both, or the two drift.
                if _covers_gaps(current, observed_gap_types):
                    return False
                covered_gap_types = candidate_gap_types(current)
                uncovered_gap_types = observed_gap_types - covered_gap_types
                if not uncovered_gap_types:
                    # A rejected record settles nothing, so every observed gap
                    # is still open even when the record already lists it.
                    uncovered_gap_types = set(observed_gap_types)
                # Revalidate against the locked record. A stale projection cannot
                # replace a newly uncovered gap or override rejected status.
                priority = [gap for gap in latest_gap_types if gap in uncovered_gap_types]
                if not _valid_gap_selection(selected, observed_gap_types, uncovered_gap_types, priority):
                    selected = _bounded_gap_types(
                        observed_gap_types,
                        priority=priority + sorted(uncovered_gap_types - set(priority)),
                    )
                payload = {**payload, "gap_types": selected}
                transition_record(reopen_path, queue_path, payload)
            elif terminal_candidate_exists(root, candidate):
                return False
            else:
                atomic_write_json(queue_path, payload)
    except (OSError, ValueError):
        return False
    return True


def curate_observations(
    root: Path,
    *,
    min_occurrences: int = DEFAULT_REVIEW_THRESHOLD,
) -> dict[str, Any]:
    with state_lock(root / "skill-learning" / "locks" / "curator.json"):
        return _curate_observations_locked(root, min_occurrences=min_occurrences)


def _native_groups(paths: list[Path], threshold: int):
    if threshold > 1024:
        return None
    batch = SkillHistory.read("skill-history-curate", paths, threshold)
    if type(batch) is not dict or set(batch) not in ({"groups", "queued"}, {"eligible", "below", "queued"}):
        return None
    ranked = "eligible" in batch
    groups, queued = batch["eligible" if ranked else "groups"], batch["queued"]
    below = batch.get("below", [])
    if type(below) is not list or not all(type(n) is int and 0 < n < threshold for n in below):
        return None
    if type(groups) is not list or type(queued) is not int or not 0 <= queued <= 1024:
        return None
    prepared = {}
    previous = ""
    total = sum(below)
    for row in groups:
        if type(row) is not list or len(row) != 8:
            return None
        candidate, skill, signal, count, first, last, gaps, latest = row
        if not (
            type(skill) is str and safe_slug(skill) and skill.strip() == skill
            and type(signal) is str and signal and normalize_feedback_signal(signal) == signal
            and candidate == candidate_id(skill, signal) and candidate not in prepared
            and type(count) is int and count >= (threshold if ranked else 1)
            and _canonical_gap_timestamp(first) and _canonical_gap_timestamp(last)
            and first <= last and (not previous or last <= previous)
            and type(gaps) is list and len(gaps) <= count
        ):
            return None
        if ranked:
            # Keep the tail after the newest gaps for checking completed reviews.
            if (type(latest) is not int or not 0 <= latest <= len(gaps)
                    or (not latest and len(gaps) == count)
                    or not _valid_gap_list(gaps[:latest]) or not _valid_gap_list(gaps[latest:])):
                return None
            latest, bounded = gaps[:latest], gaps[:MAX_QUEUED_GAP_TYPES]
        elif not _valid_gap_list(gaps) or not _valid_gap_list(latest):
            return None
        gap_set = set(gaps)
        if len(gap_set) != len(gaps) or (not ranked and not gap_set.issuperset(latest)):
            return None
        if not ranked:
            bounded = _bounded_gap_types(gap_set, priority=latest)
        total += count
        previous = last
        prepared[candidate] = (skill, signal, count, first, last, gap_set, (latest, bounded), {candidate})
    return (prepared, queued) if total == len(paths) else None


def _valid_gap_list(values: object) -> bool:
    return (type(values) is list
            and all(type(gap) is str and safe_slug(gap) and gap.strip() == gap for gap in values)
            and all(a < b for a, b in zip(values, values[1:])))


def _python_groups(paths: list[Path]):
    groups: dict[str, list[dict[str, Any]]] = {}
    legacy_mapped_count = 0
    legacy_unmapped_count = 0
    for path in paths:
        payload = read_json(path)
        skill_id = str(payload.get("skill_id") or "")
        raw_signal = str(payload.get("signal") or "")
        compatible_candidates = observation_candidate_ids(payload)
        if not compatible_candidates:
            continue
        signal = normalize_feedback_signal(
            raw_signal,
            legacy_mapping_version=LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION,
        )
        if not signal:
            legacy_unmapped_count += 1
            continue
        canonical_candidate = candidate_id(skill_id, signal)
        if signal != raw_signal:
            legacy_mapped_count += 1
        normalized_payload = {
            **payload,
            "candidate_id": canonical_candidate,
            "signal": signal,
            "_compatible_candidate_ids": compatible_candidates,
        }
        groups.setdefault(canonical_candidate, []).append(normalized_payload)

    return groups, legacy_mapped_count, legacy_unmapped_count


def _python_candidates(groups, threshold):
    ordered = sorted(
        groups,
        key=lambda candidate: max(str(item.get("created_at") or "") for item in groups[candidate]),
        reverse=True,
    )
    for candidate in ordered:
        observations = groups[candidate]
        occurrence_keys = sorted({str(item["occurrence_key"]) for item in observations})
        if len(occurrence_keys) < threshold:
            continue
        timestamps = [str(item.get("created_at") or "") for item in observations]
        yield candidate, (
            observations[0]["skill_id"], observations[0]["signal"], len(occurrence_keys),
            min(timestamps), max(timestamps), _observed_gap_type_set(observations),
            observations, set().union(*(item["_compatible_candidate_ids"] for item in observations)),
        )


def _curate_observations_locked(root: Path, *, min_occurrences: int) -> dict[str, Any]:
    threshold = max(1, int(min_occurrences))
    paths = ordered_paths(root / observation_dir(), "*.json")
    batch = _native_groups(paths, threshold)
    if batch is not None:
        prepared, queue_count = batch
        candidates = prepared.items()
        scanned = len(paths)
        legacy_mapped_count = legacy_unmapped_count = 0
    else:
        groups, legacy_mapped_count, legacy_unmapped_count = _python_groups(paths)
        queue_count = json_count(root / "skill-learning" / "review-queue")
        candidates = _python_candidates(groups, threshold)
        scanned = sum(len(items) for items in groups.values())
    queued: list[str] = []
    not_queued: list[dict[str, str]] = []
    eligible_count = 0
    for candidate, row in candidates:
        skill, signal, count, first, last, gap_type_set, evidence, compatible_candidates = row
        if count < threshold:
            continue
        eligible_count += 1
        if eligible_count > MAX_CURATED_GROUPS:
            break
        if batch is not None:
            latest_gap_types, gap_types = evidence
        else:
            latest_gap_types = _latest_gap_types(evidence)
            gap_types = _bounded_gap_types(gap_type_set, priority=latest_gap_types)
        reopen_path, blocked, selected = _terminal_reopen_path(
            root, compatible_candidates, gap_type_set, latest_gap_types
        )
        if blocked:
            if blocked == "already_awaiting_review":
                _refresh_queued_gap_types(root, candidate, gap_types, count, last)
            not_queued.append({"candidate_id": candidate, "reason": blocked})
            continue
        if queue_count >= MAX_REVIEW_QUEUE:
            break
        payload = {
            "schema_version": SCHEMA_VERSION,
            "candidate_id": candidate,
            "skill_id": skill,
            "signal": signal,
            "gap_types": gap_types,
            "distinct_occurrences": count,
            "threshold": threshold,
            "first_observed_at": first,
            "last_observed_at": last,
            "queued_at": now(),
            "status": "review_ready",
            "next_action": "bounded_skill_review",
            "privacy": "safe_slugs_and_opaque_ids_only",
        }
        if not _queue_candidate(
            root,
            candidate,
            payload,
            gap_type_set,
            latest_gap_types,
            reopen_path,
            selected,
        ):
            continue
        queued.append(candidate)
        queue_count += 1
    return {
        "scanned": scanned,
        "queued": queued,
        "not_queued": not_queued,
        "ready_count": len(queued),
        "eligible_count": eligible_count,
        "threshold": threshold,
        "legacy_mapping_version": LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION,
        "legacy_mapped_count": legacy_mapped_count,
        "legacy_unmapped_count": legacy_unmapped_count,
    }


def _refresh_queued_gap_types(
    root: Path,
    candidate: str,
    gap_types: list[str],
    distinct_occurrences: int,
    last_observed_at: str,
) -> None:
    queue_path = root / review_queue_path(candidate)
    try:
        with state_lock(root / candidate_lock_path(candidate)):
            if not queue_path.exists():
                return
            current = read_json(queue_path)
            if not valid_candidate_record(current, candidate, expected_status="review_ready"):
                return
            merged = _bounded_gap_types(
                candidate_gap_types(current) | set(gap_types),
                priority=gap_types,
            )
            updated = {
                **current,
                "gap_types": merged,
                "distinct_occurrences": max(int(current.get("distinct_occurrences") or 1), distinct_occurrences),
                "last_observed_at": last_observed_at,
            }
            if updated != current:
                atomic_write_json(queue_path, updated)
    except (OSError, ValueError):
        return
