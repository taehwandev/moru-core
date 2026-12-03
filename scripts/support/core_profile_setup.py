"""Install the small-model Core checklist and Claude workflow profile setting.

Owner: opt-in Core profile installation during `setup-agent-hooks --profile`.
Allowed imports: pathlib, support.setup_config_files (read_json, write_json,
_atomic_write_bytes, SetupConfigError).
Forbidden imports: lifecycle hooks, network access, or mutation of unrelated
repo-owned AGENTS.md sections.
Callers/tests: support.setup_agent_hooks_impl, tests/test_core_profile_setup.py.
"""

from __future__ import annotations

from pathlib import Path

from support.setup_config_files import (
    SetupConfigError,
    _atomic_write_bytes,
    read_json,
    write_json,
)


# Preserve the canonical MANAGED MORU CORE ROUTING markers so linked-worktree
# protection (`claude_worktree_gate.adopts_moru_routing`) stays active under Core.
CHECKLIST_BEGIN = "<!-- BEGIN MANAGED MORU CORE ROUTING -->"
CHECKLIST_END = "<!-- END MANAGED MORU CORE ROUTING -->"
CORE_PROFILE_TAG = "<!-- moru-profile: core -->"
_MANAGED_PAIRS = (
    (CHECKLIST_BEGIN, CHECKLIST_END),
    ("<!-- BEGIN MANAGED MORU CORE CHECKLIST -->", "<!-- END MANAGED MORU CORE CHECKLIST -->"),
)
PROFILE_ENV_KEY = "MORU_WORKFLOW_PROFILE"


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---\n"):
        return text.strip()
    end = text.find("\n---\n", 4)
    if end == -1:
        return text.strip()
    return text[end + 5:].strip()


def _render_core_checklist_block(root: Path) -> str:
    template_path = root / "templates" / "core-agents-checklist.md"
    if not template_path.is_file():
        raise SetupConfigError(f"core checklist template is missing: {template_path}")
    body = _strip_frontmatter(template_path.read_text(encoding="utf-8"))
    return f"{CHECKLIST_BEGIN}\n{CORE_PROFILE_TAG}\n{body}\n{CHECKLIST_END}"


def _marker_decision(begin_count: int, end_count: int, reversed_order: bool) -> str:
    from support.native_probe_transport import NativeProbe

    result = NativeProbe.request("--setup-probe", "managed-marker-decision", {
        "begin_count": begin_count,
        "end_count": end_count,
        "reversed_order": reversed_order,
    })
    if result is not None and set(result) == {"decision"}:
        decision = result["decision"]
        if decision in ("absent", "replace", "invalid_order", "invalid_markers"):
            return decision
    if begin_count == end_count == 0:
        return "absent"
    if begin_count != 1 or end_count != 1:
        return "invalid_markers"
    return "invalid_order" if reversed_order else "replace"


def _profile_diff(matches: bool, clear: bool) -> str:
    from support.native_probe_transport import NativeProbe

    result = NativeProbe.request("--setup-probe", "workflow-profile-diff", {
        "matches": matches,
        "clear": clear,
    })
    if result is not None and set(result) == {"decision"}:
        decision = result["decision"]
        if decision in ("keep", "clear", "set"):
            return decision
    if matches:
        return "keep"
    return "clear" if clear else "set"


def install_core_checklist(project: Path, root: Path, *, dry_run: bool) -> dict:
    """Install or update the managed Core checklist in `<project>/AGENTS.md`."""
    project_dir = project.expanduser().resolve()
    if not project_dir.is_dir():
        raise SetupConfigError(f"target project directory does not exist: {project_dir}")
    target = project_dir / "AGENTS.md"
    block = _render_core_checklist_block(root)
    if not target.is_file():
        status = "missing" if dry_run else "installed"
        if not dry_run:
            _atomic_write_bytes(target, (block + "\n").encode("utf-8"), target)
        return {"tool": "project", "hook": "guidance.core_checklist", "status": status, "path": str(target)}

    original = target.read_text(encoding="utf-8")
    for begin, end in _MANAGED_PAIRS:
        start_idx = original.find(begin)
        end_idx = original.find(end)
        decision = _marker_decision(original.count(begin), original.count(end), end_idx < start_idx)
        if decision == "invalid_markers":
            raise SetupConfigError(f"invalid managed block markers in {target}")
        if decision == "invalid_order":
            raise SetupConfigError(f"invalid managed block order in {target}")
        if decision == "replace":
            updated = original[:start_idx] + block + original[end_idx + len(end):]
            if updated == original:
                return {"tool": "project", "hook": "guidance.core_checklist", "status": "ok", "path": str(target)}
            status = "would_update" if dry_run else "installed"
            if not dry_run:
                _atomic_write_bytes(target, updated.encode("utf-8"), target)
            return {"tool": "project", "hook": "guidance.core_checklist", "status": status, "path": str(target)}

    updated = f"{block}\n\n{original.lstrip()}"
    status = "missing" if dry_run else "installed"
    if not dry_run:
        _atomic_write_bytes(target, updated.encode("utf-8"), target)
    return {"tool": "project", "hook": "guidance.core_checklist", "status": status, "path": str(target)}


def configure_claude_workflow_profile(target: Path, profile: str, *, dry_run: bool) -> dict:
    """Set or clear MORU_WORKFLOW_PROFILE in Claude settings.json without touching other env keys."""
    config = read_json(target)
    env = config.get("env")
    if not isinstance(env, dict):
        env = {}
    current = env.get(PROFILE_ENV_KEY)
    desired = None if profile == "standard" else profile
    decision = _profile_diff(current == desired, desired is None)
    if decision == "keep":
        return {"tool": "claude", "hook": f"env.{PROFILE_ENV_KEY}", "status": "ok", "path": str(target)}
    status = "would_update" if dry_run else "installed"
    if not dry_run:
        updated_env = dict(env)
        if decision == "clear":
            updated_env.pop(PROFILE_ENV_KEY, None)
        else:
            updated_env[PROFILE_ENV_KEY] = desired
        if updated_env:
            config["env"] = updated_env
        else:
            config.pop("env", None)
        write_json(target, config)
    return {"tool": "claude", "hook": f"env.{PROFILE_ENV_KEY}", "status": status, "path": str(target)}
