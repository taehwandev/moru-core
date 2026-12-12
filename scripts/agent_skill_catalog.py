"""Canonical skill identifiers available to retrospective learning."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable

from support.native_probe_transport import NativeProbe
from support.project_tree import PRUNED_RUN_STATE, iter_project_files


SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,80}$")
NO_SKILL_IDS = frozenset({"none", "none_loaded", "no_skill_used"})
PROJECT_SKILL_ROOTS = (
    Path(".agents/shared/llm-skills"),
    Path(".agents/local/skills"),
    Path(".agent/skills"),
    Path(".agents/skills"),
    Path(".codex/skills"),
)
FEEDBACK_SIGNALS = frozenset(
    {
        "missing_rule",
        "unclear_ownership",
        "weak_verification",
        "stale_guidance",
        "missing_platform_guidance",
        "ambiguous_decision",
        "execution_error",
    }
)
LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION = 1
LEGACY_FEEDBACK_SIGNAL_MAP = {
    "claimed_visual_parity_without_source_diff": "weak_verification",
    "custom_evidence_binding": "missing_rule",
    "feature_inherits_toggle_reachability": "missing_rule",
    "focus_guard_disables_shortcuts": "missing_rule",
    "grill_me_evidence_prewrite_validation": "weak_verification",
    "live_runtime_identity_check": "weak_verification",
    "measure_metric_before_reporting_it": "weak_verification",
    "optional_evaluation_can_be_skipped": "missing_rule",
    "project_scope_container_dir": "unclear_ownership",
    "question_battery_rejected_on_fast_pivot": "ambiguous_decision",
    "stale_cache_path_ids": "stale_guidance",
    "transparent_label_still_occupies_layout": "missing_rule",
    "worker_self_reported_counts_unverified": "weak_verification",
}


SKILL_ID_ALIASES = {
    "small_change": "agent_operating_skill",
}


def normalize_skill_id(value: str) -> str:
    raw = value.strip()
    if "/" in raw or "\\" in raw:
        parts = [part for part in raw.replace("\\", "/").split("/") if part]
        for index, part in enumerate(parts[:-1]):
            if part in SKILL_CONTAINER_DIRS:
                raw = parts[index + 1]
                break
    normalized = raw.strip().lower().replace("-", "_")
    normalized = SKILL_ID_ALIASES.get(normalized, normalized)
    return normalized if SKILL_ID_RE.fullmatch(normalized) else ""


def parse_skill_ids(value: str) -> list[str]:
    raw_items = [item.strip() for item in re.split(r"\s*,\s*", value) if item.strip()]
    return [normalize_skill_id(item) for item in raw_items]


def normalize_feedback_signal(
    value: str,
    *,
    legacy_mapping_version: int | None = None,
) -> str:
    normalized = value.strip()
    if normalized in FEEDBACK_SIGNALS:
        return normalized
    if legacy_mapping_version == LEGACY_FEEDBACK_SIGNAL_MAPPING_VERSION:
        return LEGACY_FEEDBACK_SIGNAL_MAP.get(normalized, "")
    return ""


SKILL_CONTAINER_DIRS = frozenset({"skills", "llm-skills"})


def skill_ids_from_doc_paths(paths: Iterable[str]) -> set[str]:
    """Name the skill bundles a set of document paths belongs to.

    A route lists documents, and the retrospective names skills, so the two
    could not be compared until one was expressed in the other's terms. A
    bundle owns everything beneath it -- `SKILL.md` and every reference -- so
    the id is the directory immediately after the `skills` or `llm-skills`
    container, whatever depth the document sits at below it.
    """

    raw_paths = [str(raw) for raw in paths]
    if not raw_paths:
        return set()
    result = _skill_query("skill-catalog-doc-paths", {"paths": raw_paths})
    ids = _checked_ids(result["ids"]) if result.keys() == {"ids"} else None
    return ids if ids is not None else _ids_from_paths(raw_paths)


def _ids_from_paths(raw_paths: list[str]) -> set[str]:
    ids: set[str] = set()
    for raw in raw_paths:
        parts = [part for part in raw.replace("\\", "/").split("/") if part]
        for index, part in enumerate(parts[:-1]):
            if part in SKILL_CONTAINER_DIRS:
                skill_id = normalize_skill_id(parts[index + 1])
                if skill_id:
                    ids.add(skill_id)
                break
    return ids


def canonical_skill_ids(project: Path, rules: Path) -> set[str]:
    """Return IDs backed by canonical rule or project-local skill bundles."""
    return skill_catalog_for_docs(project, rules, [])[0]


def skill_catalog_for_docs(project: Path, rules: Path, paths: list[str]) -> tuple[set[str], set[str]]:
    """Keep registered IDs separate from the bundles in the route manifest."""
    payload: dict[str, object] = {"project": os.path.abspath(project), "rules": os.path.abspath(rules)}
    if paths:
        payload["paths"] = paths
    result = _skill_query("skill-catalog-canonical", payload)
    canonical = _checked_ids(result.get("ids"))
    if canonical is not None:
        # Older readers ignore the paths and return only canonical IDs.
        if result.keys() == {"ids"}:
            return canonical, _ids_from_paths(paths)
        if paths and result.keys() == {"ids", "loaded"}:
            loaded = _checked_ids(result["loaded"])
            if loaded is not None and len(loaded) <= len(paths):
                # An empty set exempts the run from the loaded-skill check.
                return canonical, loaded or _ids_from_paths(paths)
    return _canonical_ids(project, rules), _ids_from_paths(paths)


def _canonical_ids(project: Path, rules: Path) -> set[str]:
    ids = _skill_ids_under(rules.resolve())
    project_root = project.resolve()
    for relative in PROJECT_SKILL_ROOTS:
        skill_root = project_root / relative
        # A repository-local registration cannot point at an external catalog.
        if skill_root.resolve().is_relative_to(project_root):
            ids.update(_skill_ids_under(skill_root))
    return ids


def _skill_query(operation: str, payload: dict[str, object]) -> dict[str, object]:
    if not NativeProbe.available():
        return {}
    result = NativeProbe.request("--completion-probe", operation, payload)
    return result if type(result) is dict else {}


def _checked_ids(ids: object) -> set[str] | None:
    if type(ids) is not list or not all(
        type(item) is str and bool(SKILL_ID_RE.fullmatch(item)) for item in ids
    ):
        return None
    return set(ids)


def _skill_ids_under(root: Path) -> set[str]:
    """Collect skill ids without walking one directory per recorded run.

    `.moru/runs` is state, but `.moru/skills` beside it is tracked content its
    own ignore file deliberately keeps, so only the run directories are
    pruned. In an integrated checkout they hold a second copy of the
    repository, which is why the walk found 320 skill documents to keep 159 --
    and why every id but one was being read twice.
    """

    if not root.is_dir():
        return set()
    ids: set[str] = set()
    for skill_doc in iter_project_files(root, "SKILL.md", pruned=PRUNED_RUN_STATE):
        # The walker does not follow directory links, but a SKILL.md file can
        # itself be a link. Require a real document inside this trusted root.
        if not skill_doc.resolve().is_relative_to(root.resolve()) or not skill_doc.is_file():
            continue
        skill_id = normalize_skill_id(skill_doc.parent.name)
        if skill_id and _has_skill_container(skill_doc, root):
            ids.add(skill_id)
    return ids


def _has_skill_container(skill_doc: Path, root: Path) -> bool:
    try:
        parts: Iterable[str] = skill_doc.relative_to(root).parts[:-2]
    except ValueError:
        return False
    return root.name in {"skills", "llm-skills"} or any(
        part in {"skills", "llm-skills"} for part in parts
    )
