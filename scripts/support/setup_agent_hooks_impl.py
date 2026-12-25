"""Runtime hook setup entry flow for Moru Core."""

from __future__ import annotations


import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from support.agy_setup import configure_agy
from support.claude_setup import configure_claude
from support.grok_setup import configure_grok
from support.muse_setup import configure_muse
from support.codex_agent_setup import install_codex_agents
from support.codex_approval_setup import merge_codex_approvals_reviewer
from support.codex_permissions import merge_codex_worktree_roots, reset_moru_permission_default
from support.codex_setup import (
    merge_codex_mailbox_delivery,
    merge_codex_pre_tool_gate,
    merge_codex_stop_gate,
)
from support.codex_statusline_setup import setup_codex_status_line
from support.maintenance_scheduler import configure_maintenance_scheduler
from support.permission_entries import (
    claude_legacy_permission_entries,
    claude_project_permission_entries,
    codex_legacy_prefix_rule_entries,
    codex_prefix_rule_entries,
)
from support.project_type_detection import detect_project_permissions, preview_project_markers
from support.moru_launcher_check import moru_launcher_result, print_launcher_notices
from support.runtime_bridge_cleanup import cleanup_runtime_bridges, print_cleanup
from support.setup_config_files import (
    merge_codex_prefix_rules,
    merge_permissions_allow,
    SetupConfigError,
    print_results,
    quote,
)
from support.stable_launcher import ensure_stable_launcher, stable_launcher_path
from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe
from agent_worktree_identity import worktree_root

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
DEFAULT_SPILL_SETUP_HELPER = (
    Path.home()
    / "Library/Application Support/Spill/adapters/setup/spill-token-metering-setup.mjs"
)
DEFAULT_GITHUB_DIR = Path.home() / "GitHub"

def main() -> None:
    try:
        _main()
    except SetupConfigError as error:
        print(f"Setup stopped: {error}", file=sys.stderr)
        raise SystemExit(1) from None


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Configure AI runtime hooks and permissions for Moru Core (instructions come from `moru`)."
    )
    parser.add_argument(
        "--refresh-project-guidance", action="append", type=Path, default=[],
        metavar="PATH", help="Refresh the known stale dispatch paragraph in an existing managed AGENTS.md; repeat per project.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without writing files.",
    )
    parser.add_argument(
        "--cleanup-runtime-bridges",
        action="store_true",
        help="Remove only the legacy Moru runtime bridge blocks from ~/.claude/CLAUDE.md, ~/.codex/AGENTS.md, "
             "~/.gemini/GEMINI.md, ~/.antigravity/AGENTS.md and ~/.grok/rules/moru-core.md; "
             "with --dry-run, print what would be removed.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if any required hook is missing.",
    )
    parser.add_argument(
        "--target",
        metavar="PATH",
        help="Also install project-level permissions for this external project directory.",
    )
    parser.add_argument(
        "--github-projects",
        action="store_true",
        help="Also install project-level permissions for all ~/GitHub/* projects.",
    )
    parser.add_argument(
        "--runtime",
        action="append",
        choices=("agy", "claude", "codex", "grok", "muse"),
        default=[],
        help="Limit user-level runtime hook setup to one or more runtimes.",
    )
    parser.add_argument(
        "--reset-codex-permission-default",
        action="store_true",
        help="Reset Moru or missing profile selection to :workspace; preserve other settings.",
    )
    parser.add_argument(
        "--codex-auto-review", action="store_true",
        help="Opt in to Codex automatic approval review; preserve sandbox and approval policy.",
    )
    parser.add_argument(
        "--profile",
        choices=("core", "standard", "advanced"),
        default=None,
        help="Set workflow profile (use 'core' for small-model 25-line checklist and compact hooks).",
    )
    return parser


def _plan_setup_cli(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict:
    selected_list = list(args.runtime)
    selected = set(selected_list)
    installed = {
        "claude": _has_claude(),
        "codex": _has_codex(),
        "agy": _has_agy(),
        "grok": _has_grok(),
        "muse": _has_muse(),
    }
    bad_auto = bool(args.codex_auto_review and (args.reset_codex_permission_default or (selected and "codex" not in selected)))
    bad_reset = bool(args.reset_codex_permission_default and (args.target or args.github_projects or selected_list not in ([], ["codex"])))
    bad_clean = bool(args.cleanup_runtime_bridges and (args.target or args.github_projects or selected or args.check or args.profile))
    runtimes = [
        name for name, opt_in in (("claude", False), ("codex", False), ("agy", False), ("grok", False), ("muse", True))
        if installed[name] and (name in selected if opt_in else (not selected or name in selected))
    ]
    bad_no_codex = bool(not args.reset_codex_permission_default and not args.cleanup_runtime_bridges and args.codex_auto_review and "codex" not in runtimes)
    must_fail = bad_auto or bad_reset or bad_clean or bad_no_codex
    exp_mode = "reset_codex_default" if args.reset_codex_permission_default else ("cleanup_runtime_bridges" if args.cleanup_runtime_bridges else "setup")
    exp_dry = bool(args.dry_run) if exp_mode == "cleanup_runtime_bridges" else bool(args.dry_run or args.check)
    if not any(installed.values()) and not (
        args.codex_auto_review or args.reset_codex_permission_default or args.cleanup_runtime_bridges
    ):
        return {
            "ok": True, "error": "", "mode": "setup", "dry_run": exp_dry,
            "runtimes": [], "launcher_configured": False, "configure_scheduler": False,
        }
    reply = NativeProbe.request("--completion-probe", "setup-cli-plan", {
        "kind": "validate_args",
        "codex_auto_review": bool(args.codex_auto_review),
        "reset_codex_permission_default": bool(args.reset_codex_permission_default),
        "cleanup_runtime_bridges": bool(args.cleanup_runtime_bridges),
        "has_target": bool(args.target),
        "github_projects": bool(args.github_projects),
        "selected_runtimes": selected_list,
        "check": bool(args.check),
        "has_profile": bool(args.profile),
        "dry_run": bool(args.dry_run),
        "installed": installed,
    })
    keys = {"ok", "error", "mode", "dry_run", "runtimes", "launcher_configured", "configure_scheduler"}
    if (
        isinstance(reply, dict) and set(reply) == keys
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
        and (
            not reply["ok"]
            or (
                reply["mode"] == exp_mode and reply["dry_run"] is exp_dry
                and (exp_mode != "setup" or (
                    reply["runtimes"] == runtimes
                    and reply["launcher_configured"] is bool(runtimes)
                    and reply["configure_scheduler"] is bool(runtimes and not selected)
                ))
            )
        )
    ):
        if not reply["ok"]:
            parser.error(reply["error"])
        return reply
    if bad_auto:
        parser.error("--codex-auto-review requires Codex setup and cannot be combined with permission-default reset")
    if bad_reset:
        parser.error("--reset-codex-permission-default cannot be combined with other setup targets")
    if bad_clean:
        parser.error("--cleanup-runtime-bridges combines only with --dry-run")
    if bad_no_codex:
        parser.error("--codex-auto-review requires an installed Codex runtime")
    return {
        "ok": True, "error": "", "mode": exp_mode, "dry_run": exp_dry,
        "runtimes": runtimes if exp_mode == "setup" else [],
        "launcher_configured": bool(runtimes) if exp_mode == "setup" else False,
        "configure_scheduler": bool(runtimes and not selected) if exp_mode == "setup" else False,
    }


def _main() -> None:
    parser = _argument_parser()
    args = parser.parse_args()

    plan = _plan_setup_cli(args, parser)
    if plan["mode"] == "reset_codex_default":
        _reset_codex_default(args, parser)
        return
    if plan["mode"] == "cleanup_runtime_bridges":
        print_cleanup(cleanup_runtime_bridges(plan["dry_run"]), plan["dry_run"])
        return

    dry_run = bool(plan["dry_run"])
    selected_runtimes = set(args.runtime)
    spill_available = _has_spill_setup_helper()
    results: list[dict] = []
    from support.project_guidance import refresh_project_guidance

    active_runtimes = set(plan["runtimes"])
    configure_claude_runtime = "claude" in active_runtimes
    configure_codex_runtime = "codex" in active_runtimes
    configure_agy_runtime = "agy" in active_runtimes
    configure_grok_runtime = "grok" in active_runtimes
    configure_muse_runtime = "muse" in active_runtimes
    if args.codex_auto_review:
        _check_codex_approval_setup(Path.home() / ".codex" / "config.toml")
    for project in args.refresh_project_guidance:
        results.append(refresh_project_guidance(project, ROOT, dry_run=dry_run))
    launcher_configured = bool(plan["launcher_configured"])
    if launcher_configured:
        results += ensure_stable_launcher(ROOT, dry_run)
        results.append(moru_launcher_result())
    if plan["configure_scheduler"]:
        results += configure_maintenance_scheduler(ROOT, dry_run)

    if configure_claude_runtime:
        results += configure_claude(
            dry_run,
            root=ROOT,
            scripts_dir=SCRIPTS_DIR,
            launcher_path=stable_launcher_path(),
            spill_available=spill_available,
        )
        if args.profile and not args.target:
            from support.core_profile_setup import configure_claude_workflow_profile

            results.append(
                configure_claude_workflow_profile(
                    Path.home() / ".claude" / "settings.json",
                    args.profile,
                    dry_run=dry_run,
                )
            )

    if configure_codex_runtime:
        results += configure_codex(dry_run, root=ROOT, enable_auto_review=args.codex_auto_review)

    if configure_agy_runtime:
        results += configure_agy(
            dry_run,
            root=ROOT,
            scripts_dir=SCRIPTS_DIR,
            launcher_path=stable_launcher_path(),
            spill_available=spill_available,
        )

    if configure_grok_runtime:
        results += configure_grok(dry_run, root=ROOT, launcher_path=stable_launcher_path())

    if configure_muse_runtime:
        results += configure_muse(dry_run, root=ROOT, launcher_path=stable_launcher_path())

    results += configure_target_projects(
        args,
        selected_runtimes=selected_runtimes,
        dry_run=dry_run,
        launcher_configured=launcher_configured,
        spill_available=spill_available,
    )
    if args.profile == "core" and args.target:
        from support.core_profile_setup import install_core_checklist

        results.append(install_core_checklist(Path(args.target), ROOT, dry_run=dry_run))

    print_results(results, dry_run)
    print_launcher_notices(results)
    fail_if_setup_incomplete(args, results)


def _reset_codex_default(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.target or args.github_projects or args.runtime not in ([], ["codex"]):
        parser.error("--reset-codex-permission-default cannot be combined with other setup targets")
    target = Path.home() / ".codex" / "config.toml"
    try:
        status = reset_moru_permission_default(target, args.dry_run or args.check)
    except ValueError as error:
        parser.error(str(error))
    print(f"Codex default selection: {status}. No network, filesystem, or approval policy was added.")
    print("Existing sessions retain host-applied permissions; reconnect and verify effective access separately.")
    if args.check and status == "would_update":
        raise SystemExit(1)


def _notice_moru_permission_default(config_target: Path) -> None:
    """Point at the explicit reset when a Moru default remains; never change or abort setup.

    This is a read-only notice inside ordinary setup. A configuration the reset
    would refuse (more than one top-level default) is reported the same way
    rather than raised, because the notice must not stop the installers after it.
    """

    try:
        status = reset_moru_permission_default(config_target, dry_run=True)
    except ValueError as error:
        print(
            f"Codex notice: {error}. Resolve the duplicate top-level default_permissions "
            "in ~/.codex/config.toml before using --reset-codex-permission-default.",
            file=sys.stderr,
        )
        return
    if status == "would_update":
        print(
            "Codex notice: default_permissions selects the Moru workspace profile or is missing with profiles. Older Moru setup "
            "selected it automatically; the current file cannot prove who selected it. "
            "To select the built-in :workspace default, explicitly run "
            "setup-agent-hooks.py --reset-codex-permission-default. "
            "Setup readiness does not verify this session's network or Full access.",
            file=sys.stderr,
        )


def configure_target_projects(
    args: argparse.Namespace,
    *,
    selected_runtimes: set[str],
    dry_run: bool,
    launcher_configured: bool,
    spill_available: bool,
) -> list[dict]:
    """Configure the selected runtime integrations in explicit or bulk target repos."""
    explicit_target = Path(args.target).expanduser().resolve() if args.target else None
    target_paths = [explicit_target] if explicit_target else []
    if args.github_projects:
        target_paths += _find_github_projects()

    results: list[dict] = []
    if target_paths and not launcher_configured:
        results += ensure_stable_launcher(ROOT, dry_run)

    configure_claude_target = _runtime_selected("claude", selected_runtimes) and _has_claude()
    configure_codex_target = _runtime_selected("codex", selected_runtimes) and _has_codex()
    previews = {}
    if (dry_run and args.github_projects and not explicit_target
            and selected_runtimes == {"claude"} and configure_claude_target):
        previews = preview_project_markers(target_paths)
    for project_path in target_paths:
        if configure_claude_target:
            preview = previews.get(project_path)
            results += configure_external_project(
                project_path, SCRIPTS_DIR, dry_run, spill_available=spill_available,
                preview_markers=preview.markers if preview else None,
                preview_scripts=preview.scripts if preview else None,
            )
        if configure_codex_target:
            config_target = Path.home() / ".codex" / "config.toml"
            status = merge_codex_worktree_roots(
                config_target,
                [worktree_root(project_path)],
                dry_run,
            )
            results.append(
                {
                    "tool": "codex",
                    "hook": f"permissions.worktrees.{project_path.name}",
                    "status": status,
                    "path": str(config_target),
                }
            )
    return results


def fail_if_setup_incomplete(args: argparse.Namespace, results: list[dict]) -> None:
    if not results:
        return
    has_conflict = any(result["status"] == "conflict" for result in results)
    missing = [result for result in results if result["status"] == "missing" or (
        result["status"] == "would_update" and result["tool"] in {"codex", "claude"}
        and (result.get("hook", "").startswith("agents.") or result.get("hook") == "approvalsReviewer")
    )]
    must_fail = has_conflict or bool(args.check and missing)
    rows = [
        {"tool": str(r.get("tool", "")), "hook": str(r.get("hook", "")), "status": str(r.get("status", ""))}
        for r in results
    ]
    reply = NativeProbe.request("--completion-probe", "setup-cli-plan", {
        "kind": "check_incomplete", "check": bool(args.check), "results": rows,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"should_fail", "exit_code", "message"}
        and type(reply["should_fail"]) is bool and type(reply["exit_code"]) is int
        and type(reply["message"]) is str
        and reply["should_fail"] is must_fail
        and (not must_fail or (reply["exit_code"] == 1 and bool(reply["message"])))
    ):
        if reply["should_fail"]:
            print(reply["message"], file=sys.stderr)
            raise SystemExit(reply["exit_code"])
        return
    if has_conflict:
        print(
            "\nSetup conflicts with user-owned files or symlinks. Preserve them and "
            "resolve the reported paths before retrying.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    if args.check and missing:
        if any(result.get("hook") == "approvalsReviewer" for result in missing):
            print("\nRun `python3 scripts/setup-agent-hooks.py --runtime codex --codex-auto-review` to apply the requested reviewer setting.", file=sys.stderr)
        else:
            print(
                "\nRun `python3 scripts/setup-agent-hooks.py` to install or refresh "
                "missing or stale hooks, permissions, or agent roles.",
                file=sys.stderr,
            )
        raise SystemExit(1)


def _has_claude() -> bool:
    return (Path.home() / ".claude").is_dir() or bool(shutil.which("claude"))


def _runtime_selected(runtime: str, selected_runtimes: set[str]) -> bool:
    return not selected_runtimes or runtime in selected_runtimes


def _has_codex() -> bool:
    return (Path.home() / ".codex").is_dir() or bool(shutil.which("codex"))


def _has_agy() -> bool:
    gemini_home = Path.home() / ".gemini"
    return (
        gemini_home.is_dir()
        or bool(shutil.which("agy"))
        or bool(shutil.which("antigravity"))
        or bool(shutil.which("gemini"))
    )


def _has_grok() -> bool:
    return (Path.home() / ".grok").is_dir() or bool(shutil.which("grok"))


def _has_muse() -> bool:
    return (Path.home() / ".config" / "muse").is_dir() or bool(shutil.which("muse"))


def _spill_setup_helper_path() -> Path:
    override = os.environ.get("MORU_SPILL_HELPER_PATH", "")
    return Path(override) if override else DEFAULT_SPILL_SETUP_HELPER


def _has_spill_setup_helper() -> bool:
    return _spill_setup_helper_path().is_file()


def _check_codex_approval_setup(target: Path) -> None:
    readiness = merge_codex_approvals_reviewer(target, True, enable_auto_review=True)
    if not readiness.startswith("ok") and readiness != "would_update":
        raise SetupConfigError("Codex approval reviewer cannot be safely merged; config left unchanged")


def configure_codex(dry_run: bool, *, root: Path, enable_auto_review: bool = False) -> list[dict]:
    config_target = Path.home() / ".codex" / "config.toml"
    if enable_auto_review:
        _check_codex_approval_setup(config_target)
    agent_results = install_codex_agents(root, Path.home() / ".codex" / "agents", dry_run)
    rules_target = Path.home() / ".codex" / "rules" / "default.rules"
    scripts_dir = root / "scripts"
    rules_status = merge_codex_prefix_rules(
        rules_target,
        codex_prefix_rule_entries(scripts_dir),
        dry_run,
        cleanup_entries=codex_legacy_prefix_rule_entries(scripts_dir),
    )
    hooks_target = Path.home() / ".codex" / "hooks.json"
    pretool_command = (
        f"MORU_HOOK_SOFT_FAIL=1 {quote(str(stable_launcher_path()))} "
        "codex-pretool-gate"
    )
    pretool_status = merge_codex_pre_tool_gate(
        hooks_target, pretool_command, dry_run
    )
    stop_command = (
        f"MORU_HOOK_SOFT_FAIL=1 {quote(str(stable_launcher_path()))} "
        "codex-stop-gate"
    )
    stop_status = merge_codex_stop_gate(hooks_target, stop_command, dry_run)
    mailbox_command = (
        f"MORU_HOOK_SOFT_FAIL=1 {quote(str(stable_launcher_path()))} "
        "mailbox-hook deliver --runtime codex"
    )
    mailbox_status = merge_codex_mailbox_delivery(hooks_target, mailbox_command, dry_run)
    reviewer_status = merge_codex_approvals_reviewer(
        config_target, dry_run, enable_auto_review=enable_auto_review,
    )
    status_line_status = setup_codex_status_line(config_target, dry_run)
    permissions_status = merge_codex_worktree_roots(
        config_target,
        [worktree_root(root)],
        dry_run,
    )
    _notice_moru_permission_default(config_target)
    return agent_results + [
        {
            "tool": "codex",
            "hook": "rules.MoruCorePython",
            "status": rules_status,
            "path": str(rules_target),
        },
        {
            "tool": "codex",
            "hook": "PreToolUse_workflow_gate",
            "status": pretool_status,
            "path": str(hooks_target),
        },
        {
            "tool": "codex",
            "hook": "Stop_finish_gate",
            "status": stop_status,
            "path": str(hooks_target),
        },
        {
            "tool": "codex",
            "hook": "UserPromptSubmit_mailbox_delivery",
            "status": mailbox_status,
            "path": str(hooks_target),
        },
        {
            "tool": "codex",
            "hook": "permissions.MoruWorkspace",
            "status": permissions_status,
            "path": str(config_target),
        },
        {
            "tool": "codex",
            "hook": "statusLine",
            "status": status_line_status,
            "path": str(config_target),
        },
        {
            "tool": "codex",
            "hook": "approvalsReviewer",
            "status": reviewer_status,
            "path": str(config_target),
        },
    ]


def configure_external_project(
    project_path: Path,
    scripts_dir: Path,
    dry_run: bool,
    *,
    spill_available: bool = True,
    preview_markers: dict[str, bool] | None = None,
    preview_scripts: list[list[str]] | None = None,
) -> list[dict]:
    """Install Moru Core + project-type-specific permissions for an external project.

    Combines portable project-level worktree and verification entries with entries
    detected from the project's build toolchain (Swift,
    Node.js, Gradle, Rust, Go, Python) so that any parameter combination is
    covered after a single install run.
    """
    target = project_path / ".claude" / "settings.json"
    entries = claude_project_permission_entries(scripts_dir, spill_available=spill_available)
    if dry_run and preview_markers is not None:
        entries += detect_project_permissions(project_path, preview_markers=preview_markers,
                                              preview_scripts=preview_scripts)
    else:
        entries += detect_project_permissions(project_path)
    status = merge_permissions_allow(
        target,
        entries,
        dry_run,
        cleanup_entries=claude_legacy_permission_entries(scripts_dir),
    )
    hook_label = f"permissions.project.{project_path.name}"
    exclude_status = ensure_local_claude_excluded(project_path, dry_run)
    return [
        {"tool": "claude", "hook": hook_label, "status": status, "path": str(target)},
        {
            "tool": "git",
            "hook": f"exclude.claude.{project_path.name}",
            "status": exclude_status,
            "path": str(project_path / ".git" / "info" / "exclude"),
        },
    ]


def ensure_local_claude_excluded(project_path: Path, dry_run: bool) -> str:
    """Keep generated project Claude permissions local unless already tracked."""
    git_dir = project_path / ".git"
    if not git_dir.is_dir():
        return "ok"
    if _git_path_matches(project_path, ["ls-files", "--error-unmatch", ".claude/settings.json"]):
        return "ok"
    if _git_path_matches(project_path, ["check-ignore", "-q", ".claude/settings.json"]):
        return "ok"

    exclude = git_dir / "info" / "exclude"
    text = exclude.read_text() if exclude.exists() else ""
    lines = text.splitlines()
    if ".claude/" in lines or ".claude/settings.json" in lines:
        return "ok"
    if dry_run:
        return "missing"

    exclude.parent.mkdir(parents=True, exist_ok=True)
    if text and not text.endswith("\n"):
        text += "\n"
    exclude.write_text(text + ".claude/\n")
    return "installed"


def _git_path_matches(project_path: Path, args: list[str]) -> bool:
    result = run_git(
        ["git", "-C", str(project_path), *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def _find_github_projects() -> list[Path]:
    if not DEFAULT_GITHUB_DIR.exists():
        return []
    return sorted(
        p for p in DEFAULT_GITHUB_DIR.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )
