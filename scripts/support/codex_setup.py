"""Codex lifecycle-hook setup owned by Moru Core."""

from __future__ import annotations

from pathlib import Path

from support.setup_config_files import read_json, write_json


MANAGED_PRETOOL_ALIAS = "codex-pretool-gate"
MANAGED_STOP_ALIAS = "codex-stop-gate"
MANAGED_MAILBOX_ALIAS = "mailbox-hook deliver"
# spawn_agent..send_input are Codex's native subagent tools: inside the Moru app the gate turns them into
# visible agent terminals (moru_visible_workers.CODEX_SUBAGENT_TOOLS), so the matcher must hand them to the gate.
CODEX_PRETOOL_MATCHER = (
    "Edit|Write|MultiEdit|ApplyPatch|apply_patch|Bash|spawn_agent|resume_agent|followup_task|send_input"
)


def merge_codex_mailbox_delivery(target: Path, command: str, dry_run: bool) -> str:
    """Install mailbox delivery as a UserPromptSubmit hook beside user hooks.

    It belongs in hooks.json, not config.toml: a launcher such as cmux injects
    its own `-c hooks.UserPromptSubmit=...` per invocation, which replaces the
    config.toml key but runs alongside hooks.json entries.
    """

    config = read_json(target)
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    groups = hooks.get("UserPromptSubmit")
    if not isinstance(groups, list):
        groups = []
    managed = [str(hook.get("command") or "") for group in groups if isinstance(group, dict)
               for hook in group.get("hooks") or [] if isinstance(hook, dict)
               and MANAGED_MAILBOX_ALIAS in str(hook.get("command") or "")]
    if managed == [command]:
        return "ok"
    if dry_run:
        return "would_update" if managed else "missing"
    cleaned = _without_managed_hooks(groups, MANAGED_MAILBOX_ALIAS)
    cleaned.append({"hooks": [{"type": "command", "command": command, "timeout": 5}]})
    hooks["UserPromptSubmit"] = cleaned
    config["hooks"] = hooks
    write_json(target, config)
    return "installed"


def merge_codex_pre_tool_gate(target: Path, command: str, dry_run: bool) -> str:
    """Install one managed PreToolUse gate without replacing user hooks."""

    config = read_json(target)
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    groups = hooks.get("PreToolUse")
    if not isinstance(groups, list):
        groups = []

    current_count = 0
    stale = False
    for group in groups:
        if not isinstance(group, dict):
            continue
        for hook in group.get("hooks") or []:
            if not isinstance(hook, dict):
                continue
            hook_command = str(hook.get("command") or "")
            if hook_command == command and group.get("matcher") == CODEX_PRETOOL_MATCHER:
                current_count += 1
            elif MANAGED_PRETOOL_ALIAS in hook_command:
                stale = True

    if current_count == 1 and not stale:
        return "ok"
    if dry_run:
        return "would_update" if current_count or stale else "missing"

    cleaned = _without_managed_hooks(groups, MANAGED_PRETOOL_ALIAS)
    cleaned.append(
        {
            "matcher": CODEX_PRETOOL_MATCHER,
            "hooks": [{"type": "command", "command": command, "timeout": 10}],
        }
    )
    hooks["PreToolUse"] = cleaned
    config["hooks"] = hooks
    write_json(target, config)
    return "installed"


def merge_codex_stop_gate(target: Path, command: str, dry_run: bool) -> str:
    """Install one managed Stop hook while preserving every unrelated hook."""

    config = read_json(target)
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    groups = hooks.get("Stop")
    if not isinstance(groups, list):
        groups = []

    current_count = 0
    stale = False
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_hooks = group.get("hooks")
        if not isinstance(group_hooks, list):
            continue
        for hook in group_hooks:
            if not isinstance(hook, dict):
                continue
            hook_command = str(hook.get("command") or "")
            if hook_command == command:
                current_count += 1
            elif MANAGED_STOP_ALIAS in hook_command:
                stale = True

    if current_count == 1 and not stale:
        return "ok"
    if dry_run:
        return "would_update" if current_count or stale else "missing"

    cleaned = _without_managed_hooks(groups, MANAGED_STOP_ALIAS)
    cleaned.append(
        {
            "hooks": [
                {"type": "command", "command": command, "timeout": 10}
            ]
        }
    )
    hooks["Stop"] = cleaned
    config["hooks"] = hooks
    write_json(target, config)
    return "installed"


def _without_managed_hooks(groups: list, managed_alias: str) -> list:
    cleaned: list = []
    for group in groups:
        if not isinstance(group, dict):
            cleaned.append(group)
            continue
        group_hooks = group.get("hooks")
        if not isinstance(group_hooks, list):
            cleaned.append(group)
            continue
        remaining = [
            hook
            for hook in group_hooks
            if not (
                isinstance(hook, dict)
                and managed_alias in str(hook.get("command") or "")
            )
        ]
        if remaining:
            updated = dict(group)
            updated["hooks"] = remaining
            cleaned.append(updated)
    return cleaned
