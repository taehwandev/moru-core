"""Shared stale-state recovery and retention implementation.

Owner: the unattended maintenance pass over every Moru-managed checkout.
Allowed imports: the run registry, retention, run-evidence, directory reads, scheduler and
project-search modules; nothing from the workflow route.
Callers/tests: ``agent-os-maintenance.py`` (the LaunchAgent entry point);
coverage lives in ``tests/test_runs_prune.py`` and
``tests/test_agent_os_maintenance_projects.py``.
Verification: run ``agent-os-maintenance.py --all-projects --dry-run`` and
compare its per-project counts with the run directories it names.

Retention used to run for the Moru checkout alone, while every other project
that ran Moru lifecycles kept its unfinished runs and evidence forever. The pass
now visits every managed checkout, and each one gets exactly the same rules.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

from agent_project_search import (
    default_search_roots,
    env_search_roots,
    load_registry,
    registry_search_roots,
)
from agent_retention import prune_runtime_state
from agent_run_evidence import DEFAULT_ORPHAN_AFTER_SECONDS, prune_run_evidence
from agent_run_registry import (
    recover_stale_runs,
    retention_protected_run_ids,
    settle_expired_runs,
)
from agent_scheduler import recover_stale_tasks, retry_task
from agent_skill_feedback import record_skill_curation
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths

DEFAULT_RETENTION_SECONDS = 30 * 24 * 60 * 60
# macOS asks the user before a background process reads these folders. A daily
# LaunchAgent must never raise that prompt by scanning them; a project that
# lives in one is included only when the global projects.json names it.
PRIVACY_PROTECTED_HOME_FOLDERS = frozenset({"Desktop", "Documents", "Downloads"})
SKIPPED_SCAN_NAMES = frozenset({"node_modules", "build", "dist", "target"})
_MAINTENANCE_CLI_FLAGS = (
    "--help", "--project", "--all-projects", "--projects-registry", "--dry-run",
    "--stale-after-seconds", "--retention-seconds", "--orphan-after-seconds", "--max-records",
)
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_maintenance_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def validate_maintenance_cli_args(
    argv: list[str], *, default_project: str | None = None,
) -> dict[str, Any]:
    """Fail-closed CLI argument classification mirroring argparse for agent-os-maintenance."""
    def _res(status: str, *, project: str | None = None, all_projects: bool = False,
             projects_registry: str | None = None, dry_run: bool = False,
             stale_after_seconds: int = 3600, retention_seconds: int = DEFAULT_RETENTION_SECONDS,
             orphan_after_seconds: int = DEFAULT_ORPHAN_AFTER_SECONDS, max_records: int = 100,
             exit_code: int = 0, error_kind: str | None = None, error_detail: str | None = None) -> dict[str, Any]:
        return {
            "status": status, "project": project, "all_projects": all_projects,
            "projects_registry": projects_registry, "dry_run": dry_run,
            "stale_after_seconds": stale_after_seconds, "retention_seconds": retention_seconds,
            "orphan_after_seconds": orphan_after_seconds, "max_records": max_records,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref() -> dict[str, Any]:
        project = default_project
        all_projects = dry_run = False
        projects_registry = None
        stale_after, retention, orphan_after, max_records = 3600, DEFAULT_RETENTION_SECONDS, DEFAULT_ORPHAN_AFTER_SECONDS, 100
        extras: list[str] = []
        after_dd, idx = False, 0
        while idx < len(argv):
            tok = argv[idx]
            idx += 1
            if after_dd or tok == "--":
                after_dd = True
                extras.append(tok)
                continue
            if tok == "-h":
                return _res("help")
            if tok.startswith("-h"):
                return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            name, sep, inline = tok.partition("=")
            matches = ([name] if name in _MAINTENANCE_CLI_FLAGS
                       else [f for f in _MAINTENANCE_CLI_FLAGS if len(name) >= 3 and f.startswith(name)])
            if len(matches) > 1:
                return _res("error", exit_code=2, error_kind="ambiguous_option", error_detail=name)
            if not matches:
                extras.append(tok)
                continue
            flag = matches[0]
            if flag == "--help":
                return (_res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                        if sep else _res("help"))
            if flag in ("--all-projects", "--dry-run"):
                if sep:
                    return _res("error", exit_code=2, error_kind="ignored_argument", error_detail=flag)
                if flag == "--all-projects":
                    all_projects = True
                else:
                    dry_run = True
                continue
            if sep:
                val = inline
            elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
                val = argv[idx]
                idx += 1
            else:
                return _res("error", exit_code=2, error_kind="expected_argument", error_detail=flag)
            if flag == "--project":
                project = val
            elif flag == "--projects-registry":
                projects_registry = val
            else:
                try:
                    parsed = int(val.strip())
                except ValueError:
                    return _res("error", exit_code=2, error_kind="invalid_int", error_detail=val)
                if flag == "--stale-after-seconds":
                    stale_after = parsed
                elif flag == "--retention-seconds":
                    retention = parsed
                elif flag == "--orphan-after-seconds":
                    orphan_after = parsed
                elif flag == "--max-records":
                    max_records = parsed
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        return _res("ok", project=project, all_projects=all_projects, projects_registry=projects_registry,
                    dry_run=dry_run, stale_after_seconds=stale_after, retention_seconds=retention,
                    orphan_after_seconds=orphan_after, max_records=max_records)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_maintenance_policy("maintenance-cli-validate", {
        "argv": list(argv), "default_project": default_project,
    }, fallback)


def evaluate_maintenance_retention_options(
    *, stale_after_seconds: int = 3600, retention_seconds: int = DEFAULT_RETENTION_SECONDS,
    orphan_after_seconds: int = DEFAULT_ORPHAN_AFTER_SECONDS, max_records: int = 100,
    dry_run: bool = False, all_projects: bool = False, curate_skills: bool = True,
) -> dict[str, Any]:
    """Fail-closed retention option bounds and skill-curation scope classification."""
    reasons: list[str] = []
    if stale_after_seconds < 0:
        reasons.append("negative_stale_after")
    if retention_seconds < 0:
        reasons.append("negative_retention")
    if orphan_after_seconds < 0:
        reasons.append("negative_orphan_after")
    if max_records < 0:
        reasons.append("negative_max_records")
    scope = ("none" if dry_run else "batch_once" if all_projects
             else "per_project" if curate_skills else "disabled")
    fallback = {
        "valid": not reasons, "reasons": reasons, "skill_curation_scope": scope,
        "evidence_orphan_within_retention": orphan_after_seconds <= retention_seconds,
        "mode_label": "dry run, nothing changed" if dry_run else "applied",
    }
    return _exact_maintenance_policy("maintenance-retention-options", {
        "stale_after_seconds": stale_after_seconds, "retention_seconds": retention_seconds,
        "orphan_after_seconds": orphan_after_seconds, "max_records": max_records,
        "dry_run": bool(dry_run), "all_projects": bool(all_projects), "curate_skills": bool(curate_skills),
    }, fallback)


def plan_maintenance_checkout_sweep(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Fail-closed privacy, scan-name, state-presence, and deduplication admission."""
    seen: set[str] = set()
    admitted: list[str] = []
    skipped: list[dict[str, str]] = []
    for row in entries:
        path, name = str(row.get("path", "")), str(row.get("name", ""))
        is_dir, is_default = bool(row.get("is_dir")), bool(row.get("is_default_root"))
        is_explicit, is_worktree = bool(row.get("is_explicit_candidate")), bool(row.get("is_worktree"))
        has_state, has_reg, has_runs = bool(row.get("has_state_dir")), bool(row.get("has_run_registry")), bool(row.get("has_runs_dir"))
        if not path or "\0" in path:
            reason = "invalid_path"
        elif is_default and not is_explicit and name in PRIVACY_PROTECTED_HOME_FOLDERS:
            reason = "privacy_protected_home_folder"
        elif not is_explicit and not is_worktree and (name.startswith(".") or name in SKIPPED_SCAN_NAMES):
            reason = "excluded_scan_name"
        elif not is_dir or not has_state:
            reason = "missing_moru_state"
        elif not is_explicit and not is_worktree and not has_reg and not has_runs:
            reason = "no_run_state"
        elif path in seen:
            reason = "duplicate_checkout"
        else:
            seen.add(path)
            admitted.append(path)
            continue
        skipped.append({"path": path, "reason": reason})
    fallback = {
        "admitted": admitted, "skipped": skipped,
        "admitted_count": len(admitted), "skipped_count": len(skipped),
    }
    return _exact_maintenance_policy("maintenance-checkout-sweep-admit", {"entries": list(entries)}, fallback)


def summarize_maintenance_batch(projects: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    """Fail-closed batch rollup totals and exit-code projection."""
    removal_key = "removable" if dry_run else "removed"
    failed = total_settled = total_pruned = total_evidence = total_bytes = 0
    for result in projects.values():
        if "error" in result:
            failed += 1
            continue
        pruned = result.get("pruned") or {}
        evidence = result.get("pruned_run_evidence") or {}
        total_settled += int(result.get("settled_runs") or 0)
        total_pruned += int(pruned.get("runs") or 0)
        total_evidence += int(evidence.get(removal_key) or 0)
        total_bytes += int(evidence.get("removable_bytes") or 0)
    fallback = {
        "checkout_count": len(projects), "succeeded_count": len(projects) - failed,
        "failed_count": failed, "total_settled_runs": total_settled,
        "total_pruned_runs": total_pruned, "total_evidence_count": total_evidence,
        "total_removable_bytes": total_bytes, "exit_code": 1 if failed else 0,
        "status": "failed" if failed else "ok",
    }
    return _exact_maintenance_policy("maintenance-batch-summary", {
        "dry_run": bool(dry_run), "projects": projects,
    }, fallback)


def _build_pass_summary(
    *,
    dry_run: bool,
    recovered_runs: int,
    recovered_tasks: int,
    requeued_tasks: int,
    settled_runs: int,
    include_skill_curation: bool,
    skill_curation: dict[str, Any] | None,
    pruned: dict[str, Any],
    pruned_run_evidence: dict[str, Any],
) -> dict[str, Any]:
    if dry_run:
        expected: dict[str, Any] = {
            "dry_run": True,
            "settled_runs": settled_runs,
            "pruned": pruned,
            "pruned_run_evidence": pruned_run_evidence,
        }
    else:
        expected = {
            "recovered_runs": recovered_runs,
            "recovered_tasks": recovered_tasks,
            "requeued_tasks": requeued_tasks,
        }
        if include_skill_curation:
            expected["skill_curation"] = skill_curation
        expected["settled_runs"] = settled_runs
        expected["pruned"] = pruned
        expected["pruned_run_evidence"] = pruned_run_evidence
    reply = NativeProbe.request("--completion-probe", "watchdog-cycle-summary", {
        "kind": "pass_summary",
        "dry_run": dry_run,
        "recovered_runs": recovered_runs,
        "recovered_tasks": recovered_tasks,
        "requeued_tasks": requeued_tasks,
        "settled_runs": settled_runs,
        "include_skill_curation": include_skill_curation,
        "skill_curation": skill_curation if include_skill_curation else None,
        "pruned": pruned,
        "pruned_run_evidence": pruned_run_evidence,
    })
    if (
        isinstance(reply, dict)
        and set(reply) == {"summary", "health"}
        and reply["health"] in {"healthy", "recovered", "degraded"}
        and reply["summary"] == expected
    ):
        return reply["summary"]
    return expected


def run_maintenance(
    project: Path,
    *,
    stale_after_seconds: int = 3600,
    retention_seconds: int = DEFAULT_RETENTION_SECONDS,
    max_records: int = 100,
    orphan_after_seconds: int = DEFAULT_ORPHAN_AFTER_SECONDS,
    dry_run: bool = False,
    curate_skills: bool = True,
) -> dict[str, Any]:
    """Maintain one checkout; with ``dry_run`` report counts and change nothing."""

    if dry_run:
        settled = settle_expired_runs(
            project, retention_seconds=retention_seconds, apply=False
        )
        protected = retention_protected_run_ids(project)
        return _build_pass_summary(
            dry_run=True,
            recovered_runs=0,
            recovered_tasks=0,
            requeued_tasks=0,
            settled_runs=len(settled),
            include_skill_curation=False,
            skill_curation=None,
            pruned=prune_runtime_state(
                project,
                retention_seconds=retention_seconds,
                max_records=max_records,
                apply=False,
                assume_settled=settled,
                protected_runs=protected,
            ),
            pruned_run_evidence=prune_run_evidence(
                project,
                abandoned_after_seconds=retention_seconds,
                orphan_after_seconds=orphan_after_seconds,
                protected=protected,
                apply=False,
            ),
        )

    recovered_runs = recover_stale_runs(project, stale_after_seconds=stale_after_seconds)
    recovered_tasks = recover_stale_tasks(project, stale_after_seconds=stale_after_seconds)
    requeued = [retry_task(project, str(task["task_id"])) for task in recovered_tasks]
    skill_curation = None
    if curate_skills:
        skill_curation, _details = record_skill_curation()
    # Settled before the registry is pruned, so a run abandoned for the window
    # leaves the registry in this pass rather than lingering as `failed`, which
    # resume would keep listing as work to take up.
    settled_runs = len(
        settle_expired_runs(project, retention_seconds=retention_seconds)
    )
    # Decided once, before anything is pruned: a record pruned below would
    # otherwise take the evidence that its owner is still live with it.
    protected = retention_protected_run_ids(project)
    pruned = prune_runtime_state(
        project,
        retention_seconds=retention_seconds,
        max_records=max_records,
        protected_runs=protected,
    )
    # Pruned after the registry, on the same window, so the directory of a
    # record removed above is recognised as an orphan rather than a live run.
    pruned_run_evidence = prune_run_evidence(
        project,
        abandoned_after_seconds=retention_seconds,
        orphan_after_seconds=orphan_after_seconds,
        protected=protected,
    )
    return _build_pass_summary(
        dry_run=False,
        recovered_runs=len(recovered_runs),
        recovered_tasks=len(recovered_tasks),
        requeued_tasks=sum(task is not None for task in requeued),
        settled_runs=settled_runs,
        include_skill_curation=curate_skills,
        skill_curation=skill_curation,
        pruned=pruned,
        pruned_run_evidence=pruned_run_evidence,
    )


def _select_managed_roots(
    moru_root: Path,
    registry: dict[str, Any],
    search_roots: Iterable[Path] | None,
) -> tuple[list[Path], list[Path]]:
    registry_projects: list[Path] = []
    for item in registry.get("projects") or []:
        root = item.get("root") if isinstance(item, dict) else item
        if isinstance(root, str) and root:
            registry_projects.append(Path(root).expanduser())
    expected_candidates: list[Path] = [moru_root, *registry_projects]
    explicit_list = list(search_roots) if search_roots is not None else None
    reg_roots = [] if explicit_list is not None else list(registry_search_roots(registry))
    env_roots = [] if explicit_list is not None else list(env_search_roots())
    default_roots = [] if explicit_list is not None else list(default_search_roots())
    expected_roots = (
        explicit_list
        if explicit_list is not None
        else [
            *reg_roots,
            *env_roots,
            *(root for root in default_roots if root.name not in PRIVACY_PROTECTED_HOME_FOLDERS),
        ]
    )
    reply = NativeProbe.request("--completion-probe", "watchdog-maintenance-roots", {
        "moru_root": str(moru_root),
        "registry_projects": [str(path) for path in registry_projects],
        "explicit_search_roots": [str(path) for path in explicit_list] if explicit_list is not None else None,
        "registry_search_roots": [str(path) for path in reg_roots],
        "env_search_roots": [str(path) for path in env_roots],
        "default_search_roots": [{"path": str(path), "name": path.name} for path in default_roots],
    })
    if (
        isinstance(reply, dict)
        and set(reply) == {"candidates", "search_roots"}
        and reply["candidates"] == [str(path) for path in expected_candidates]
        and reply["search_roots"] == [str(path) for path in expected_roots]
    ):
        return [Path(p) for p in reply["candidates"]], [Path(p) for p in reply["search_roots"]]
    return expected_candidates, expected_roots


def managed_projects(
    moru_root: Path,
    *,
    projects_registry: Path | None = None,
    search_roots: Iterable[Path] | None = None,
) -> list[Path]:
    """Every checkout a maintenance pass visits, each named once.

    The shared root, every project ``projects.json`` names, and every directory
    at or directly under a search root that already holds run state. Then
    the linked worktrees under each selected state directory's ``worktrees``;
    each keeps its own registry and evidence. Missing state is skipped.
    """

    registry = load_registry(projects_registry)
    candidates, roots = _select_managed_roots(moru_root, registry, search_roots)
    if NativeProbe.available():
        native = NativeProbe.request("--completion-probe", "maintenance-projects", {
            "candidates": [str(path) for path in candidates],
            "search_roots": [str(path) for path in roots],
        })
        if native is not None and set(native) == {"checkouts"}:
            checkouts = native["checkouts"]
            if (type(checkouts) is list
                    and all(type(path) is str and Path(path).is_absolute() and "\0" not in path
                            for path in checkouts)
                    and len(checkouts) == len(set(checkouts))):
                return [Path(path) for path in checkouts]
    return _managed_projects_reference(candidates, roots)


def _managed_projects_reference(candidates: list[Path], roots: list[Path]) -> list[Path]:
    for root in roots:
        candidates.extend(_projects_under(root))

    checkouts: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        for checkout in [candidate, *_linked_worktrees(candidate)]:
            try:
                resolved = checkout.resolve()
            except OSError:
                continue
            # A checkout that never ran a Moru lifecycle has nothing to maintain,
            # and visiting it would create lock files in it.
            if resolved in seen or not project_state_dir_target(resolved).is_dir():
                continue
            seen.add(resolved)
            checkouts.append(resolved)
    return checkouts


def run_all_maintenance(
    moru_root: Path,
    *,
    projects_registry: Path | None = None,
    search_roots: Iterable[Path] | None = None,
    dry_run: bool = False,
    **options: Any,
) -> dict[str, Any]:
    """Maintain every managed checkout; one failing checkout stops no other."""

    results: dict[str, Any] = {}
    for checkout in managed_projects(
        moru_root, projects_registry=projects_registry, search_roots=search_roots
    ):
        try:
            results[str(checkout)] = run_maintenance(
                checkout, dry_run=dry_run, curate_skills=False, **options
            )
        except (OSError, RuntimeError, ValueError) as error:
            results[str(checkout)] = {"error": type(error).__name__}
    summary: dict[str, Any] = {"dry_run": dry_run, "projects": results}
    if not dry_run:
        # Global state, curated once per pass rather than once per checkout.
        summary["skill_curation"], _details = record_skill_curation()
    return summary


def format_project_line(checkout: str, result: dict[str, Any]) -> str:
    """One report line of counts for a checkout."""

    if "error" in result:
        return f"{checkout}: error={result['error']}"
    evidence = result.get("pruned_run_evidence") or {}
    pruned = result.get("pruned") or {}
    verb = "removable" if result.get("dry_run") else "removed"
    removed = evidence.get("removable", 0) if result.get("dry_run") else evidence.get("removed", 0)
    return (
        f"{checkout}: settle_runs={result.get('settled_runs', 0)}"
        f" registry_prune={pruned.get('runs', 0)}"
        f" run_dirs {verb}={removed}"
        f" (finished={evidence.get('finished', 0)}"
        f" unfinished={evidence.get('unfinished', 0)}"
        f" abandoned={evidence.get('abandoned', 0)}"
        f" orphaned={evidence.get('orphaned', 0)}"
        f" unclassified={evidence.get('unclassified', 0)})"
        f" bytes={evidence.get('removable_bytes', 0)}"
    )


def format_batch_report(projects: dict[str, Any], *, dry_run: bool, failed: int) -> list[str]:
    """Render grouped maintenance results, with Python as the offline fallback."""

    if projects and len(projects) <= 1024 and NativeProbe.available():
        removal_key = "removable" if dry_run else "removed"
        rows = []
        for checkout, result in projects.items():
            if type(checkout) is not str:
                break
            if "error" in result:
                if type(result["error"]) is not str:
                    break
                rows.append({"checkout": checkout, "error": result["error"]})
                continue
            evidence = result.get("pruned_run_evidence") or {}
            pruned = result.get("pruned") or {}
            recorded_dry_run = result.get("dry_run")
            if (dry_run and recorded_dry_run is not True) or (not dry_run and recorded_dry_run):
                break
            counts = {
                "settled": result.get("settled_runs", 0),
                "pruned": pruned.get("runs", 0),
                removal_key: evidence.get(removal_key, 0),
                **{key: evidence.get(key, 0) for key in (
                    "finished", "unfinished", "abandoned", "orphaned",
                    "unclassified", "removable_bytes",
                )},
            }
            if any(type(count) is not int or not 0 <= count < 2**64 for count in counts.values()):
                break
            rows.append({"checkout": checkout, **counts})
        else:
            payload = {"rows": rows, "errors": failed}
            if not dry_run:
                payload["applied"] = True
            try:
                bounded = len(json.dumps(payload, ensure_ascii=False).encode()) <= 400_000
            except UnicodeError:
                bounded = False
            if bounded:
                reply = NativeProbe.request("--completion-probe", "maintenance-report", payload)
                if type(reply) is dict and set(reply) == {"lines"}:
                    lines = reply["lines"]
                    if type(lines) is list and len(lines) == len(rows) + 1 and all(
                        type(line) is str for line in lines
                    ):
                        return lines

    mode = "dry run, nothing changed" if dry_run else "applied"
    return [
        *(format_project_line(checkout, result) for checkout, result in projects.items()),
        f"checkouts: {len(projects)} errors: {failed} ({mode})",
    ]


def _has_run_state(path: Path) -> bool:
    state = project_state_dir_target(path)
    return (state / "run-registry.json").is_file() or (state / "runs").is_dir()


def _scan_child_indexes(names: list[str]) -> list[int]:
    indexes = [i for i, name in enumerate(names)
               if not name.startswith(".") and name not in SKIPPED_SCAN_NAMES]
    if not names or len(names) > 4096:
        return indexes
    try:
        return _exact_maintenance_policy(
            "maintenance-scan-children", {"names": names}, {"indexes": indexes},
        )["indexes"]
    except (OSError, ValueError, RuntimeError):
        return indexes


def _projects_under(root: Path) -> list[Path]:
    """The root itself and its direct children that hold Moru run state."""

    found: list[Path] = []
    try:
        if not root.is_dir():
            return found
        if _has_run_state(root):
            found.append(root)
        children = ordered_paths(root)
    except OSError:
        return found
    for index in _scan_child_indexes([child.name for child in children]):
        child = children[index]
        try:
            if child.is_dir() and _has_run_state(child):
                found.append(child)
        except OSError:
            continue
    return found


def _linked_worktrees(project: Path) -> list[Path]:
    directory = project_state_dir_target(project) / "worktrees"
    try:
        return [path for path in ordered_paths(directory) if path.is_dir()]
    except OSError:
        return []
