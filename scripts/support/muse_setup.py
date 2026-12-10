"""Muse Code hook and agent setup.

Owner: Muse user-level setup. Allowed imports: Python stdlib,
support.managed_agent_files, support.setup_config_files, support.stable_launcher.
Forbidden imports: gate policy, lifecycle and registry modules. Callers/tests:
support.setup_agent_hooks_impl (`--runtime muse`, or every run when
~/.config/muse exists); tests/test_muse_setup.py. Verification:
python3 -m unittest tests.test_muse_setup.

What it writes, each preserving everything it does not own:
- ``~/.config/muse/settings.json``: PreToolUse and Stop gates plus a SessionEnd
  gate, merged into the existing ``hooks`` object. ``"schema_version": 1`` is
  inserted when absent and never changed when present; a value other than 1
  is reported as a conflict and left untouched, because Muse Code refuses to
  run with a malformed settings file.
- ``<project>/.muse/hooks.json`` (Moru Core root): the same three gates in
  project-hook form, merged per event so unrelated project hooks survive.
- ``~/.muse/agents/moru_*.md``: the three Moru roles from
  ``templates/muse-agents/``.

Unverified assumptions (2026-12-10, confirm with `muse --help` and a real
Muse session before relying on the gates):
- ``.muse/hooks.json`` uses the same ``{"hooks": {event: [{matcher, hooks}]}}``
  shape as Claude Code settings hooks. If Muse expects a different schema,
  the project file must be rewritten, not the user settings merge.
- Muse subagent files use Claude-style ``---`` frontmatter plus a body; the
  templates mirror ``templates/claude-agents/`` until the Muse format is
  confirmed.
- Muse tool names for the PreToolUse matcher are unverified, so the gate uses
  the ``.*`` matcher and inspects the tool itself instead of narrowing here.
- The hook commands call ``muse-pretool-gate`` / ``muse-stop-gate`` launcher
  aliases, mirroring ``claude-pretool-gate`` / ``claude-stop-gate``. Those
  aliases do not exist yet in the launcher; adding them (or a Muse hook
  adapter) is follow-up work -- until then the installed hooks fail soft via
  ``MORU_HOOK_SOFT_FAIL=1`` only if the launcher routes the alias, otherwise
  the command is not found and Muse reports the hook failure.
"""

from __future__ import annotations

from pathlib import Path

from support.managed_agent_files import install_managed_agents
from support.setup_config_files import quote, read_json, write_json
from support.stable_launcher import stable_launcher_path

FRONTMATTER_FENCE = "---"
# Muse agent files mirror the Claude layout: frontmatter fence, then the
# managed marker as a YAML comment on the second line.
MANAGED_MARKER = "# Moru Core managed Muse agent"
AGENT_NAMES = ("moru_explorer", "moru_worker", "moru_reviewer")
SOURCE_SUFFIX = ".md.template"

_PRETOOL_GATE_ALIAS = "muse-pretool-gate"
_STOP_GATE_ALIAS = "muse-stop-gate"
# Muse tool names are unverified (2026-12-10); the gate matches every tool
# and decides inside, instead of guessing a matcher that silently misses.
_PRETOOL_GATE_MATCHER = ".*"
_STOP_GATE_MATCHER = ""


def muse_home(home: Path | None = None) -> Path:
    return (Path.home() if home is None else home) / ".config" / "muse"


def muse_agents_dir(home: Path | None = None) -> Path:
    return (Path.home() if home is None else home) / ".muse" / "agents"


def configure_muse(
    dry_run: bool,
    *,
    root: Path,
    launcher_path: Path | None = None,
    home: Path | None = None,
) -> list[dict]:
    launcher = stable_launcher_path() if launcher_path is None else launcher_path
    # Install roles first: a missing or invalid template stops before any write.
    results = install_muse_agents(root, muse_agents_dir(home), dry_run)

    settings_target = muse_home(home) / "settings.json"
    pretool_cmd = (
        f"MORU_HOOK_SOFT_FAIL=1 {quote(str(launcher))} {_PRETOOL_GATE_ALIAS}"
    )
    stop_cmd = (
        f"MORU_HOOK_SOFT_FAIL=1 {quote(str(launcher))} {_STOP_GATE_ALIAS}"
    )
    spec = {
        "PreToolUse": (_PRETOOL_GATE_MATCHER, pretool_cmd, 10),
        "Stop": (_STOP_GATE_MATCHER, stop_cmd, 10),
        "SessionEnd": (_STOP_GATE_MATCHER, stop_cmd, 10),
    }
    schema_status = _ensure_schema_version(settings_target, dry_run)
    results.append(
        {"tool": "muse", "hook": "settings.schema_version", "status": schema_status, "path": str(settings_target)}
    )
    if schema_status != "conflict":
        for event, (matcher, command, timeout) in spec.items():
            status = _merge_settings_hook(settings_target, event, matcher, command, timeout, dry_run)
            results.append(
                {"tool": "muse", "hook": f"{event}_{'workflow_gate' if event == 'PreToolUse' else 'finish_gate'}", "status": status, "path": str(settings_target)}
            )

    hooks_target = root / ".muse" / "hooks.json"
    for event, (matcher, command, timeout) in spec.items():
        status = _merge_project_hook(hooks_target, event, matcher, command, timeout, dry_run)
        results.append(
            {"tool": "muse", "hook": f"project.{event}_{'workflow_gate' if event == 'PreToolUse' else 'finish_gate'}", "status": status, "path": str(hooks_target)}
        )
    return results


def _is_managed(content: bytes) -> bool:
    """Ownership is exactly the fence followed by the marker as lines one and two."""

    lines = content.splitlines()[:2]
    return len(lines) == 2 and lines[0] == FRONTMATTER_FENCE.encode() and lines[1] == MANAGED_MARKER.encode()


def install_muse_agents(root: Path, agents_dir: Path, dry_run: bool) -> list[dict]:
    """Install namespaced roles; source failures stop before any writes."""

    return install_managed_agents(
        template_dir=root / "templates" / "muse-agents",
        agents_dir=agents_dir,
        names=AGENT_NAMES,
        suffix=".md",
        source_suffix=SOURCE_SUFFIX,
        tool="muse",
        is_managed=_is_managed,
        dry_run=dry_run,
    )


def _ensure_schema_version(target: Path, dry_run: bool) -> str:
    """Insert schema_version 1 when absent; never change a present value.

    Muse Code fails every command on a settings file without
    ``"schema_version": 1``. A present value other than 1 is the user's (or
    another tool's) data, so it is reported as a conflict, not overwritten.
    """

    config = read_json(target)
    current = config.get("schema_version")
    if current == 1:
        return "ok"
    if current is not None:
        return "conflict"
    if dry_run:
        return "missing"
    config["schema_version"] = 1
    write_json(target, config)
    return "installed"


def _is_managed_command(command: str, alias: str) -> bool:
    return alias in command


def _merge_hook_groups(groups: list, event: str, matcher: str, command: str, timeout: int) -> tuple[list, str]:
    """Merge one managed hook group into an event's groups, preserving others.

    Returns the new groups and a status: ``ok`` when exactly the desired
    group is already present, ``missing`` when nothing managed is present,
    ``would_update`` when a stale managed group would be replaced.
    """

    alias = _PRETOOL_GATE_ALIAS if event == "PreToolUse" else _STOP_GATE_ALIAS
    current_count = 0
    has_stale_managed = False
    for group in groups:
        if not isinstance(group, dict):
            continue
        for hook in group.get("hooks", []):
            if not isinstance(hook, dict):
                continue
            hook_command = hook.get("command", "")
            if hook_command == command and group.get("matcher") == matcher:
                current_count += 1
                continue
            if _is_managed_command(hook_command, alias):
                has_stale_managed = True

    if current_count == 1 and not has_stale_managed:
        return groups, "ok"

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
            if not (isinstance(hook, dict) and _is_managed_command(str(hook.get("command", "")), alias))
        ]
        if remaining:
            updated = dict(group)
            updated["hooks"] = remaining
            cleaned.append(updated)
    cleaned.append({
        "matcher": matcher,
        "hooks": [{"type": "command", "command": command, "timeout": timeout}],
    })
    status = "would_update" if current_count or has_stale_managed else "missing"
    return cleaned, status


def _merge_settings_hook(target: Path, event: str, matcher: str, command: str, timeout: int, dry_run: bool) -> str:
    config = read_json(target)
    hooks = config.get("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
    groups = hooks.get(event, [])
    if not isinstance(groups, list):
        groups = []
    merged, status = _merge_hook_groups(groups, event, matcher, command, timeout)
    if status == "ok":
        return "ok"
    if dry_run:
        return status
    hooks[event] = merged
    config["hooks"] = hooks
    write_json(target, config)
    return "installed"


def _merge_project_hook(target: Path, event: str, matcher: str, command: str, timeout: int, dry_run: bool) -> str:
    data = read_json(target) if target.exists() else {}
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
    groups = hooks.get(event, [])
    if not isinstance(groups, list):
        groups = []
    merged, status = _merge_hook_groups(groups, event, matcher, command, timeout)
    if status == "ok":
        return "ok"
    if dry_run:
        return status
    hooks[event] = merged
    data["hooks"] = hooks
    write_json(target, data)
    return "installed"
