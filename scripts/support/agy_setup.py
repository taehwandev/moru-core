"""Antigravity/AGY hook, status-line and permission setup."""

from __future__ import annotations

from pathlib import Path

from support.permission_entries import agy_legacy_permission_entries, agy_permission_entries
from support.setup_config_files import merge_permissions_allow, quote, read_json, write_json
from support.stable_launcher import is_disposable_root, stable_launcher_path
from support.statusline import _exact_statusline_policy

AGY_HOOK_GROUP = "moru-core"
AGY_DOCS_HOOK_SCRIPT = "agy_required_docs_hook.py"
_STATUSLINE_ALIAS = "agy-statusline"
_STATUSLINE_MARKER = "MORU_STATUSLINE=1"


def configure_agy(
    dry_run: bool,
    *,
    root: Path,
    scripts_dir: Path,
    launcher_path: Path | None = None,
    spill_available: bool = True,
) -> list[dict]:
    # No ~/.gemini/GEMINI.md or ~/.antigravity/AGENTS.md bridge: `moru agy` brings the instructions at launch.
    results = []
    if launcher_path is None:
        launcher_path = stable_launcher_path()

    cli_settings = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    statusline_cmd = (
        f"{_STATUSLINE_MARKER} {quote(str(launcher_path))} {_STATUSLINE_ALIAS}"
    )
    status = _merge_agy_statusline(cli_settings, statusline_cmd, dry_run)
    results.append({
        "tool": "agy",
        "hook": "statusLine",
        "status": status,
        "path": str(cli_settings),
    })

    entries = agy_permission_entries(scripts_dir, spill_available=spill_available)
    # Antigravity uses literal prefix matching inside command(prefix)
    entries.extend([
        "command(git)",
        "command(git remote)",
        "command(git fetch)",
        "command(git pull)",
        "command(git push)",
        "command(git merge)",
        "command(git rebase)",
        "command(git tag)",
        "command(git reset)",
        "command(git switch)",
        "command(git rev-parse)",
        "command(python3)",
        "command(python)",
        "command(swift)",
        "command(node)",
        "command(npm)",
        "command(npx)",
    ])
    cleanup_entries = agy_legacy_permission_entries(scripts_dir)
    if not spill_available:
        cleanup_entries += agy_permission_entries(scripts_dir, spill_available=True)
    targets = [
        cli_settings,
        Path.home() / ".gemini" / "config" / "config.json",
    ]

    for target in targets:
        status = merge_permissions_allow(
            target,
            entries,
            dry_run,
            cleanup_entries=cleanup_entries,
        )
        results.append({
            "tool": "agy",
            "hook": "permissions.MoruCorePython",
            "status": status,
            "path": str(target),
        })

    hooks_path = Path.home() / ".gemini" / "config" / "hooks.json"
    status = _merge_agy_hooks(hooks_path, _agy_hooks_spec(launcher_path), dry_run)
    results.append({
        "tool": "agy",
        "hook": "config.hooks",
        "status": status,
        "path": str(hooks_path),
    })
    status = _retire_agy_docs_hook(hooks_path, dry_run, root=root)
    results.append({
        "tool": "agy",
        "hook": "config.hooks.required_docs",
        "status": status,
        "path": str(hooks_path),
    })
    return results


_HOOKS_NAME = "moru"


def _agy_hooks_spec(launcher_path: Path) -> dict:
    """The named Antigravity hook that routes its lifecycle events through Moru."""

    def command(event: str) -> str:
        return f"MORU_HOOK_SOFT_FAIL=1 {quote(str(launcher_path))} agy-hook {event}"

    return {
        "PreInvocation": [{"type": "command", "command": command("pre-invocation"), "timeout": 20}],
        "PreToolUse": [{
            # invoke_subagent/run_subagent reach the hidden-worker rule (moru_visible_workers.AGY_SUBAGENT_TOOLS).
            "matcher": "run_command|read_file|view_file|write_file|edit_file|invoke_subagent|run_subagent",
            "hooks": [{"type": "command", "command": command("pre-tool"), "timeout": 25}],
        }],
        # The stop hook may run the page verifier (a browser pass and a judge call), so it needs minutes.
        "Stop": [{"type": "command", "command": command("stop"), "timeout": 600}],
    }


def _merge_agy_hooks(target: Path, spec: dict, dry_run: bool) -> str:
    """Install the Moru hook by name and leave every other named hook untouched."""

    config = read_json(target)
    if not isinstance(config, dict):
        config = {}
    current = config.get(_HOOKS_NAME)
    if current == spec:
        return "ok"
    if dry_run:
        return "would_update" if current is not None else "missing"
    config[_HOOKS_NAME] = spec
    write_json(target, config)
    return "installed" if current is None else "updated"


def _retire_agy_docs_hook(target: Path, dry_run: bool, *, root: Path) -> str:
    """Retire the former standalone ``moru-core`` PreInvocation group once durable.

    ``moru`` (``moru-hook agy-hook pre-invocation``) now runs required-doc
    delivery in-process. Only an entry whose command provably invokes
    ``agy_required_docs_hook.py`` is removed, and a task worktree never removes a
    working durable registration before the durable root itself is updated.
    """

    config = read_json(target)
    if not isinstance(config, dict):
        return "ok"
    current = config.get(AGY_HOOK_GROUP)
    old_command = _managed_agy_docs_hook_command(current)
    if not old_command:
        return "ok"
    if _keeps_durable_hook_from_worktree(old_command, root):
        return "ok (kept: this installer runs from a task worktree that outlives only its task)"
    if dry_run:
        return "would_remove"
    config.pop(AGY_HOOK_GROUP, None)
    write_json(target, config)
    return "removed"


def _managed_agy_docs_hook_command(current: object) -> str:
    if not isinstance(current, dict) or set(current) - {"PreInvocation", "enabled"}:
        return ""
    handlers = current.get("PreInvocation")
    if not isinstance(handlers, list) or len(handlers) != 1 or not isinstance(handlers[0], dict):
        return ""
    command = handlers[0].get("command")
    if not isinstance(command, str):
        return ""
    script_path = Path(command.split(" ", 1)[-1].strip("'\""))
    return command if script_path.name == AGY_DOCS_HOOK_SCRIPT else ""


def _hook_root(command: str) -> Path:
    """The checkout a `python3 <root>/scripts/<hook>.py` command runs from."""

    return Path(command.split(" ", 1)[-1].strip("'\"")).parent.parent


def _is_task_worktree(root: Path) -> bool:
    return is_disposable_root(root) or (root / ".git").is_file()


def _keeps_durable_hook_from_worktree(old_command: str, installer_root: Path) -> bool:
    """Whether an installer running from a task worktree should leave a durable hook in place."""

    old_root = _hook_root(old_command)
    old_script = Path(old_command.split(" ", 1)[-1].strip("'\""))
    return (
        _is_task_worktree(installer_root)
        and old_script.is_file()
        and not _is_task_worktree(old_root)
    )


def _merge_statusline_policy_python(payload: dict) -> dict:
    existing, command, dry_run = payload["existing_statusline"], payload["command"], bool(payload["dry_run"])
    existing_command = (
        str(existing.get("command") or "")
        if isinstance(existing, dict) and str(existing.get("type") or "") == "command"
        else ""
    )
    chained = _chained_command(existing_command) if _is_managed_statusline(existing_command) else existing_command
    while _is_managed_statusline(chained):
        chained = _chained_command(chained)
    desired = f"{command} --chain {quote(chained)}" if chained.strip() else command
    if existing_command == desired:
        status, should_write = "ok", False
    elif dry_run:
        status, should_write = "would_update", False
    else:
        status, should_write = "installed", True
    return {
        "status": status, "should_write": should_write, "desired_command": desired,
        "chained_command": chained, "entry": {"type": "command", "command": desired, "enabled": True},
    }


def _merge_statusline_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_statusline_policy(
        "agy-statusline-merge-policy", payload, _merge_statusline_policy_python(payload), native=native,
    )


def _merge_agy_statusline(target: Path, command: str, dry_run: bool) -> str:
    """Put Moru in the status line without evicting whoever already holds it."""

    config = read_json(target)
    plan = _merge_statusline_policy({
        "existing_statusline": config.get("statusLine"), "command": command, "dry_run": bool(dry_run),
    }, native=False)
    if plan["should_write"]:
        config["statusLine"] = plan["entry"]
        write_json(target, config)
    return plan["status"]


def _is_managed_statusline(command: str) -> bool:
    return command.startswith(f"{_STATUSLINE_MARKER} ")


def _chained_command(command: str) -> str:
    """The command a managed status-line entry was already chaining to."""

    marker = " --chain "
    index = command.find(marker)
    if index < 0:
        return ""
    return _unquote(command[index + len(marker):].strip())


def _unquote(value: str) -> str:
    """Undo one layer of the shell quoting `quote` applies."""

    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1].replace("'\\''", "'")
    return value
