"""Bind a recorded retrospective result to one real content-free observation."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from agent_skill_catalog import normalize_feedback_signal, parse_skill_ids
from agent_skill_state import (
    SCHEMA_VERSION,
    candidate_id,
    observation_dir,
    opaque_key,
    read_json,
)
from support.path_inventory import ordered_paths


def _observations(directory: Path) -> Iterable[dict[str, Any]]:
    # A retrospective that needs no recorded observation must not scan the store.
    for path in ordered_paths(directory, "*.json"):
        yield read_json(path)


def recorded_observation_failures(
    *,
    preflight: dict[str, Any],
    fields: dict[str, str],
    state_root: Path,
) -> list[str]:
    """Reject a self-reported ``recorded`` state without its current observation."""
    return _recorded_observation_failures(
        occurrence_key=opaque_key(str(preflight.get("agent_run_id") or "")),
        fields=fields,
        observations=_observations(state_root / observation_dir()),
    )


def _requires_observation(fields: dict[str, str]) -> bool:
    return (
        fields.get("outcome", "").strip().lower() == "reusable_gap"
        and fields.get("observation", "").strip().lower() == "recorded"
    )


def _recorded_observation_failures(
    *, occurrence_key: str, fields: dict[str, str], observations: Iterable[dict[str, Any]],
) -> list[str]:
    """Apply the same skill and occurrence binding to either observation reader."""
    if not _requires_observation(fields):
        return []

    checked_skills = set(filter(None, parse_skill_ids(fields.get("skills_checked", ""))))
    if not occurrence_key or not checked_skills:
        return [_missing_observation()]

    for payload in observations:
        if _matches_current_observation(payload, occurrence_key, checked_skills):
            return []
    return [_missing_observation()]


def _matches_current_observation(
    payload: dict[str, Any],
    occurrence_key: str,
    checked_skills: set[str],
) -> bool:
    return (
        str(payload.get("skill_id") or "") in checked_skills
        and _valid_observation_identity(payload, occurrence_key)
    )


def _valid_observation_identity(payload: dict[str, Any], occurrence_key: str) -> bool:
    """Require one canonical signal and its bound candidate and observation IDs."""
    skill_id = str(payload.get("skill_id") or "")
    raw_signal = str(payload.get("signal") or "")
    signal = normalize_feedback_signal(raw_signal)
    if not signal or signal != raw_signal:
        return False
    candidate = candidate_id(skill_id, signal)
    return (
        type(payload.get("schema_version")) is int
        and payload.get("schema_version") == SCHEMA_VERSION
        and payload.get("status") == "observed"
        and payload.get("privacy") == "safe_slugs_and_opaque_ids_only"
        and payload.get("occurrence_key") == occurrence_key
        and payload.get("candidate_id") == candidate
        and payload.get("observation_id") == opaque_key(f"{candidate}:{occurrence_key}")
    )


def _missing_observation() -> str:
    return (
        "retrospective check observation recorded requires a matching stored observation "
        "for the current occurrence and one checked skill"
    )
