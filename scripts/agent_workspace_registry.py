"""Registry parsing helpers for Moru Core workspace groups."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from agent_project_search import request_name_matches
from workflow_common import unique


SCOPE_MODES = (
    "single_repo",
    "primary_led_secondary_read",
    "primary_led_secondary_write",
    "multi_session",
)
CHECKPOINT_FIELDS = (
    "starting_primary",
    "new_source_of_truth",
    "secondary_repo",
    "mode",
    "write_scope",
    "verification",
    "session_model",
)


def workspace_groups(registry: dict[str, object]) -> list[dict[str, Any]]:
    raw_groups = registry.get("workspace_groups", [])
    if not isinstance(raw_groups, list):
        return []
    return [
        group
        for group in raw_groups
        if isinstance(group, dict) and group.get("disabled") is not True
    ]


def group_members(group: dict[str, Any]) -> list[dict[str, Any]]:
    raw_members = group.get("members", [])
    if not isinstance(raw_members, list):
        return []
    return [
        member
        for member in raw_members
        if isinstance(member, dict) and member.get("disabled") is not True
    ]


def group_name(group: dict[str, Any]) -> str:
    name = group.get("name") or group.get("id") or "workspace"
    return str(name)


def group_aliases(group: dict[str, Any]) -> list[str]:
    raw_aliases = group.get("aliases", [])
    aliases = _string_list(raw_aliases)
    return unique([group_name(group), *aliases])


def member_aliases(member: dict[str, Any], root: Path | None) -> list[str]:
    raw_aliases = member.get("aliases", [])
    role = member.get("role") or member.get("name")
    names = [str(role)] if isinstance(role, str) and role else []
    if root:
        names.append(root.name)
    return unique([*names, *_string_list(raw_aliases)])


def member_role(member: dict[str, Any], index: int) -> str:
    role = member.get("role") or member.get("name")
    if isinstance(role, str) and role:
        return role
    return f"member_{index + 1}"


def member_path(member: dict[str, Any]) -> Path | None:
    raw = member.get("root") or member.get("path")
    if not isinstance(raw, str) or not raw:
        return None
    return Path(os.path.expandvars(raw)).expanduser()


def matches_request(aliases: list[str], request_lc: str) -> bool:
    return any(request_name_matches(alias, request_lc, allow_generic=True) for alias in aliases)


def normalize_workspace_groups_policy(registry: dict[str, object]) -> list[dict[str, Any]]:
    """Fail-closed normalized active workspace group records for native policy callers."""
    from support.native_probe_transport import NativeProbe

    expected: list[dict[str, Any]] = []
    for group in workspace_groups(registry):
        members_out: list[dict[str, Any]] = []
        for idx, member in enumerate(group_members(group)):
            raw_root = member.get("root") or member.get("path")
            root_str = raw_root if isinstance(raw_root, str) and raw_root else None
            explicit_role = member.get("role") or member.get("name")
            m_aliases = [explicit_role] if isinstance(explicit_role, str) and explicit_role else []
            members_out.append({
                "role": member_role(member, idx),
                "raw_root": root_str,
                "aliases": unique([*m_aliases, *_string_list(member.get("aliases", []))]),
            })
        expected.append({
            "name": group_name(group),
            "aliases": group_aliases(group),
            "members": members_out,
        })
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "agent-entry-scope-policy", {
            "mode": "normalize_workspace_groups",
            "raw_groups": registry.get("workspace_groups", []),
        })
        if isinstance(reply, dict) and set(reply) == {"groups"} and reply["groups"] == expected:
            return reply["groups"]
    return expected


def _string_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str)]
