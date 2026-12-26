"""Bounded retention and summaries for passive skill-learning state."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_skill_history import SkillHistory
from agent_skill_state import CANDIDATE_ID_RE, observation_candidate_ids
from agent_state_lock import state_lock
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


DEFAULT_REVIEW_THRESHOLD = 2
MAX_OBSERVATIONS = 500
MAX_COMPLETED = 200
SUMMARY_FOLDERS = {
    "observations": "observations",
    "review_ready": "review-queue",
    "staged": "staged",
    "completed": "completed",
    "drafts": "drafts",
}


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


def _exact_skill_retention_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "maintenance-skill-retention-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def skill_learning_summary(root: Path) -> dict[str, int]:
    directory = root / "skill-learning"
    counts = None
    if directory.is_absolute():
        result = NativeProbe.request("--registry-read-probe", "skill-retention-summary", {
            "directory": str(directory),
        })
        counts = result.get("value") if type(result) is dict else None
    return checked_skill_summary(root, counts)


def checked_skill_summary(root: Path, counts: object) -> dict[str, int]:
    """Validate either native projection and never retry a declined folder scan."""
    if (type(counts) is dict and counts.keys() == SUMMARY_FOLDERS.keys()
            and all(type(count) is int and count >= 0 for count in counts.values())):
        return {key: counts[key] for key in SUMMARY_FOLDERS}
    directory = root / "skill-learning"
    return {
        key: _json_count(directory / folder) for key, folder in SUMMARY_FOLDERS.items()
    }


def prune_skill_learning_state(
    root: Path,
    *,
    max_observations: int = MAX_OBSERVATIONS,
    max_completed: int = MAX_COMPLETED,
) -> dict[str, int]:
    """Strictly bound passive history and prevent terminal resurrection."""

    with state_lock(root / "skill-learning" / "locks" / "curator.json"):
        return _prune_skill_learning_state_locked(
            root,
            max_observations=max_observations,
            max_completed=max_completed,
        )


def _prune_skill_learning_state_locked(
    root: Path,
    *,
    max_observations: int,
    max_completed: int,
) -> dict[str, int]:

    observation_limit = max(DEFAULT_REVIEW_THRESHOLD, int(max_observations))
    completed_limit = max(1, int(max_completed))
    completed_paths = _records_newest_first(root / "skill-learning" / "completed")
    expired_completed = completed_paths[completed_limit:]
    expired_candidate_ids = {path.stem for path in expired_completed}

    observation_paths = _records_newest_first(root / "skill-learning" / "observations")
    expired = SkillHistory.selected(
        "skill-history-expired", observation_paths, sorted(expired_candidate_ids)
    ) if all(CANDIDATE_ID_RE.fullmatch(item) for item in expired_candidate_ids) else None
    if expired and not expired_candidate_ids:
        expired = None
    expired_observations = set(expired) if expired is not None else {
        path
        for path in observation_paths
        if observation_candidate_ids(_read_json(path)) & expired_candidate_ids
    }
    available = [path for path in observation_paths if path not in expired_observations]
    keep_list = available[:observation_limit]
    keep_set = set(keep_list)
    remove_obs_list = [path for path in observation_paths if path not in keep_set]
    plan = _exact_skill_retention_policy(
        {
            "kind": "prune_plan",
            "max_observations": int(max_observations),
            "max_completed": int(max_completed),
            "default_review_threshold": DEFAULT_REVIEW_THRESHOLD,
            "completed_ids": [path.stem for path in completed_paths],
            "observation_ids": [path.stem for path in observation_paths],
            "expired_observation_ids": [
                path.stem for path in observation_paths if path in expired_observations
            ],
        },
        {
            "observation_limit": observation_limit,
            "completed_limit": completed_limit,
            "expired_completed_ids": [path.stem for path in expired_completed],
            "keep_observation_ids": [path.stem for path in keep_list],
            "remove_observation_ids": [path.stem for path in remove_obs_list],
            "kept_completed_count": min(len(completed_paths), completed_limit),
        },
    )
    completed_by_id = {path.stem: path for path in completed_paths}
    obs_by_id = {path.stem: path for path in observation_paths}
    removed_completed = _remove_paths([completed_by_id[i] for i in plan["expired_completed_ids"]])
    keep = {obs_by_id[i] for i in plan["keep_observation_ids"]}
    removed_observations = _remove_paths([obs_by_id[i] for i in plan["remove_observation_ids"]])
    # The retained paths are fixed for this curator pass. A single admitted
    # count map covers review thresholds and live draft identities.
    counts = SkillHistory.retained(keep)
    _drop_unreviewable_queue_records(root, keep, counts)
    removed_drafts = _drop_spent_drafts(root, keep, counts)
    return {
        "removed_observations": removed_observations,
        "removed_completed": removed_completed,
        "kept_observations": len(keep),
        "kept_completed": plan["kept_completed_count"],
        "removed_drafts": removed_drafts,
    }


def _drop_spent_drafts(
    root: Path, kept_observations: set[Path], counts: dict[str, int] | None,
) -> int:
    """Remove drafts whose proposal can no longer reach a canonical write.

    A draft outlives its purpose once the candidate reached a terminal record,
    and it becomes unreviewable once its observations are gone. Keeping either
    would let a stale proposal be re-bound to a candidate that reappears later.
    A staged candidate is deliberately excluded: its maintenance step still has
    to read the proposal it was reviewed against.
    """

    draft_paths = ordered_paths(root / "skill-learning" / "drafts", "*.json")
    if not draft_paths:
        return 0
    live_candidates = set(counts) if counts is not None else {
        candidate for path in kept_observations
        for candidate in observation_candidate_ids(_read_json(path))
    }
    completed_names = [
        path.name for path in draft_paths
        if (root / "skill-learning" / "completed" / path.name).exists()
    ]
    staged_names = [
        path.name for path in draft_paths
        if (root / "skill-learning" / "staged" / path.name).exists()
    ]
    completed_set, staged_set = set(completed_names), set(staged_names)
    spent_names = [
        path.name for path in draft_paths
        if path.name in completed_set or (path.stem not in live_candidates and path.name not in staged_set)
    ]
    spent_set = set(spent_names)
    kept_names = [path.name for path in draft_paths if path.name not in spent_set]
    plan = _exact_skill_retention_policy(
        {
            "kind": "spent_drafts",
            "draft_names": [path.name for path in draft_paths],
            "completed_names": completed_names,
            "staged_names": staged_names,
            "live_candidates": sorted(live_candidates),
        },
        {"spent_names": spent_names, "kept_names": kept_names},
    )
    by_name = {path.name: path for path in draft_paths}
    return _remove_paths([by_name[name] for name in plan["spent_names"]])


def _drop_unreviewable_queue_records(
    root: Path, kept_observations: set[Path], counts: dict[str, int] | None,
) -> None:
    if counts is None:
        counts = {}
        for path in kept_observations:
            for candidate_id in observation_candidate_ids(_read_json(path)):
                counts[candidate_id] = counts.get(candidate_id, 0) + 1
    queue_paths = list((root / "skill-learning" / "review-queue").glob("*.json"))
    if not queue_paths:
        return
    entries: list[dict[str, Any]] = []
    drop_stems: list[str] = []
    keep_stems: list[str] = []
    for queue_path in queue_paths:
        queue = _read_json(queue_path)
        raw_threshold = queue.get("threshold", DEFAULT_REVIEW_THRESHOLD)
        threshold = (
            raw_threshold if isinstance(raw_threshold, int) and raw_threshold >= 1
            else DEFAULT_REVIEW_THRESHOLD
        )
        entries.append({
            "stem": queue_path.stem,
            "threshold": int(raw_threshold) if isinstance(raw_threshold, int) else None,
        })
        if counts.get(queue_path.stem, 0) < threshold:
            drop_stems.append(queue_path.stem)
        else:
            keep_stems.append(queue_path.stem)
    plan = _exact_skill_retention_policy(
        {
            "kind": "unreviewable_queue",
            "default_threshold": DEFAULT_REVIEW_THRESHOLD,
            "counts": {str(k): int(v) for k, v in counts.items()},
            "entries": entries,
        },
        {"drop_stems": drop_stems, "keep_stems": keep_stems},
    )
    by_stem = {path.stem: path for path in queue_paths}
    for stem in plan["drop_stems"]:
        try:
            by_stem[stem].unlink()
        except FileNotFoundError:
            pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _json_count(path: Path) -> int:
    return sum(1 for item in path.glob("*.json") if item.is_file()) if path.exists() else 0


def _records_newest_first(path: Path) -> list[Path]:
    records: list[tuple[int, str, Path]] = []
    if not path.exists():
        return []
    paths = list(path.glob("*.json"))
    ranked = SkillHistory.selected("skill-history-newest", paths)
    if ranked is not None:
        return ranked
    for item in paths:
        try:
            stat = item.stat()
        except OSError:
            continue
        if item.is_file():
            records.append((stat.st_mtime_ns, item.name, item))
    return [item for _mtime, _name, item in sorted(records, reverse=True)]


def _remove_paths(paths: list[Path]) -> int:
    removed = 0
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        else:
            removed += 1
    return removed
