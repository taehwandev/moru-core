"""Workspace group helpers for cross-repo project discovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_project_search import (
    build_and_add_candidate,
    find_project_root,
    instruction_files,
    project_markers,
    request_name_matches,
    safe_resolve,
    usable_directory,
)
from agent_project_types import INSTRUCTION_FILES, PROJECT_MARKERS, ProjectCandidate
from agent_workspace_registry import (
    CHECKPOINT_FIELDS,
    SCOPE_MODES,
    group_aliases,
    group_members,
    group_name,
    matches_request,
    member_aliases,
    member_path,
    member_role,
    workspace_groups,
)
from workflow_common import unique
from support.native_probe_transport import NativeProbe


def _member_match(aliases: list[str], request_lc: str, *, named_group: bool = False) -> bool:
    # Generic roles identify a member only inside its group or as a standalone selector.
    selector = request_lc.strip()
    return any(
        request_name_matches(alias, request_lc, allow_generic=named_group or selector == alias.strip().lower())
        for alias in aliases
    )


def add_workspace_group_candidates(
    candidates: dict[Path, ProjectCandidate],
    registry: dict[str, object],
    request_lc: str,
) -> None:
    """Add candidates from local workspace groups without selecting a repo alone."""
    group_payloads: list[dict[str, Any]] = []
    path_lookup: dict[str, Path] = {}
    ref_additions: list[dict[str, Any]] = []
    for group in workspace_groups(registry):
        g_aliases = group_aliases(group)
        group_alias_set = {alias.strip().lower() for alias in g_aliases if alias.strip()}
        group_matched = matches_request(g_aliases, request_lc)
        mem_rows: list[dict[str, Any]] = []
        for member in group_members(group):
            path = member_path(member)
            if not path or not path.exists():
                continue
            root = find_project_root(path) or usable_directory(path)
            if not root:
                continue
            aliases = member_aliases(member, root)
            root_str = str(root)
            path_lookup[root_str] = root
            mem_rows.append({"path": root_str, "aliases": aliases})
            specific_aliases = [a for a in aliases if a.strip().lower() not in group_alias_set]
            member_matched = _member_match(specific_aliases, request_lc, named_group=group_matched)
            if not group_matched and not member_matched:
                continue
            ref_additions.append({
                "path": root_str,
                "base_score": 120 if member_matched else 35,
                "reason": ("workspace group member alias matched request"
                           if member_matched else "workspace group alias matched request"),
                "source": "workspace_group",
                "aliases": unique([*g_aliases, *aliases]),
            })
        group_payloads.append({"group_aliases": g_aliases, "members": mem_rows})
    additions = ref_additions
    if group_payloads and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "agent-entry-scope-policy", {
            "mode": "score_workspace_group_members", "request_lc": request_lc, "groups": group_payloads,
        })
        if (isinstance(reply, dict) and set(reply) == {"additions"}
                and reply["additions"] == ref_additions
                and all(type(row.get("base_score")) is int for row in reply["additions"])):
            additions = reply["additions"]
    for item in additions:
        build_and_add_candidate(
            candidates, path_lookup[item["path"]], item["base_score"],
            item["reason"], item["source"], aliases=item["aliases"],
        )


def workspace_scope_manifest(
    registry: dict[str, object], request_lc: str, selected: ProjectCandidate | None, *,
    preselected: tuple[dict[str, Any] | None, str] | None = None,
    checkpoint: dict[str, object] | None = None, available_modes: list[str] | None = None,
) -> dict[str, object] | None:
    """Describe primary/secondary repo scope guidance for entry manifests."""
    group, matched_by = (
        preselected if preselected is not None else _select_workspace_group(registry, request_lc, selected)
    )
    scope_modes = list(SCOPE_MODES) if available_modes is None else list(available_modes)
    scope_cp = _scope_checkpoint() if checkpoint is None else checkpoint
    raw_role = group.get("lead_role") if group else None
    lead_role = (raw_role.strip() or None) if isinstance(raw_role, str) else None
    name = group_name(group) if group else None
    if group or selected:
        try:
            manifest = _native_scope(group, {
                "group": name, "matched_by": matched_by, "lead_role": lead_role,
                "selected_path": str(selected.path) if selected else None, "members": [],
                "available_modes": scope_modes, "scope_checkpoint": scope_cp,
            })
            if manifest is not None:
                return manifest
        except (OSError, ValueError, RuntimeError):
            pass
    if not group:
        return _single_repo_scope(selected, scope_modes, scope_cp) if selected else None

    members = _member_manifests(group, selected)
    selected_member = next((member for member in members if member.get("selected")), None)
    scope_mode = ("primary_selected_checkpoint_before_expansion" if selected_member and len(members) > 1
                  else ("single_repo" if selected_member else "needs_target_decision"))
    lead_member = next((m for m in members if lead_role and m.get("role") == lead_role), None)
    return {
        "scope_mode": scope_mode, "workspace_group": name, "lead_role": lead_role,
        "lead_repo": lead_member.get("path") if lead_member else None, "matched_by": matched_by,
        "primary_repo": selected_member.get("path") if selected_member else None,
        "primary_role": selected_member.get("role") if selected_member else None,
        "primary_candidates": [member["path"] for member in members if member.get("exists")],
        "members": members, "available_modes": scope_modes, "scope_checkpoint": scope_cp,
    }


def resolve_entry_target_scope(
    registry: dict[str, object], request_lc: str, selected: ProjectCandidate | None,
) -> dict[str, object] | None:
    """Resolve target workspace group and checkpoint policy with native probe + fail-closed fallback."""
    groups = workspace_groups(registry)
    selected_path = str(safe_resolve(selected.path)) if selected else None
    expected_group, expected_match = _select_workspace_group(registry, request_lc, selected)
    expected_index = groups.index(expected_group) if expected_group in groups else None
    expected_modes, expected_cp = list(SCOPE_MODES), _scope_checkpoint()
    if groups or selected:
        group_rows = [
            {"group_aliases": group_aliases(g), "members": [
                {"aliases": member_aliases(m, member_path(m)),
                 "resolved_path": _member_resolved_path(m) if selected_path else None}
                for m in group_members(g)
            ]}
            for g in groups
        ]
        native = NativeProbe.request("--completion-probe", "agent-entry-target-scope", {
            "request_lc": request_lc, "selected_path": selected_path, "groups": group_rows,
        })
        if (isinstance(native, dict)
                and set(native) == {"group_index", "matched_by", "available_modes", "scope_checkpoint"}
                and native["group_index"] == expected_index
                and type(native["group_index"]) is type(expected_index)
                and native["matched_by"] == expected_match
                and native["available_modes"] == expected_modes
                and native["scope_checkpoint"] == expected_cp):
            expected_modes, expected_cp = native["available_modes"], native["scope_checkpoint"]
    return workspace_scope_manifest(
        registry, request_lc, selected,
        preselected=(expected_group, expected_match), checkpoint=expected_cp, available_modes=expected_modes,
    )


def _native_scope(group: dict[str, Any] | None, payload: dict[str, Any]) -> dict[str, object] | None:
    """Batch ancestor facts into the existing scope projection. Keep registry aliases local."""
    if group and not NativeProbe.available():
        return None
    keys = {"scope_mode", "workspace_group", "matched_by", "primary_repo", "primary_role",
            "primary_candidates", "members", "available_modes", "scope_checkpoint"}
    operation = "workspace-scope-manifest"
    sources = []
    if group:
        operation = "workspace-project-manifest"
        keys.update(("lead_role", "lead_repo"))
        if payload["selected_path"] is not None:
            payload["selected_path"] = str(safe_resolve(Path(payload["selected_path"])))
        for index, member in enumerate(group_members(group)):
            path = member_path(member)
            if path is None:
                continue
            # File members start at the lexical parent, even for a symlink.
            if path.is_file() or len(sources) >= 128:
                return None
            sources.append(member)
            payload["members"].append({"path": str(path.resolve()), "role": member_role(member, index)})
    reply = NativeProbe.request("--completion-probe", operation, payload)
    manifest = reply["manifest"] if type(reply) is dict and set(reply) == {"manifest"} else None
    if type(manifest) is not dict or set(manifest) != keys:
        return None
    if group and not _restore_aliases(manifest, payload, sources):
        return None
    return manifest


def _restore_aliases(manifest: dict, payload: dict, sources: list[dict]) -> bool:
    members = manifest["members"]
    if type(members) is not list or len(members) != len(sources):
        return False
    for row, request, member in zip(members, payload["members"], sources):
        if type(row) is not dict or set(row) != {
            "path", "role", "aliases", "exists", "instruction_files", "markers", "selected",
        }:
            return False
        if (type(row["path"]) is not str or not row["path"].startswith("/")
                or row["role"] != request["role"] or type(row["exists"]) is not bool
                or row["aliases"] != [] or row["selected"] is not (payload["selected_path"] == row["path"])):
            return False
        root = Path(row["path"])
        path = Path(request["path"])
        if str(root) != row["path"] or (root != path and root not in path.parents):
            return False
        if bool(row["instruction_files"] or row["markers"]):
            if not row["exists"]:
                return False
        elif root != path:
            return False
        for key, names in (("instruction_files", INSTRUCTION_FILES), ("markers", PROJECT_MARKERS)):
            values = row[key]
            if type(values) is not list or values != [name for name in names if name in values]:
                return False
        row["aliases"] = member_aliases(member, root)
    return True


def _single_repo_scope(
    selected: ProjectCandidate, available_modes: list[str] | None = None,
    checkpoint: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "scope_mode": "single_repo", "workspace_group": None, "matched_by": "selected_project",
        "primary_repo": str(selected.path), "primary_role": None,
        "primary_candidates": [str(selected.path)], "members": [],
        "available_modes": list(SCOPE_MODES) if available_modes is None else available_modes,
        "scope_checkpoint": _scope_checkpoint() if checkpoint is None else checkpoint,
    }


def _scope_checkpoint() -> dict[str, object]:
    return {
        "required_before_secondary_write": True,
        "required_when": [
            "a secondary repo becomes the source of truth for the requested behavior",
            "the agent needs to write outside the selected primary repo",
            "verification must cross repo boundaries",
            "a single session would need additional workspace roots",
        ],
        "fields": list(CHECKPOINT_FIELDS),
    }


def _select_workspace_group(
    registry: dict[str, object],
    request_lc: str,
    selected: ProjectCandidate | None,
) -> tuple[dict[str, Any] | None, str]:
    selected_path = safe_resolve(selected.path) if selected else None
    for group in workspace_groups(registry):
        if matches_request(group_aliases(group), request_lc):
            return group, "group_alias"
        if any(_member_match(member_aliases(member, member_path(member)), request_lc) for member in group_members(group)):
            return group, "member_alias"
        if selected_path and any(_member_resolves_to(member, selected_path) for member in group_members(group)):
            return group, "selected_member"
    return None, ""


def _member_manifests(group: dict[str, Any], selected: ProjectCandidate | None) -> list[dict[str, object]]:
    selected_path = safe_resolve(selected.path) if selected else None
    members: list[dict[str, object]] = []
    for index, member in enumerate(group_members(group)):
        path = member_path(member)
        if not path:
            continue
        root = find_project_root(path) or usable_directory(path) or path
        resolved = safe_resolve(root)
        members.append(
            {
                "role": member_role(member, index),
                "path": str(resolved),
                "aliases": member_aliases(member, resolved),
                "exists": resolved.exists(),
                "instruction_files": instruction_files(resolved) if resolved.exists() else [],
                "markers": project_markers(resolved) if resolved.exists() else [],
                "selected": selected_path == resolved if selected_path else False,
            }
        )
    return members


def _member_resolved_path(member: dict[str, Any]) -> str | None:
    path = member_path(member)
    if not path:
        return None
    root = find_project_root(path) or usable_directory(path) or path
    return str(safe_resolve(root))


def _member_resolves_to(member: dict[str, Any], selected_path: Path) -> bool:
    return _member_resolved_path(member) == str(selected_path)
