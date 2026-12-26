"""Validated persistence primitives for content-free skill-learning state."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json, is_sha256
from agent_skill_history import SkillHistory
from support.native_probe_transport import NativeProbe
from support.path_inventory import json_file_count
from agent_skill_catalog import (
    LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION,
    normalize_feedback_signal,
)


SCHEMA_VERSION = 1
SAFE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
CANDIDATE_ID_RE = re.compile(r"^[a-f0-9]{16}$")
DEFAULT_REVIEW_THRESHOLD = 2
# A reusable gap found during the current task must be resolved in that same
# closeout. Periodic and historical curation keeps the two-occurrence threshold.
CURRENT_TASK_REVIEW_THRESHOLD = 1


def _native_skill_state(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "hook-skill-state-policy", payload)
    return reply if type(reply) is dict else None


def _native_candidate_identities(skill_id: str, signal: str, occurrence_id: str = "") -> dict[str, Any]:
    cand = candidate_id(skill_id, signal)
    occ_key = opaque_key(occurrence_id)
    obs_id = opaque_key(f"{cand}:{occ_key}") if occ_key else ""
    expected = {
        "safe_skill_id": safe_slug(skill_id),
        "safe_signal": safe_slug(signal),
        "canonical_signal": normalize_feedback_signal(signal) == signal,
        "candidate_id": cand,
        "occurrence_key": occ_key,
        "observation_id": obs_id,
    }
    reply = _native_skill_state({
        "kind": "identities", "skill_id": skill_id, "signal": signal, "occurrence_id": occurrence_id,
    })
    return reply if reply is not None and reply == expected else expected


def candidate_id(skill_id: str, signal: str) -> str:
    return opaque_key(json.dumps({"skill_id": skill_id, "signal": signal}, sort_keys=True))


def opaque_key(value: str) -> str:
    normalized = value.strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16] if normalized else ""


def safe_slug(value: str) -> bool:
    return bool(SAFE_SLUG_RE.fullmatch(value.strip()))


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def observation_dir() -> Path:
    return Path("skill-learning") / "observations"


def review_queue_path(candidate: str) -> Path:
    return Path("skill-learning") / "review-queue" / f"{candidate}.json"


def staged_path(candidate: str) -> Path:
    return Path("skill-learning") / "staged" / f"{candidate}.json"


def completed_path(candidate: str) -> Path:
    return Path("skill-learning") / "completed" / f"{candidate}.json"


def candidate_lock_path(candidate: str) -> Path:
    return Path("skill-learning") / "locks" / f"{candidate}.json"


def occurrence_lock_path(occurrence_key: str) -> Path:
    """Lock scope for the one-observation-per-occurrence invariant.

    The candidate lock cannot hold it: two different candidates take two
    different locks, so both would pass a per-candidate existence check and
    store an observation for the same run.
    """

    return Path("skill-learning") / "locks" / f"occurrence-{occurrence_key}.json"


def observation_candidate_ids(payload: dict[str, Any]) -> set[str]:
    """Return the stored and exact-mapped candidate identities for one observation."""

    stored_candidate = str(payload.get("candidate_id") or "")
    skill_id = str(payload.get("skill_id") or "")
    raw_signal = str(payload.get("signal") or "")
    occurrence_key = str(payload.get("occurrence_key") or "")
    if not (
        CANDIDATE_ID_RE.fullmatch(stored_candidate)
        and safe_slug(skill_id)
        and safe_slug(raw_signal)
        and candidate_id(skill_id, raw_signal) == stored_candidate
        and CANDIDATE_ID_RE.fullmatch(occurrence_key)
    ):
        return set()
    identities = {stored_candidate}
    signal = normalize_feedback_signal(
        raw_signal,
        legacy_mapping_version=LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION,
    )
    if signal:
        identities.add(candidate_id(skill_id, signal))
    return identities


def terminal_candidate_exists(root: Path, candidate: str) -> bool:
    return (root / staged_path(candidate)).exists() or (root / completed_path(candidate)).exists()


def candidate_gap_types(payload: dict[str, Any]) -> set[str]:
    """Return the safe gaps the candidate record actually carried into review."""

    values = payload.get("gap_types")
    if not isinstance(values, list):
        return set()
    return {
        value.strip()
        for value in values
        if isinstance(value, str) and safe_slug(value.strip())
    }


def _native_validate_candidate_record(
    payload: dict[str, Any], candidate: str, *, expected_status: str
) -> bool:
    expected = valid_candidate_record(payload, candidate, expected_status=expected_status)
    expected_gaps = sorted(candidate_gap_types(payload))
    reply = _native_skill_state({
        "kind": "validate_candidate", "payload": payload, "candidate": candidate, "expected_status": expected_status,
    })
    if reply is not None and reply == {"valid": expected, "gap_types": expected_gaps}:
        return reply["valid"]
    return expected


def valid_candidate_record(
    payload: dict[str, Any], candidate: str, *, expected_status: str
) -> bool:
    skill_id = str(payload.get("skill_id") or "")
    signal = str(payload.get("signal") or "")
    if (
        payload.get("schema_version") != SCHEMA_VERSION
        or payload.get("candidate_id") != candidate
        or payload.get("status") != expected_status
        or payload.get("privacy") != "safe_slugs_and_opaque_ids_only"
        or not safe_slug(skill_id)
        or normalize_feedback_signal(signal) != signal
        or candidate_id(skill_id, signal) != candidate
    ):
        return False
    if expected_status == "review_ready":
        count = payload.get("distinct_occurrences")
        threshold = payload.get("threshold", DEFAULT_REVIEW_THRESHOLD)
        return (
            isinstance(count, int)
            and isinstance(threshold, int)
            and threshold >= 1
            and count >= threshold
        )
    if expected_status == "staged_patch":
        return (
            payload.get("review_decision") == "stage_patch"
            and all(
                safe_slug(str(payload.get(field) or ""))
                for field in ("gap_type", "change_type", "promotion_target")
            )
            and bool(CANDIDATE_ID_RE.fullmatch(str(payload.get("draft_id") or "")))
            and is_sha256(payload.get("draft_sha256"))
        )
    return True


def skill_name_segment(target_relative: str) -> str:
    """Return the normalized <skill-name> segment of a "<...>/skills/<skill-name>/..." path.

    Used to bind a promotion_target to the exact skill directory a
    maintenance receipt touched, not merely to some segment of the path --
    a plain set-membership check let a generic promotion_target like
    "skills" or "workflows" match every skill file's path, since those
    words are literal directory segments shared by every skill under this
    layout.
    """

    reply = _native_skill_state({"kind": "skill_name_segment", "target_relative": target_relative})
    parts = Path(target_relative).parts
    expected = ""
    for index, part in enumerate(parts):
        if part.lower() in {"skills", "llm-skills"} and index + 1 < len(parts):
            expected = parts[index + 1].lower().replace("-", "_")
            break
    if reply is not None and set(reply) == {"segment"} and reply["segment"] == expected:
        return reply["segment"]
    return expected


def candidate_occurrence_count(root: Path, candidate: str) -> int:
    paths = list((root / observation_dir()).glob("*.json"))
    if isinstance(candidate, str) and CANDIDATE_ID_RE.fullmatch(candidate):
        count = SkillHistory.read("skill-history-count", paths, candidate)
        if type(count) is int and 0 <= count <= len(paths):
            return count
    occurrences: set[str] = set()
    for path in paths:
        payload = read_json(path)
        raw_signal = str(payload.get("signal") or "")
        occurrence_key = str(payload.get("occurrence_key") or "")
        signal = normalize_feedback_signal(
            raw_signal,
            legacy_mapping_version=LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION,
        )
        if not (
            payload.get("status") == "observed"
            and signal
            and candidate in observation_candidate_ids(payload)
            and CANDIDATE_ID_RE.fullmatch(occurrence_key)
        ):
            continue
        normalized = {
            **payload,
            "candidate_id": candidate,
            "signal": signal,
            "status": "review_ready",
            "distinct_occurrences": 2,
        }
        if valid_candidate_record(normalized, candidate, expected_status="review_ready"):
            occurrences.add(occurrence_key)
    return len(occurrences)


def valid_maintenance_receipt(
    receipt: dict[str, Any], candidate: str, verification_kind: str
) -> bool:
    target_sha256 = str(receipt.get("target_sha256") or "")
    expected = (
        safe_slug(verification_kind)
        and receipt.get("candidate_id") == candidate
        and receipt.get("status") == "SUCCESS"
        and receipt.get("returncode") == 0
        and receipt.get("target_scope") in {"rules", "project"}
        and receipt.get("verification_kind") == verification_kind
        and safe_slug(str(receipt.get("promotion_target") or ""))
        and bool(str(receipt.get("target_relative") or ""))
        and len(target_sha256) == 64
        and all(character in "0123456789abcdef" for character in target_sha256)
    )
    reply = _native_skill_state({
        "kind": "validate_maintenance_receipt", "receipt": receipt,
        "candidate": candidate, "verification_kind": verification_kind,
    })
    if reply is not None and set(reply) == {"valid"} and reply["valid"] is expected:
        return reply["valid"]
    return expected


def transition_record(source: Path, destination: Path, payload: dict[str, Any]) -> None:
    """Persist a new state, then atomically move it without split-brain files."""

    if destination.exists():
        raise ValueError("transition destination already exists")
    prior = read_json(source)
    atomic_write_json(source, payload)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        source.replace(destination)
    except OSError:
        atomic_write_json(source, prior)
        raise


def read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def json_count(path: Path) -> int:
    return json_file_count(path)
