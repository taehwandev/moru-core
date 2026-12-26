"""Review-hook execution for Moru Core."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_finish_gate_policy import validate_gate_evidence
from agent_continuation_mutation_state import no_mutation_evidence
from agent_execution_capsule_state import read_json_object
from agent_run_registry import registered_run
from agent_gate_evidence import (
    incomplete_gate_evidence_failures,
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
)
from agent_finish_final_checks import non_git_audit_note, record_successful_review_workflow_validation
from agent_inprocess import run_workflow_validate
from agent_review_boundary import (
    format_boundary_note_requirements,
    missing_boundary_note_fields,
    structure_evidence_template,
)
from agent_review_attestation import ReviewAttestation
from agent_review_reuse import ReviewReuse, inherit_publication_defaults
from agent_review_commit_range import create_commit_snapshot, resolve_commit_range_subject
from agent_review_doc_references import doc_reference_failures, documentation_paths
from agent_review_removals import removal_notice
from agent_review_structure import (
    REVIEW_ADDED_LINE_LIMIT,
    is_excluded_asset_or_build_script,
    structure_review,
)
from agent_review_structure_policy import classify_review_paths_batch
from agent_structure_rule_config import STRUCTURE_CODE_EXTENSIONS, load_structure_limits_config
from agent_repair_ledger import failure_signature, record_failure_checkpoints
from agent_required_doc_reuse import record_doc_takeaway
from agent_review_subjects import (  # noqa: F401
    REPO_HYGIENE_CONCERNS,
    SETTLED_RUN_STATES,
    clean_read_only_pathspec_review,
    clean_repo_hygiene_review,
    clean_restored_pathspec_review,
    clean_task_setup_pathspec_review,
    empty_review_scope_invocation_failure_details,
    explicit_existing_review_paths,
    invalid_review_subject_details,
    settled_review_run_invocation_failure_details,
    settled_review_run_state,
    unavailable_structure_review,
)
from agent_vibeguard_cache import cached_vibeguard, cached_vibeguard_path_support
from agent_workspace_policy import (
    is_git_status_review_only, non_git_writing_workspace_note, writing_diff_result,
)
from support.git_read_scope import invalidate_worktree_reads
from support.native_probe_transport import NativeProbe
from support.stage_timing import stage
from support.global_state import project_state_dir_target


CommandRunner = Callable[[list[str], Path], dict[str, Any]]
FinishWithResult = Callable[..., int]


BASE_DRIFT_CANDIDATE_REFS = ("origin/develop", "origin/main", "origin/master")
MORU_FRONTMATTER_ROOT_MARKERS = (
    "index.md",
    "scripts/workflow.py",
    "common/skills/agent-operating-skill/SKILL.md",
)

# Which review evidence the hook will demand, stated once so `start` can
# advertise it up front. The requirement was only discoverable by failing the
# review hook, which made the same `review_hook` missed-gate lesson recur; the
# route already determines the answer, so the answer belongs in the route
# summary. `record_review_input_evidence` enforces these and
# `test_review_evidence_advertisement.py` pins the two together.
ALWAYS_REQUIRED_REVIEW_EVIDENCE = (
    "--code-review-evidence",
    "--docs-freshness-evidence",
)
GATE_REQUIRED_REVIEW_EVIDENCE = {
    "boundary plan": "--boundary-plan-evidence",
    "side-effect audit": "--side-effect-audit-evidence",
}


def _native_hook_review(op: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", op, payload)
    return reply if type(reply) is dict else None


def required_review_evidence_flags(route_gates: list[str]) -> list[str]:
    """Return every review-hook evidence flag this route makes mandatory."""

    gates = set(route_gates)
    if len(route_gates) <= 4096 and all(isinstance(g, str) for g in route_gates):
        reply = _native_hook_review("hook-review-scope-rules", {"kind": "required_flags", "route_gates": list(route_gates)})
        if (reply is not None and set(reply) == {"flags"} and type(reply["flags"]) is list
                and all(type(item) is str for item in reply["flags"])
                and len(reply["flags"]) == len(set(reply["flags"]))
                and set(ALWAYS_REQUIRED_REVIEW_EVIDENCE).issubset(reply["flags"])
                and all((flag in reply["flags"]) == (gate in gates) for gate, flag in GATE_REQUIRED_REVIEW_EVIDENCE.items())):
            return reply["flags"]
    flags = list(ALWAYS_REQUIRED_REVIEW_EVIDENCE)
    flags.extend(
        flag for gate, flag in GATE_REQUIRED_REVIEW_EVIDENCE.items() if gate in gates
    )
    return flags


def _status_line_path(line: str) -> str:
    """Extract the destination path from a `git status --short` line or plain path."""
    text = line.strip()
    if len(line) >= 4 and line[2] == " ":
        text = line[3:].strip()
    if " -> " in text:
        text = text.split(" -> ", 1)[1].strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    return text


def _status_line_paths(lines: list[str]) -> list[str]:
    if lines and len(lines) <= 4096 and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-hook-scope-policy", {
            "mode": "status-paths",
            "lines": lines,
        })
        if (
            type(reply) is dict
            and set(reply) == {"paths"}
            and type(reply["paths"]) is list
            and len(reply["paths"]) == len(lines)
            and all(type(item) is str for item in reply["paths"])
        ):
            return reply["paths"]
    return [_status_line_path(line) for line in lines]


def _countable_changed_path_count(
    project: Path,
    status_lines: list[str],
    *,
    base_ref: str | None = None,
    head_ref: str | None = None,
    run_command: CommandRunner | None = None,
) -> tuple[int, int, int | None]:
    """Count changed paths excluding binary/3D assets, repo-opted-in Blender scripts, and non-code excludes."""
    cfg, _ = load_structure_limits_config(
        project, base_ref=base_ref, head_ref=head_ref, run_command=run_command
    )
    exclude_paths = cfg["exclude_paths"]
    exclude_blender = bool(cfg.get("exclude_blender_scripts", False))
    repo_max_paths = cfg["limits"].get("max_changed_paths")
    paths = _status_line_paths(status_lines)
    batch = classify_review_paths_batch(
        exclude_check_paths=paths, exclude_paths=exclude_paths,
        exclude_blender_scripts=exclude_blender,
    ) if paths and len(paths) <= 4096 else None
    excluded = 0
    for index, path in enumerate(paths):
        if not path:
            continue
        if batch is not None:
            if not batch["excluded"][index]:
                continue
            # A stale probe must never hide source files without a local opt-in.
            if Path(path).suffix.lower() not in STRUCTURE_CODE_EXTENSIONS:
                excluded += 1
                continue
        if is_excluded_asset_or_build_script(path, exclude_paths, exclude_blender_scripts=exclude_blender):
            excluded += 1
    countable = len(paths) - excluded
    return countable, excluded, repo_max_paths if isinstance(repo_max_paths, int) else None


def _review_working_tree(
    args: Any,
    checks: dict[str, Any],
    run_command: CommandRunner,
    git_status: Callable[[Path], tuple[dict[str, Any], list[str]]],
    review_subject: dict[str, Any],
    review_paths: list[str],
) -> dict[str, Any]:
    """Read the working tree as this review sees it.

    Lifted out of `review_hook` for the block limit this repository enforces on
    every change but its own. What it returns is what the scope decision and
    the checks below both read: the status before the review, and the four
    flags that each say an empty diff is acceptable for a different reason.
    """

    with stage("git_status"):
        full_status_before, full_status_before_lines = git_status(args.project)
    if is_git_status_review_only(args.project, full_status_before):
        full_status_before["review_only"] = True
        full_status_before["review_note"] = non_git_writing_workspace_note(args.project)
        full_status_before_lines = []
    checks["full_git_status_before"] = full_status_before
    if review_subject["kind"] == "commit-range":
        status_before = review_subject["path_discovery"]
        status_before_lines = list(review_subject["changed_paths"])
    elif not review_paths:
        status_before, status_before_lines = full_status_before, full_status_before_lines
    else:
        status_before, status_before_lines = git_status_for_review(
            args.project,
            run_command,
            git_status,
            review_paths,
        )
    if is_git_status_review_only(args.project, status_before):
        status_before["review_only"] = True
        status_before["review_note"] = non_git_writing_workspace_note(args.project)
        status_before_lines = []
    checks["git_status_before"] = status_before
    local_config_scope = review_subject["kind"] == "local-config"
    inherit_publication_defaults(args)
    base_ref = (
        str(review_subject.get("base_sha") or "HEAD")
        if review_subject["kind"] == "commit-range"
        else None
    )
    head_ref = (
        str(review_subject.get("head_sha") or "") or None
        if review_subject["kind"] == "commit-range"
        else None
    )
    countable_paths, excluded_paths, repo_max_paths = (
        (len(review_paths), 0, None)
        if local_config_scope
        else _countable_changed_path_count(
            args.project,
            status_before_lines,
            base_ref=base_ref,
            head_ref=head_ref,
            run_command=run_command,
        )
    )
    _apply_repo_max_paths_override(args, checks, repo_max_paths)
    checks["changed_path_count"] = (
        len(review_paths) if local_config_scope else len(status_before_lines)
    )
    checks["countable_changed_path_count"] = countable_paths
    checks["excluded_asset_path_count"] = excluded_paths
    checks["changed_path_limit"] = args.max_changed_paths
    clean_read_only_scope = clean_read_only_pathspec_review(args, review_subject, review_paths)
    clean_restored_scope = clean_restored_pathspec_review(args, review_subject, review_paths)
    clean_task_setup_scope = clean_task_setup_pathspec_review(args, review_subject, review_paths)
    clean_repo_hygiene_scope = clean_repo_hygiene_review(args, review_subject, review_paths)
    return {
        "status_before": status_before,
        "status_before_lines": status_before_lines,
        "full_status_before": full_status_before,
        "full_status_before_lines": full_status_before_lines,
        "local_config_scope": local_config_scope,
        "clean_read_only_scope": clean_read_only_scope,
        "clean_restored_scope": clean_restored_scope,
        "clean_task_setup_scope": clean_task_setup_scope,
        "clean_repo_hygiene_scope": clean_repo_hygiene_scope,
        "clean_integration_scope": bool(review_subject.get("integration_only")),
    }


def _review_may_start(
    args: Any,
    checks: dict[str, Any],
    prerequisite_failures: list[str],
    finish_with_result: FinishWithResult,
    on_invocation_error: Callable[[], None] | None,
) -> int | None:
    """Refuse a review that can attest nothing, before any work is done.

    Two conditions end the hook before it looks at a diff: a prerequisite that
    is not ready, and a run whose state is already settled.
    """

    if prerequisite_failures:
        if on_invocation_error is not None:
            on_invocation_error()
        prereq_details = review_prerequisite_failure_details(prerequisite_failures)
        prereq_details.extend(_review_remaining_gate_lines(args, include_structure_preview=True))
        return finish_with_result(
            "review",
            False,
            prereq_details,
            args.output,
            checks,
            args.repair_cycle,
            invocation_error=True,
        )

    settled_state = settled_review_run_state(args)
    if settled_state:
        checks["review_lifecycle"] = {
            "state": settled_state,
            "next_action": "fresh_start",
        }
        if on_invocation_error is not None:
            on_invocation_error()
        return finish_with_result(
            "review",
            False,
            settled_review_run_invocation_failure_details(settled_state),
            args.output,
            checks,
            args.repair_cycle,
            fresh_start_required=True,
        )
    return None


def _accepted_clean_scope(
    *,
    local_config_scope: bool,
    clean_integration_scope: bool,
    clean_repo_hygiene_scope: bool,
    clean_restored_scope: bool,
    clean_task_setup_scope: bool,
) -> tuple[str, str]:
    """Which clean-scope rule made an empty diff acceptable, and why.

    The first rule that applies wins; a read-only run is what remains.
    """

    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-hook-scope-policy", {
            "mode": "clean-scope",
            "local_config_scope": bool(local_config_scope),
            "clean_integration_scope": bool(clean_integration_scope),
            "clean_repo_hygiene_scope": bool(clean_repo_hygiene_scope),
            "clean_restored_scope": bool(clean_restored_scope),
            "clean_task_setup_scope": bool(clean_task_setup_scope),
        })
        if (
            type(reply) is dict
            and set(reply) == {"key", "reason"}
            and reply["key"] in {
                "local_config_scope", "integration_only_scope", "repo_hygiene_clean_scope",
                "clean_restoration_scope", "task_setup_clean_scope", "read_only_clean_scope",
            }
            and type(reply["reason"]) is str and reply["reason"]
        ):
            return reply["key"], reply["reason"]
    for applies, key, reason in (
        (
            local_config_scope,
            "local_config_scope",
            "explicit Git-ignored local agent configuration is bound by current file hashes",
        ),
        (
            clean_integration_scope,
            "integration_only_scope",
            "the range only merged another line, so it authored no change to review",
        ),
        (
            clean_repo_hygiene_scope,
            "repo_hygiene_clean_scope",
            "destructive branch/worktree cleanup was reviewed from a clean checkout",
        ),
        (
            clean_restored_scope,
            "clean_restoration_scope",
            "explicit preflight-dirty paths were restored to committed bytes",
        ),
        (
            clean_task_setup_scope,
            "task_setup_clean_scope",
            "task setup inspected its explicit workflow policy on a clean protected checkout",
        ),
    ):
        if applies:
            return key, reason
    return (
        "read_only_clean_scope",
        "read-only run inspected explicit existing pathspecs on a clean checkout",
    )


def _apply_repo_max_paths_override(args: Any, checks: dict[str, Any], repo_max_paths: int | None) -> None:
    small_cap, cur_max = bool(checks.get("small_change_path_cap")), getattr(args, "max_changed_paths", 25)
    if repo_max_paths is not None and type(cur_max) is int:
        reply = _native_hook_review("hook-review-scope-rules", {
            "kind": "budget_override", "route_command": "small-change" if small_cap else "",
            "max_changed_paths": cur_max, "repo_max_paths": repo_max_paths, "cached_limits": None,
            "current_limits": {"max_source_file_lines": 500, "max_function_lines": 120, "max_added_lines": 300},
            "structure_review_evidence": "", "cached_structure_evidence": "",
        })
        expected = repo_max_paths if (not small_cap and cur_max == 25) else (min(cur_max, 4) if small_cap else cur_max)
        if (reply is not None and set(reply) == {"max_changed_paths", "small_change_path_cap", "structure_review_evidence"}
                and reply["small_change_path_cap"] is small_cap and reply["max_changed_paths"] == expected):
            args.max_changed_paths = reply["max_changed_paths"]
            return
    if repo_max_paths is not None and not small_cap and cur_max == 25:
        args.max_changed_paths = repo_max_paths


def _try_native_scope_verdict(
    args: Any, checks: dict[str, Any], failures: list[str], finish_with_result: FinishWithResult,
    on_invocation_error: Callable[[], None] | None, *, run_command: CommandRunner,
    status_before: dict[str, Any], full_status_before: dict[str, Any], status_before_lines: list[str],
    review_scope: str, clean_flags: dict[str, bool],
) -> tuple[bool, int | None]:
    empty_expected = any(clean_flags.values())
    no_change_ok = review_scope == "no-change" and _verified_no_change_scope(args, full_status_before)
    counted, raw_scope = checks.get("countable_changed_path_count", len(status_before_lines)), str(getattr(args, "review_scope", "") or "")
    s_rc, f_rc = status_before.get("returncode"), full_status_before.get("returncode")
    if not (type(s_rc) is int and type(f_rc) is int and type(counted) is int and type(args.max_changed_paths) is int):
        return False, None
    reply = _native_hook_review("hook-review-scope-rules", {
        "kind": "scope_verdict", "review_scope": review_scope, "raw_review_scope": raw_scope,
        "no_change_verified": no_change_ok, "status_before_rc": s_rc,
        "status_before_review_only": bool(status_before.get("review_only")), "full_status_before_rc": f_rc,
        "full_status_before_review_only": bool(full_status_before.get("review_only")),
        "status_line_count": len(status_before_lines), "empty_scope_expected": empty_expected,
        "countable_changed_path_count": counted, "max_changed_paths": args.max_changed_paths,
        "small_change_path_cap": bool(checks.get("small_change_path_cap")),
    })
    verdict = reply.get("verdict") if reply is not None else None
    if type(verdict) is not str:
        return False, None
    def _refuse(details: list[str]) -> tuple[bool, int]:
        if on_invocation_error is not None:
            on_invocation_error()
        return True, finish_with_result("review", False, details, args.output, checks, args.repair_cycle, invocation_error=True)
    if review_scope == "no-change":
        if no_change_ok and verdict == "no_change_accepted":
            checks["no_change_scope"] = {"accepted": True, "reason": "unchanged HEAD and no run mutations"}
            return True, None
        if not no_change_ok and verdict == "no_change_refused" and type(reply.get("details")) is list and reply["details"]:
            return _refuse(reply["details"])
        return False, None
    if (s_rc != 0 and not status_before.get("review_only")) or (f_rc != 0 and not full_status_before.get("review_only")):
        if verdict == "git_status_failed" and reply.get("failure") == "git status failed":
            failures.append("git status failed")
            return True, None
        return False, None
    if raw_scope == "repo-hygiene" and status_before_lines:
        if verdict == "repo_hygiene_dirty" and type(reply.get("details")) is list and len(reply["details"]) == 5 and type(reply.get("scope_failure")) is str:
            checks["review_scope_failure"] = reply["scope_failure"]
            return _refuse(reply["details"])
        return False, None
    if not status_before_lines and not status_before.get("review_only"):
        if not empty_expected and verdict == "empty_scope":
            return _refuse(_empty_scope_details(args, run_command, review_scope, checks))
        if empty_expected and verdict == "clean_scope_accepted":
            key, reason = _accepted_clean_scope(
                local_config_scope=clean_flags["local_config"], clean_integration_scope=clean_flags["integration"],
                clean_repo_hygiene_scope=clean_flags["repo_hygiene"], clean_restored_scope=clean_flags["restored"],
                clean_task_setup_scope=clean_flags["task_setup"],
            )
            checks[key] = {"accepted": True, "reason": reason}
            return True, None
        return False, None
    if counted > args.max_changed_paths:
        if verdict == "over_budget" and type(reply.get("scope_failure")) is str and type(reply.get("details")) is list and len(reply["details"]) == 3:
            checks["review_scope_failure"] = reply["scope_failure"]
            return _refuse(reply["details"])
        return False, None
    return (True, None) if verdict == "ok" else (False, None)


def _review_scope_verdict(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
    finish_with_result: FinishWithResult,
    on_invocation_error: Callable[[], None] | None,
    *,
    run_command: CommandRunner,
    status_before: dict[str, Any],
    full_status_before: dict[str, Any],
    status_before_lines: list[str],
    review_scope: str,
    local_config_scope: bool,
    clean_read_only_scope: bool,
    clean_restored_scope: bool,
    clean_task_setup_scope: bool,
    clean_repo_hygiene_scope: bool,
    clean_integration_scope: bool = False,
) -> int | None:
    """Decide whether this scope can be reviewed at all.

    Answers with the finished result when the scope cannot be reviewed, and
    with `None` when it can, having appended anything found to `failures`.

    The four clean-scope flags arrive separately rather than as the one
    question they mostly answer, because the branch below also has to say
    *which* of them made an empty diff acceptable.
    """

    handled, native_result = _try_native_scope_verdict(
        args, checks, failures, finish_with_result, on_invocation_error,
        run_command=run_command, status_before=status_before, full_status_before=full_status_before,
        status_before_lines=status_before_lines, review_scope=review_scope,
        clean_flags={
            "local_config": local_config_scope, "read_only": clean_read_only_scope,
            "restored": clean_restored_scope, "task_setup": clean_task_setup_scope,
            "repo_hygiene": clean_repo_hygiene_scope, "integration": clean_integration_scope,
        },
    )
    if handled:
        return native_result
    an_empty_scope_is_expected = (
        clean_read_only_scope
        or clean_restored_scope
        or clean_task_setup_scope
        or clean_repo_hygiene_scope
        or clean_integration_scope
        or local_config_scope
    )
    if review_scope == "no-change":
        if _verified_no_change_scope(args, full_status_before):
            checks["no_change_scope"] = {"accepted": True, "reason": "unchanged HEAD and no run mutations"}
            return None
        if on_invocation_error is not None:
            on_invocation_error()
        return finish_with_result(
            "review", False,
            ["no-change review requires clean start and current Git status, unchanged HEAD, and no recorded mutations"],
            args.output, checks, args.repair_cycle, invocation_error=True,
        )
    if status_before["returncode"] != 0 and not status_before.get("review_only"):
        failures.append("git status failed")
    elif full_status_before["returncode"] != 0 and not full_status_before.get("review_only"):
        failures.append("git status failed")
    elif getattr(args, "review_scope", "") == "repo-hygiene" and status_before_lines:
        # A clean-state attestation must not adopt unrelated dirty source as
        # its review subject or demand a code repair outside the action scope.
        checks["review_scope_failure"] = "repo-hygiene requires a clean checkout"
        if on_invocation_error is not None:
            on_invocation_error()
        return finish_with_result(
            "review", False,
            ["review scope: repo-hygiene",
             "repo-hygiene requires a clean checkout; no source review was started",
             "For state-only cleanup use start --command cleanup and verify the exact post-state; "
             "for source changes use pathspec with the owned paths or an exact commit-range.",
             "Preserve unrelated changes; this refusal does not authorize cleaning the checkout.",
             "review did not start; no failed lifecycle checkpoint or repair-verify is required"],
            args.output, checks, args.repair_cycle, invocation_error=True,
        )
    elif (
        not status_before_lines
        and not status_before.get("review_only")
        and not an_empty_scope_is_expected
    ):
        details = _empty_scope_details(args, run_command, review_scope, checks)
        if on_invocation_error is not None:
            on_invocation_error()
        return finish_with_result(
            "review", False, details, args.output, checks, args.repair_cycle, invocation_error=True,
        )
    elif not status_before_lines and not status_before.get("review_only"):
        clean_scope_key, clean_scope_reason = _accepted_clean_scope(
            local_config_scope=local_config_scope,
            clean_integration_scope=clean_integration_scope,
            clean_repo_hygiene_scope=clean_repo_hygiene_scope,
            clean_restored_scope=clean_restored_scope,
            clean_task_setup_scope=clean_task_setup_scope,
        )
        checks[clean_scope_key] = {"accepted": True, "reason": clean_scope_reason}
        failures = []
    elif checks.get("countable_changed_path_count", len(status_before_lines)) > args.max_changed_paths:
        counted = checks.get("countable_changed_path_count", len(status_before_lines))
        scope_failure = (
            f"review scope has {counted} changed paths; "
            f"limit is {args.max_changed_paths}; split the change or run a smaller review scope"
        )
        checks["review_scope_failure"] = scope_failure
        if on_invocation_error is not None:
            on_invocation_error()
        return finish_with_result(
            "review", False,
            review_scope_invocation_failure_details(
                scope_failure, review_scope, counted,
                small_change_cap=bool(checks.get("small_change_path_cap")),
                limit=args.max_changed_paths,
            ),
            args.output, checks, args.repair_cycle, invocation_error=True,
        )
    return None


def _verified_no_change_scope(args: Any, status: dict[str, Any]) -> bool:
    if not args.evidence or review_pathspec(args) or status.get("returncode") != 0 or status.get("stdout", "").strip():
        return False
    run = registered_run(args.project, args.evidence)
    initial = read_json_object(args.evidence).get("git_status") or {}
    return bool(
        run and initial.get("returncode") == 0 and not initial.get("stdout", "").strip()
        and no_mutation_evidence(args.project, run["run_id"]) is True
    )


def _run_review_checks(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
    run_command: CommandRunner,
    git_status: Callable[[Path], tuple[dict[str, Any], list[str]]],
    vibeguard_command: Callable[[Path, Path], list[str]],
    parse_overall: Callable[[str], str],
    *,
    review_paths: list[str],
    review_subject: dict[str, Any],
    review_scope: str,
    status_before: dict[str, Any],
    status_before_lines: list[str],
    full_status_before_lines: list[str],
    local_config_scope: bool,
    reused_checks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run every check the review attests, appending to `failures`.

    Return the structure report for the verdict and record it in `checks`.
    """

    snapshot: Any | None = None
    source_project = args.project
    try:
        if review_subject["kind"] == "commit-range":
            snapshot, source_project, snapshot_check = create_commit_snapshot(
                args.project,
                review_subject["head_sha"],
                run_command,
            )
            checks["commit_snapshot"] = snapshot_check
        if reused_checks is not None:
            structure = reused_checks["structure_review"]
        else:
            with stage("review_structure"):
                structure = structure_review(
                    args.project, args.max_source_file_lines,
                    args.max_function_lines,
                    run_command,
                    _structure_review_paths(review_subject, review_paths),
                    max_added_lines=getattr(args, "max_added_lines", REVIEW_ADDED_LINE_LIMIT),
                    source_project=source_project,
                    review_commits=(
                        checks.get("initial_import_comparison")
                        or _structure_review_commits(review_subject)
                    ),
                )
    except (OSError, RuntimeError, ValueError) as error:
        failures.append(f"commit snapshot materialization failed: {error}")
        structure = unavailable_structure_review(str(error))
    checks["structure_review"] = structure
    failures.extend(f"structure review: {failure}" for failure in structure["failures"])
    failures.extend(
        structure_evidence_failures(structure, (args.structure_review_evidence or "").strip())
    )
    failures.extend(documentation_reference_failures(source_project, structure, run_command))

    record_review_diff_checks(
        args, checks, failures, run_command, review_paths, review_subject,
        status_before=status_before, local_config_scope=local_config_scope,
    )

    record_review_base_drift(
        args,
        run_command,
        structure,
        checks,
        failures,
        review_subject=review_subject,
    )
    if reused_checks is None:
        record_review_workflow_validation(args, checks, failures)
    else:
        checks["workflow_validate"] = reused_checks["workflow_validate"]
    record_review_vibeguard(
        args,
        run_command,
        vibeguard_command,
        parse_overall,
        [] if review_subject["kind"] in {"commit-range", "local-config"} else review_paths,
        checks,
        failures,
        audit_project=source_project,
    )
    if snapshot is not None:
        snapshot.cleanup()
    comparison = checks.get("initial_import_comparison")
    if comparison:
        try:
            stable = comparison == initial_import_comparison(args, run_command, review_paths)
        except ValueError:
            stable = False
        if not stable:
            failures.append("first-import staged tree changed during review")
    record_review_worktree_stability(
        args,
        run_command,
        git_status,
        review_paths,
        status_before_lines,
        full_status_before_lines,
        checks,
        failures,
        review_subject=review_subject,
    )
    return structure


def record_review_diff_checks(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
    run_command: CommandRunner,
    review_paths: list[str],
    review_subject: dict[str, Any],
    *,
    status_before: dict[str, Any],
    local_config_scope: bool,
) -> None:
    if local_config_scope:
        diff_check = local_config_diff_check(args.project, review_paths)
    elif status_before.get("review_only"):
        diff_check = {
            "command": ["git", "diff", "--check"],
            "cwd": str(args.project),
            "returncode": 0,
            "stdout": "",
            "stderr": "",
            "skipped": True,
            "review_note": non_git_writing_workspace_note(args.project),
        }
    else:
        command = diff_check_command(review_paths, review_subject)
        diff_check = writing_diff_result(args.project, run_command(command, args.project))
    checks["diff_check"] = diff_check
    if review_subject["kind"] == "working-tree" and not status_before.get("review_only"):
        comparison = checks.get("initial_import_comparison")
        base = [comparison[0]] if comparison else []
        staged = run_command(
            ["git", "diff", "--cached", "--check", *base, "--", *review_paths], args.project,
        )
        staged = writing_diff_result(args.project, staged)
        checks["staged_diff_check"] = staged
        if staged["returncode"] != 0:
            failures.append("git diff --cached --check failed")
    if diff_check["returncode"] != 0:
        failures.append("git diff --check failed")


def _review_verdict(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
    structure: dict[str, Any],
    review_scope: str,
    finish_with_result: FinishWithResult,
    on_invocation_error: Callable[[], None] | None,
    reuse: ReviewReuse | None = None,
) -> int:
    """Record the attestation and answer with it."""

    # A correctable invocation (a stale base, a missing evidence field) is not a
    # review finding: recording it as one would leave a failure in the ledger
    # that the agent cannot clear by fixing the diff.
    invocation_failure = review_input_invocation_failure(failures)
    attestation_invocation_failure = False
    if invocation_failure and on_invocation_error is not None:
        on_invocation_error()
    if not failures:
        evidence_path = (
            args.evidence
            if args.evidence
            else project_state_dir_target(args.project) / "preflight.json"
        )
        try:
            with stage("review_attestation"):
                scoped_review_paths = checks.get("review_paths") or getattr(args, "review_path", None)
                git_states = (
                    record_successful_review_workflow_validation(
                        args.project,
                        args.rules,
                        evidence_path,
                        checks["workflow_validate"],
                        checks["diff_check"],
                        review_scope,
                        review_paths=scoped_review_paths,
                    )
                    if scoped_review_paths and review_scope.startswith("pathspec:")
                    else record_successful_review_workflow_validation(
                        args.project,
                        args.rules,
                        evidence_path,
                        checks["workflow_validate"],
                        checks["diff_check"],
                        review_scope,
                    )
                )
                record_review_gate(args, checks, git_states)
                record_doc_takeaway(evidence_path, getattr(args, "doc_takeaway", "") or "")
                if reuse is not None and not checks.get("reported_findings"):
                    # Findings never become reusable proof for a later commit.
                    reuse.publish(checks)
        except OSError as error:
            failures.append(f"review attestation failed: {error}")
            attestation_invocation_failure = True
            if on_invocation_error is not None:
                on_invocation_error()
        except (RuntimeError, TypeError, ValueError) as error:
            failures.append(f"review attestation failed: {error}")
            record_review_failure(args, failures, checks)
    elif not invocation_failure:
        record_review_failure(args, failures, checks)

    invocation_failure = invocation_failure or attestation_invocation_failure
    details = (
        review_input_invocation_failure_details(failures, structure, review_scope)
        if invocation_failure
        else review_failure_details(failures, structure, review_scope)
        if failures
        else review_success_details(
            structure,
            review_scope,
            str((checks.get("vibeguard") or {}).get("overall") or ""),
            str(getattr(args, "allow_vibeguard_review", "") or "").strip(),
        )
    )
    if not failures:
        from agent_intake_context import IntakeContext
        details.extend(IntakeContext.review_note(args.project,
            args.evidence or project_state_dir_target(args.project) / "preflight.json"))
        details.extend(_review_remaining_gate_lines(args))
    if not failures and (note := (checks.get("vibeguard") or {}).get("review_note")):
        details.append(note)
    if not failures and checks.get("reported_findings"):
        details.append(
            "review outcome: findings recorded as this read-only review's result; "
            "finish closes it and reports them, with no repair cycle"
        )
    if not failures and (checks.get("review_checks") or {}).get("source_attestation"):
        details.append("structure and workflow checks reused from a matching review attestation; current diff, base, VibeGuard, and stability checked")
    return finish_with_result(
        "review",
        not failures,
        details,
        args.output,
        checks,
        args.repair_cycle,
        invocation_error=invocation_failure,
    )


def review_hook(
    args: Any,
    run_command: CommandRunner,
    git_status: Callable[[Path], tuple[dict[str, Any], list[str]]],
    vibeguard_command: Callable[[Path, Path], list[str]],
    parse_overall: Callable[[str], str],
    finish_with_result: FinishWithResult,
    on_invocation_error: Callable[[], None] | None = None,
) -> int:
    checks: dict[str, Any] = {}
    prerequisite_failures: list[str] = []
    record_review_prerequisite_readiness(args, checks, prerequisite_failures)
    opening = _review_may_start(
        args, checks, prerequisite_failures, finish_with_result, on_invocation_error
    )
    if opening is not None:
        return opening

    requested_review_paths = review_pathspec(args)
    try:
        comparison = initial_import_comparison(args, run_command, requested_review_paths)
        if comparison:
            checks["initial_import_comparison"] = comparison
        review_subject = resolve_review_subject(
            args,
            run_command,
            requested_review_paths,
        )
    except ValueError as error:
        if on_invocation_error is not None:
            on_invocation_error()
        return finish_with_result(
            "review",
            False,
            invalid_review_subject_details(str(error)),
            args.output,
            checks,
            args.repair_cycle,
            invocation_error=True,
        )

    review_paths = (
        list(review_subject["changed_paths"])
        if review_subject["kind"] == "commit-range"
        else requested_review_paths
    )
    review_scope = review_scope_label(args, review_paths, review_subject)
    checks["review_scope"] = review_scope
    checks["review_paths"] = review_paths
    checks["review_subject"] = review_subject_record(review_subject)
    tree = _review_working_tree(
        args, checks, run_command, git_status, review_subject, review_paths
    )
    status_before = tree["status_before"]
    status_before_lines = tree["status_before_lines"]
    full_status_before_lines = tree["full_status_before_lines"]
    local_config_scope = tree["local_config_scope"]
    failures: list[str] = []
    scope_result = _review_scope_verdict(
        args,
        checks,
        failures,
        finish_with_result,
        on_invocation_error,
        run_command=run_command,
        status_before=status_before,
        full_status_before=tree["full_status_before"],
        status_before_lines=status_before_lines,
        review_scope=review_scope,
        local_config_scope=local_config_scope,
        clean_read_only_scope=tree["clean_read_only_scope"],
        clean_restored_scope=tree["clean_restored_scope"],
        clean_task_setup_scope=tree["clean_task_setup_scope"],
        clean_repo_hygiene_scope=tree["clean_repo_hygiene_scope"],
        clean_integration_scope=tree["clean_integration_scope"],
    )
    if scope_result is not None:
        return scope_result

    record_review_input_evidence(args, checks, failures)

    reuse = ReviewReuse(args, review_paths, review_subject)
    reused_checks = None if comparison else reuse.load()
    structure = _run_review_checks(
        args,
        checks,
        failures,
        run_command,
        git_status,
        vibeguard_command,
        parse_overall,
        review_paths=review_paths,
        review_subject=review_subject,
        review_scope=review_scope,
        status_before=status_before,
        status_before_lines=status_before_lines,
        full_status_before_lines=full_status_before_lines,
        local_config_scope=local_config_scope,
        reused_checks=reused_checks,
    )
    # Validators and VibeGuard just ran; every later state read must see what
    # they left, not an answer from before them.
    invalidate_worktree_reads()
    if review_scope == "no-change" and not _verified_no_change_scope(args, git_status(args.project)[0]):
        failures.append("the no-change review subject changed while the review hook was running")
    reuse.complete(checks, failures)

    return _review_verdict(
        args,
        checks,
        failures,
        structure,
        review_scope,
        finish_with_result,
        on_invocation_error,
        reuse=reuse,
    )


def _evidence_path_failures(
    project: Path, supplied: tuple[tuple[str, str], ...]
) -> list[str]:
    """Refuse an evidence argument that names a file instead of holding the text.

    These arguments are recorded as written and never opened, so a path passes
    the non-empty check and puts a filename in the ledger where the account
    should be. The reviewer reading that ledger later has nothing. Whitespace
    is what separates the two cases: an account is prose, a path is one token.
    """

    failures: list[str] = []
    for flag, value in supplied:
        if not value or any(character.isspace() for character in value):
            continue
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = project / candidate
        if candidate.is_file():
            failures.append(
                f"{flag} takes the evidence itself, and {value} names a file. "
                "The hook records this argument as written without opening it, "
                "so whatever that file holds would never reach the ledger."
            )
    return failures


def record_review_input_evidence(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
) -> None:
    review_outcome = str(getattr(args, "review_outcome", "") or "").strip()
    review_evidence = (args.code_review_evidence or "").strip()
    docs_evidence = (args.docs_freshness_evidence or "").strip()
    structure_evidence = (args.structure_review_evidence or "").strip()
    boundary_evidence = (args.boundary_plan_evidence or "").strip()
    side_effect_evidence = (args.side_effect_audit_evidence or "").strip()
    route_gates = review_route_gates(args.project, args.evidence)
    checks.update(
        review_outcome=review_outcome,
        code_review_evidence=review_evidence,
        docs_freshness_evidence=docs_evidence,
        structure_review_evidence=structure_evidence,
        boundary_plan_evidence=boundary_evidence,
        side_effect_audit_evidence=side_effect_evidence,
        route_gates=route_gates,
    )
    read_only = review_outcome.lower() == "findings" and read_only_review_run(args.project, args.evidence)
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-hook-input-policy", {
            "mode": "input-evidence",
            "project": str(Path(args.project)),
            "review_outcome": review_outcome,
            "read_only_run": bool(read_only),
            "route_gates": route_gates,
            "code_review_evidence": review_evidence,
            "docs_freshness_evidence": docs_evidence,
            "structure_review_evidence": structure_evidence,
            "boundary_plan_evidence": boundary_evidence,
            "side_effect_audit_evidence": side_effect_evidence,
        })
        if (
            type(reply) is dict
            and set(reply) == {"reported_findings", "failures"}
            and type(reply["reported_findings"]) is bool
            and type(reply["failures"]) is list
            and all(type(item) is str and item for item in reply["failures"])
        ):
            if reply["reported_findings"]:
                checks["reported_findings"] = True
            failures.extend(reply["failures"])
            return
    if read_only:
        # The findings are this read-only review's product, not a defect in
        # work it owns: record them and close, with no repair cycle.
        checks["reported_findings"] = True
    else:
        failures.extend(review_outcome_failures(review_outcome))
    failures.extend(
        _evidence_path_failures(
            Path(args.project),
            (
                ("--code-review-evidence", review_evidence),
                ("--docs-freshness-evidence", docs_evidence),
                ("--structure-review-evidence", structure_evidence),
                ("--boundary-plan-evidence", boundary_evidence),
                ("--side-effect-audit-evidence", side_effect_evidence),
            ),
        )
    )
    if not review_evidence:
        failures.append("code review evidence is required")
    if not docs_evidence:
        failures.append("docs freshness evidence is required")
    if "boundary plan" in route_gates and not boundary_evidence:
        failures.append("boundary plan evidence is required for this route")
    if "side-effect audit" in route_gates and not side_effect_evidence:
        failures.append("side-effect audit evidence is required for this route")


def record_review_prerequisite_readiness(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
) -> None:
    evidence_path = args.evidence if args.evidence else project_state_dir_target(args.project) / "preflight.json"
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        failures.append("review preflight evidence is missing or invalid")
        return

    expected_rules = str(preflight.get("rules") or "").strip()
    if expected_rules and Path(expected_rules).expanduser().resolve() != args.rules.resolve():
        checks["review_rules_root"] = {
            "expected": expected_rules,
            "actual": str(args.rules),
        }
        failures.append(
            "review --rules must match the rules root recorded by start; "
            "rerun review with the preflight rules root"
        )
        return

    route = preflight.get("route") or {}
    if route.get("command") == "small-change":
        # These are route limits, not caller-overridable review preferences.
        args.max_changed_paths = min(args.max_changed_paths, 4)
        checks["small_change_path_cap"] = True
    route_gates = [gate for gate in route.get("gates") or [] if isinstance(gate, str)]
    if "review hook" not in route_gates:
        checks["review_prerequisite_gates"] = []
        return

    prerequisite_gates = route_gates[:route_gates.index("review hook")]
    gate_evidence, diagnostics = merge_gate_evidence_from_ledger(
        route=route,
        evidence_path=evidence_path,
    )
    if (getattr(args, "review_scope", "") == "no-change"
            and "tests" in prerequisite_gates
            and "tests" not in gate_evidence
            and not diagnostics.get("has_observed_test_attempt")
            and not any("tests" in (diagnostics.get(field) or {})
                        for field in ("failed_gates", "invalid_statuses", "missing_fields"))):
        from agent_hook_runtime import git_status

        if _verified_no_change_scope(args, git_status(args.project)[0]):
            prerequisite_gates.remove("tests")
    from agent_observed_tests import enforce_observed_test_execution

    enforce_observed_test_execution(
        route={"gates": prerequisite_gates}, project=args.project, evidence_path=evidence_path,
        gate_evidence=gate_evidence, gate_evidence_ledger=diagnostics, failures=failures,
    )
    missing_gates, scoped = _gate_diagnostics_for(diagnostics, prerequisite_gates, gate_evidence)
    checks["review_prerequisite_gates"] = prerequisite_gates
    checks["review_prerequisite_missing"] = missing_gates
    checks["review_prerequisite_ledger"] = diagnostics

    if missing_gates:
        failures.append(
            "review prerequisites are incomplete before review hook: " + ", ".join(missing_gates)
        )
    failures.extend(
        f"review prerequisites: {failure}"
        for failure in incomplete_gate_evidence_failures(scoped)
    )
    if not missing_gates:
        failures.extend(
            f"review prerequisites: {failure}"
            for failure in validate_gate_evidence(
                gate_evidence,
                prerequisite_gates,
                route=route,
            )
        )


def _gate_diagnostics_for(diagnostics, gates, evidence):
    """Keep ledger contents local and preserve both route and diagnostic order."""
    fields = ("invalid_statuses", "failed_gates", "missing_fields")
    groups = [list(diagnostics[key]) if isinstance(diagnostics.get(key), dict) else [] for key in fields]
    present = [bool(evidence.get(gate)) for gate in gates]
    reply = None
    if gates and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-hook-scope-policy", {
            "mode": "prerequisites", "gates": gates, "present": present, "groups": groups,
        })
    allowed = set(gates)
    missing = [gate for gate, found in zip(gates, present) if not found]
    selected = reply.get("selected") if type(reply) is dict and reply.get("missing") == missing else None
    if (type(selected) is not list or len(selected) != len(groups)
            or not all(_complete_indices(names, indices, allowed) for names, indices in zip(groups, selected))):
        selected = [[i for i, name in enumerate(names) if name in allowed] for names in groups]
    else:
        missing = reply["missing"]
    scoped = {key: {names[i]: diagnostics[key][names[i]] for i in indices}
              for key, names, indices in zip(fields, groups, selected)}
    return missing, scoped


def _complete_indices(names, indices, allowed):
    if type(indices) is not list or any(type(i) is not int for i in indices):
        return False
    return (indices == sorted(set(indices)) and len(indices) == len(allowed.intersection(names))
            and all(0 <= i < len(names) and names[i] in allowed for i in indices))


def record_review_workflow_validation(
    args: Any,
    checks: dict[str, Any],
    failures: list[str],
) -> None:
    validate_script = args.rules / "scripts" / "workflow.py"
    if not validate_script.exists():
        failures.append(f"workflow validate script missing at {validate_script}")
        return
    with stage("workflow_validate"):
        validate = run_workflow_validate(args.rules)
    checks["workflow_validate"] = validate
    if validate["returncode"] != 0:
        failures.append(workflow_validate_failure_detail(validate))


def record_review_vibeguard(
    args: Any,
    run_command: CommandRunner,
    vibeguard_command: Callable[[Path, Path], list[str]],
    parse_overall: Callable[[str], str],
    review_paths: list[str],
    checks: dict[str, Any],
    failures: list[str],
    audit_project: Path | None = None,
) -> None:
    selected_project = audit_project or args.project
    scoped_command = review_vibeguard_command(
        selected_project,
        args.rules,
        run_command,
        vibeguard_command,
        review_paths,
    )
    checks["vibeguard_pathspec"] = {
        "paths": review_paths,
        "path_option_supported": bool(getattr(scoped_command, "path_option_supported", False)),
    }
    with stage("vibeguard"):
        vibeguard = cached_vibeguard(
            project=selected_project,
            rules=args.rules,
            run_command=run_command,
            vibeguard_command=scoped_command,
            parse_overall=parse_overall,
        )
    checks["vibeguard"] = vibeguard
    if vibeguard["returncode"] != 0:
        failures.append("VibeGuard audit failed")
        return
    allow_reason = str(getattr(args, "allow_vibeguard_review", "") or "")
    if not allow_reason:
        allow_reason = non_git_audit_note(selected_project, args.rules, vibeguard, run_command)
        if allow_reason:
            vibeguard["review_note"] = allow_reason
    failure = vibeguard_review_failure(
        str(vibeguard["overall"]),
        selected_project,
        allow_reason,
    )
    if failure:
        failures.append(failure)


def vibeguard_review_failure(overall: str, project: Path, allow_reason: str) -> str:
    reply = _native_hook_review("hook-review-scope-rules", {
        "kind": "format_helpers", "subkind": "vibeguard_failure",
        "data": {"overall": overall, "allow_reason": allow_reason},
    })
    expected_ok = overall == "Ready" or bool(allow_reason.strip())
    if reply is not None and set(reply) == {"failure"} and type(reply["failure"]) is str and (reply["failure"] == "") == expected_ok:
        return reply["failure"]
    if overall == "Ready" or allow_reason.strip():
        return ""
    return f"VibeGuard overall is {overall}"


def _apply_worktree_stability_check(
    subject_kind: str, status_rc: int, status_ro: bool, full_rc: int, full_ro: bool,
    *, subject_changed: bool, paths_changed: bool, full_changed: bool, failures: list[str],
) -> bool:
    reply = _native_hook_review("hook-review-attestation-projection", {
        "kind": "worktree_stability", "subject_kind": subject_kind,
        "status_after_rc": status_rc, "status_after_review_only": status_ro,
        "full_status_after_rc": full_rc, "full_status_after_review_only": full_ro,
        "subject_changed": subject_changed, "paths_changed": paths_changed, "full_changed": full_changed,
    })
    if reply is None or set(reply) != {"failures"} or type(reply["failures"]) is not list or not all(type(x) is str and x for x in reply["failures"]):
        return False
    has_problem = (
        (full_rc != 0 or subject_changed or full_changed) if subject_kind == "local-config"
        else (full_rc != 0 or paths_changed or full_changed) if subject_kind == "commit-range"
        else ((status_rc != 0 and not status_ro) or (full_rc != 0 and not full_ro) or paths_changed or full_changed)
    )
    if bool(reply["failures"]) != has_problem:
        return False
    failures.extend(reply["failures"])
    return True


def record_review_worktree_stability(
    args: Any,
    run_command: CommandRunner,
    git_status: Callable[[Path], tuple[dict[str, Any], list[str]]],
    review_paths: list[str],
    status_before_lines: list[str],
    full_status_before_lines: list[str],
    checks: dict[str, Any],
    failures: list[str],
    review_subject: dict[str, Any] | None = None,
) -> None:
    if (review_subject or {}).get("kind") == "local-config":
        try:
            current = ReviewAttestation.local_config_subject(args.project, review_paths)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            failures.append(f"reviewed local config is no longer verifiable: {error}")
            current = {}
        checks["local_config_after"] = current
        full_status_after, full_status_after_lines = git_status(args.project)
        checks["git_status_after"] = full_status_after
        checks["full_git_status_after"] = full_status_after
        if _apply_worktree_stability_check(
            "local-config", full_status_after["returncode"], False, full_status_after["returncode"], False,
            subject_changed=current != review_subject, paths_changed=False,
            full_changed=full_status_after_lines != full_status_before_lines, failures=failures,
        ):
            return
        if full_status_after["returncode"] != 0:
            failures.append("git status failed")
        elif current != review_subject:
            failures.append("reviewed local config changed while the review hook was running")
        elif full_status_after_lines != full_status_before_lines:
            failures.append(
                "review hook changed files outside the local config scope; review hooks must stay read-only"
            )
        return

    if (review_subject or {}).get("kind") == "commit-range":
        current = resolve_commit_range_subject(
            args.project,
            str(review_subject["base_sha"]),
            str(review_subject["head_sha"]),
            run_command,
        )
        checks["commit_range_after"] = current["path_discovery"]
        checks["git_status_after"] = current["path_discovery"]
        full_status_after, full_status_after_lines = git_status(args.project)
        checks["full_git_status_after"] = full_status_after
        if _apply_worktree_stability_check(
            "commit-range", full_status_after["returncode"], False, full_status_after["returncode"], False,
            subject_changed=False, paths_changed=current["changed_paths"] != status_before_lines,
            full_changed=full_status_after_lines != full_status_before_lines, failures=failures,
        ):
            return
        if full_status_after["returncode"] != 0:
            failures.append("git status failed")
        elif current["changed_paths"] != status_before_lines:
            failures.append("reviewed commit range changed while the review hook was running")
        elif full_status_after_lines != full_status_before_lines:
            failures.append("review hook changed the worktree; review hooks must stay read-only")
        return

    if review_paths:
        status_after, status_after_lines = git_status_for_review(
            args.project, run_command, git_status, review_paths,
        )
        full_status_after, full_status_after_lines = git_status(args.project)
    else:
        status_after, status_after_lines = git_status(args.project)
        full_status_after, full_status_after_lines = status_after, status_after_lines
    if is_git_status_review_only(args.project, full_status_after):
        full_status_after["review_only"] = True
        full_status_after["review_note"] = non_git_writing_workspace_note(args.project)
        full_status_after_lines = []
    if is_git_status_review_only(args.project, status_after):
        status_after["review_only"] = True
        status_after["review_note"] = non_git_writing_workspace_note(args.project)
        status_after_lines = []
    checks["git_status_after"] = status_after
    checks["full_git_status_after"] = full_status_after
    if _apply_worktree_stability_check(
        "working-tree", status_after["returncode"], bool(status_after.get("review_only")),
        full_status_after["returncode"], bool(full_status_after.get("review_only")),
        subject_changed=False, paths_changed=status_after_lines != status_before_lines,
        full_changed=full_status_after_lines != full_status_before_lines, failures=failures,
    ):
        return
    if status_after["returncode"] != 0 and not status_after.get("review_only"):
        failures.append("git status failed")
    elif full_status_after["returncode"] != 0 and not full_status_after.get("review_only"):
        failures.append("git status failed")
    elif status_after_lines != status_before_lines:
        failures.append("review hook changed the worktree; review hooks must stay read-only")
    elif full_status_after_lines != full_status_before_lines:
        failures.append("review hook changed files outside the review pathspec; review hooks must stay read-only")


def _project_review_failure_fields(signature: str, checks: dict[str, Any] | None) -> dict[str, str]:
    stability = (checks or {}).get("review_snapshot_stability")
    known = {"scope", "paths", "files", "rules_sha256", "checker_sha256", "python", "limits"}
    if stability is None or isinstance(stability, dict):
        reply = _native_hook_review("hook-review-attestation-projection", {
            "kind": "failure_fields", "signature": signature, "review_snapshot_stability": stability,
        })
        if (reply is not None and set(reply) == {"fields"} and type(reply["fields"]) is dict
                and reply["fields"].get("failure_signature") == signature
                and set(reply["fields"]).issubset({"failure_signature", "review_snapshot_available", "review_snapshot_changed_fields"})
                and all(type(v) is str for v in reply["fields"].values())):
            changed_val = reply["fields"].get("review_snapshot_changed_fields", "")
            tokens = [t.strip() for t in changed_val.split(",") if t.strip()] if changed_val else []
            if all(t in known for t in tokens):
                return reply["fields"]
    fields = {"failure_signature": signature}
    if isinstance(stability, dict):
        available = stability.get("snapshot_available")
        if isinstance(available, bool):
            fields["review_snapshot_available"] = str(available).lower()
        changed = stability.get("changed_fields")
        if isinstance(changed, list):
            fields["review_snapshot_changed_fields"] = ", ".join(
                name for name in changed if isinstance(name, str) and name in known
            )
    return fields


def record_review_failure(args: Any, failures: list[str], checks: dict[str, Any] | None = None) -> None:
    evidence_path = args.evidence if args.evidence else project_state_dir_target(args.project) / "preflight.json"
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        signature = failure_signature(failures)
        fields = _project_review_failure_fields(signature, checks)
        record_gate_evidence(
            evidence_path=evidence_path,
            preflight=preflight,
            gate="review hook",
            evidence="review hook failed; repair is required before review evidence can be reused",
            fields=fields,
            status="FAIL",
            source="review",
        )
        record_failure_checkpoints(
            evidence_path=evidence_path,
            preflight=preflight,
            checkpoints=["review"],
            signature=signature,
            checkpoint_signatures={"review": signature},
        )
    except (OSError, ValueError):
        return


def workflow_validate_failure_detail(validate: dict[str, Any]) -> str:
    stderr_text = str(validate.get("stderr") or "")
    stdout_text = str(validate.get("stdout") or "")
    if NativeProbe.available() and len(stderr_text) + len(stdout_text) <= 256 * 1024:
        reply = NativeProbe.request("--completion-probe", "review-hook-verdict-details", {
            "mode": "workflow-validate-detail",
            "stderr": stderr_text,
            "stdout": stdout_text,
        })
        if (
            type(reply) is dict
            and set(reply) == {"detail"}
            and type(reply["detail"]) is str
            and reply["detail"].startswith("workflow validate failed")
        ):
            return reply["detail"]
    output = (stderr_text or stdout_text).strip()
    if not output:
        return "workflow validate failed without diagnostic output"
    compact = "; ".join(line.strip() for line in output.splitlines() if line.strip())
    return f"workflow validate failed: {compact[:800]}"


def record_review_gate(
    args: Any,
    checks: dict[str, Any],
    git_states: Any = None,
) -> None:
    """Attest the review, revalidating ``git_states`` when a caller just took them.

    The workflow-validation record written immediately before captures the same
    two trees; handing its states over lets the attestation check they are still
    current rather than fingerprinting both trees a second time.
    """

    evidence_path = args.evidence if args.evidence else project_state_dir_target(args.project) / "preflight.json"
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(
            "review attestation requires readable preflight evidence"
        ) from error
    attestation = ReviewAttestation.record(
        project=args.project,
        rules=args.rules,
        evidence_path=evidence_path,
        preflight=preflight,
        review_scope=str(checks.get("review_scope") or ""),
        review_paths=[str(path) for path in (checks.get("review_paths") or [])],
        changed_path_count=int(checks.get("changed_path_count") or 0),
        checks=checks,
        review_subject=dict(checks.get("review_subject") or {}),
        git_records=git_states,
    )
    evidence_text, gate_fields = _project_review_gate_record(attestation, checks)
    record_gate_evidence(
        evidence_path=evidence_path, preflight=preflight, gate="review hook",
        evidence=evidence_text, fields=gate_fields, status="SUCCESS", source="review",
    )


def _project_review_gate_record(attestation: dict[str, Any], checks: dict[str, Any]) -> tuple[str, dict[str, str]]:
    reported = bool(checks.get("reported_findings"))
    wf_rc = (checks.get("workflow_validate") or {}).get("returncode", "")
    vg_overall = (checks.get("vibeguard") or {}).get("overall", "")
    expected_fields = {
        **ReviewAttestation.ledger_fields(attestation),
        "workflow_validate": str(wf_rc), "vibeguard": str(vg_overall),
        **({"review_outcome": "findings"} if reported else {}),
    }
    if (type(wf_rc) is int or type(wf_rc) is str) and (type(vg_overall) is str or vg_overall is None):
        reply = _native_hook_review("hook-review-attestation-projection", {
            "kind": "gate_record", "attestation": attestation,
            "workflow_validate_rc": wf_rc, "vibeguard_overall": vg_overall, "reported_findings": reported,
        })
        if reply is not None and set(reply) == {"evidence", "fields"} and type(reply["evidence"]) is str and reply["evidence"] and reply["fields"] == expected_fields:
            return reply["evidence"], reply["fields"]
    evidence_text = (
        "read-only review hook completed with reported findings and left worktree unchanged"
        if reported else "review hook completed successfully and left worktree unchanged"
    )
    return evidence_text, expected_fields


STRUCTURE_EVIDENCE_FAILURES = (
    "structure review evidence is required: ",
    "structure boundary note evidence is required for ",
    "per-file addition limit was raised to ",
)


def structure_evidence_failures(structure: dict[str, Any], structure_evidence: str) -> list[str]:
    warnings = [str(w) for w in (structure.get("warnings") or [])]
    boundary_requirements = structure.get("boundary_note_requirements", [])
    max_added = structure.get("max_added_lines")
    if (
        NativeProbe.available()
        and len(warnings) <= 4096
        and len(boundary_requirements) <= 4096
        and len(structure_evidence) <= 256 * 1024
        and (max_added is None or type(max_added) is int)
    ):
        reply = NativeProbe.request("--completion-probe", "review-hook-input-policy", {
            "mode": "structure-evidence",
            "warnings": warnings,
            "max_added_lines": max_added,
            "boundary_note_requirements": boundary_requirements,
            "structure_evidence": structure_evidence,
        })
        if (
            type(reply) is dict
            and set(reply) == {"failures"}
            and type(reply["failures"]) is list
            and all(type(item) is str and item.startswith(STRUCTURE_EVIDENCE_FAILURES) for item in reply["failures"])
        ):
            return reply["failures"]
    failures: list[str] = []
    if structure["warnings"] and not structure_evidence:
        warning_summary = "; ".join(structure["warnings"][:5])
        if len(structure["warnings"]) > 5:
            warning_summary += "; ..."
        failures.append(
            f"structure review evidence is required: {warning_summary}. "
            "Pass --structure-review-evidence stating, for each file listed, "
            "whether the addition expands that file's public owner surface and "
            "why the code stays where it is; it holds that account itself, not "
            "a path to a file holding it."
        )
    failures.extend(raised_addition_limit_failures(structure, structure_evidence))
    boundary_requirements = structure.get("boundary_note_requirements", [])
    missing_fields = missing_boundary_note_fields(structure_evidence) if boundary_requirements else []
    if missing_fields:
        failures.append(
            "structure boundary note evidence is required for "
            f"{format_boundary_note_requirements(boundary_requirements)}; "
            "this applies when an added runtime file enters an existing multi-role package, "
            "not only when the diff creates a new package boundary; "
            "structure-review-evidence must explicitly include owner, allowed imports, "
            f"forbidden imports, callers/tests, and verification. Missing: {', '.join(missing_fields)}. "
            "Example: owner=domain; allowed imports=contracts; forbidden imports=ui; "
            "callers/tests=app and domain tests; verification=focused tests"
        )
    return failures


def resolve_base_ref(project: Path, run_command: CommandRunner) -> str:
    """Resolve the ref this branch is supposed to be current with.

    An upstream that is the branch's own remote mirror answers "am I behind my
    own push", which is not the staleness this check is about. Measured on real
    work branches, that mirror reported 0 commits behind while the same branch
    was 26 commits behind the integration base and shared 7 changed paths with
    it -- the exact condition a stale read needs. So a self-tracking upstream is
    skipped and the conventional integration refs are used instead.
    """

    head = run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], project)
    branch = head["stdout"].strip() if head["returncode"] == 0 else ""
    upstream = run_command(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
        project,
    )
    tracked = upstream["stdout"].strip() if upstream["returncode"] == 0 else ""
    if tracked and branch and tracked != branch and not tracked.endswith(f"/{branch}"):
        return tracked
    for candidate in BASE_DRIFT_CANDIDATE_REFS:
        verified = run_command(["git", "rev-parse", "--verify", "--quiet", candidate], project)
        if verified["returncode"] == 0 and verified["stdout"].strip():
            return candidate
    return ""


def suggested_commit_range(project: Path, run_command: CommandRunner) -> str:
    """The commit-range arguments that review a clean, already-committed branch.

    A working-tree review of a committed or rebased branch finds nothing to
    review, and the refusal used to name the flags without their values, so the
    next call went looking for the base. The merge-base with the integration
    ref is the range the branch itself contributes.
    """

    base_ref = resolve_base_ref(project, run_command)
    if not base_ref:
        return ""
    base = run_command(["git", "merge-base", "HEAD", base_ref], project)
    head = run_command(["git", "rev-parse", "HEAD"], project)
    if base["returncode"] != 0 or head["returncode"] != 0:
        return ""
    base_sha, head_sha = base["stdout"].strip(), head["stdout"].strip()
    if not base_sha or not head_sha or base_sha == head_sha:
        return ""
    # The arguments end the line so they can be pasted as they are.
    return (
        f"(merge-base with {base_ref}): --review-scope commit-range "
        f"--review-base {base_sha} --review-head {head_sha}"
    )


def record_review_base_drift(
    args: Any,
    run_command: CommandRunner,
    structure: dict[str, Any],
    checks: dict[str, Any],
    failures: list[str],
    review_subject: dict[str, Any] | None = None,
) -> None:
    """Fail review when the change rewrites paths that already moved on the base.

    Working from a checkout that trails its base is how an agent reads a file at
    one revision and writes it at another: the content it reasoned about is not
    the content it overwrites. Git cannot see which revision was read, but it can
    see that the base already changed the same path since the merge base, which
    is the condition that makes a stale read possible.
    """

    drift: dict[str, Any] = {"base_ref": "", "behind": 0, "drifted_paths": []}
    checks["base_drift"] = drift
    if (review_subject or {}).get("kind") == "commit-range":
        drift["skipped"] = "immutable commit-range subject"
        return
    if (review_subject or {}).get("kind") == "local-config":
        drift["skipped"] = "Git-ignored local configuration has no integration-base diff"
        return
    base_ref = resolve_base_ref(args.project, run_command)
    if not base_ref:
        drift["skipped"] = "no upstream or conventional base ref is available"
        return
    drift["base_ref"] = base_ref
    merge_head = run_command(
        ["git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD"], args.project
    )
    merge_head_sha = merge_head["stdout"].strip() if merge_head["returncode"] == 0 else ""
    if merge_head_sha:
        unresolved = run_command(
            ["git", "diff", "--name-only", "--diff-filter=U"], args.project
        )
        unresolved_paths = [
            line.strip() for line in unresolved["stdout"].splitlines() if line.strip()
        ] if unresolved["returncode"] == 0 else []
        base_is_merged = run_command(
            ["git", "merge-base", "--is-ancestor", base_ref, "MERGE_HEAD"], args.project
        )
        drift["merge_head"] = merge_head_sha
        drift["unresolved_merge_paths"] = unresolved_paths
        if base_is_merged["returncode"] == 0 and not unresolved_paths:
            drift["skipped"] = (
                "resolved in-progress merge already incorporates the current base ref"
            )
            return
    merge_base = run_command(["git", "merge-base", "HEAD", base_ref], args.project)
    if merge_base["returncode"] != 0:
        drift["skipped"] = "merge base with the base ref is unavailable"
        return
    base_point = merge_base["stdout"].strip()
    behind = run_command(
        ["git", "rev-list", "--count", f"HEAD..{base_ref}"], args.project
    )
    drift["behind"] = (
        int(behind["stdout"].strip() or 0) if behind["returncode"] == 0 and behind["stdout"].strip().isdigit() else 0
    )
    if drift["behind"] < 1:
        return
    moved = run_command(
        ["git", "diff", "--name-only", "-z", base_point, base_ref], args.project
    )
    if moved["returncode"] != 0:
        drift["skipped"] = "base-side change discovery failed"
        return
    changed_paths = list(structure.get("discovery", {}).get("path_metadata") or {})
    if NativeProbe.available() and len(moved["stdout"]) <= 256 * 1024 and len(changed_paths) <= 4096:
        reply = NativeProbe.request("--completion-probe", "review-hook-scope-policy", {
            "mode": "base-drift",
            "base_ref": base_ref,
            "behind": int(drift["behind"]),
            "moved_stdout": str(moved["stdout"]),
            "changed_paths": changed_paths,
        })
        if (
            type(reply) is dict
            and set(reply) == {"drifted_paths", "failure"}
            and type(reply["drifted_paths"]) is list
            and all(type(item) is str for item in reply["drifted_paths"])
            and (reply["failure"] is None or (type(reply["failure"]) is str and is_stale_base_invocation_failure(reply["failure"])))
        ):
            drift["drifted_paths"] = reply["drifted_paths"]
            if reply["failure"]:
                failures.append(reply["failure"])
            return
    moved_paths = {field for field in moved["stdout"].split("\0") if field} or {
        line.strip() for line in moved["stdout"].splitlines() if line.strip()
    }
    drifted = sorted(moved_paths.intersection(changed_paths))
    drift["drifted_paths"] = drifted
    if not drifted:
        return
    listed = "; ".join(drifted[:5]) + ("" if len(drifted) <= 5 else f"; ... (+{len(drifted) - 5} more)")
    failures.append(
        f"this checkout is {drift['behind']} commits behind {base_ref} and the change "
        f"rewrites paths that already moved on {base_ref}: {listed}. Stop before review. "
        "Integrate the current base according to repository policy and user authority, "
        "resolve the overlapping paths, rerun the affected verification, and invoke "
        "review again from a checkout that is no longer behind that base. "
        "Boundary-plan evidence cannot waive this stale-base overlap."
    )


def review_input_invocation_failure(failures: list[str]) -> bool:
    if failures and len(failures) <= 2048 and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-hook-verdict-details", {
            "mode": "invocation-classify",
            "failures": failures,
        })
        if (
            type(reply) is dict
            and set(reply) == {"invocation_failure", "has_stale_base", "has_structure_evidence", "has_vibeguard_advisory"}
            and type(reply["invocation_failure"]) is bool
        ):
            return reply["invocation_failure"]
    invocation_failure_prefixes = (
        "structure review evidence is required: ",
        "structure boundary note evidence is required for ",
        "per-file addition limit was raised to ",
    )
    return bool(failures) and all(
        failure.startswith(invocation_failure_prefixes)
        or is_stale_base_invocation_failure(failure)
        or is_vibeguard_allow_reason_invocation_failure(failure)
        for failure in failures
    )


def is_stale_base_invocation_failure(failure: str) -> bool:
    return (
        failure.startswith("this checkout is ")
        and " commits behind " in failure
        and "rewrites paths that already moved on " in failure
        and "Stop before review." in failure
    )


def is_vibeguard_allow_reason_invocation_failure(failure: str) -> bool:
    return failure == "VibeGuard overall is Needs review"


def _native_verdict_details(payload: dict[str, Any]) -> list[str] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "review-hook-verdict-details", {
        "mode": "verdict-details",
        **payload,
    })
    if (
        type(reply) is dict
        and set(reply) == {"details"}
        and type(reply["details"]) is list
        and reply["details"]
        and all(type(item) is str for item in reply["details"])
    ):
        return reply["details"]
    return None


def review_input_invocation_failure_details(
    failures: list[str],
    structure: dict[str, Any],
    review_scope: str,
) -> list[str]:
    net_del = net_deletion_details(structure)
    has_struct = any(failure.startswith(STRUCTURE_EVIDENCE_FAILURES) for failure in failures)
    tpl = structure_evidence_template(structure) if has_struct else ""
    native = _native_verdict_details({
        "kind": "invocation",
        "review_scope": review_scope,
        "structure_scope": str(structure["scope"]),
        "net_deletions": net_del,
        "failures": failures,
        "checked_paths": [str(p) for p in structure.get("checked_paths", [])],
        "evidence_template": tpl,
    })
    if native is not None:
        return native
    details = [
        f"review scope: {review_scope}",
        f"structure scope: {structure['scope']}",
        f"checked development source/style files: {format_checked_paths(structure.get('checked_paths', []))}",
    ]
    details.extend(f"invocation detail: {failure}" for failure in failures)
    details.extend(net_deletion_details(structure))
    if any(is_stale_base_invocation_failure(failure) for failure in failures):
        details.append(
            "invocation request: integrate the current base according to repository policy and "
            "user authority, resolve overlapping paths, rerun affected verification, and rerun "
            "the same review hook; no lifecycle checkpoint failed"
        )
    if any(failure.startswith(STRUCTURE_EVIDENCE_FAILURES) for failure in failures):
        details.append(structure_evidence_template(structure))
        details.append(
            "invocation request: correct --structure-review-evidence with every required boundary "
            "field and rerun the same review hook; no lifecycle checkpoint failed"
        )
    if any(is_vibeguard_allow_reason_invocation_failure(failure) for failure in failures):
        details.append(
            "invocation request: when the reported VibeGuard Needs review advisory is acceptable, "
            "rerun the same review hook with --allow-vibeguard-review and a concrete reason; "
            "otherwise resolve the finding first; no lifecycle checkpoint failed"
        )
    return details

def _moru_frontmatter_contract(project: Path) -> bool:
    """Whether this checkout owns Moru's card metadata convention."""

    return all((project / marker).is_file() for marker in MORU_FRONTMATTER_ROOT_MARKERS)


def documentation_reference_failures(
    project: Path, structure: dict[str, Any], run_command: CommandRunner
) -> list[str]:
    """Check the references in changed Markdown rather than asking about them.

    The docs route used to carry a `link/path check` gate whose evidence was the
    agent stating that the links resolved. Nothing could refuse that sentence,
    and the failure it named -- a document moves and the references to it stay
    behind -- is not visible from the moved file at all. The diff is.

    ``project`` is the checkout under review, which for a commit range is the
    snapshot rather than the working tree: reading the current files would pass
    or fail on documents the review is not about.

    A rename is a removal to every document that still points at the old name,
    so ``previous_path`` joins the deleted paths. Reading status ``D`` alone
    missed the most common way a document moves.
    """

    metadata = structure.get("discovery", {}).get("path_metadata") or {}
    changed, removed = documentation_paths(metadata)
    if not changed and not removed:
        return []
    tracked = None
    if removed:
        listed = run_command(["git", "ls-files", "-z", "*.md"], project)
        if listed.get("returncode") == 0:
            tracked = [item for item in listed["stdout"].split("\0") if item]
    return doc_reference_failures(
        project,
        changed,
        removed,
        tracked,
        require_moru_frontmatter=_moru_frontmatter_contract(project),
    )


def net_deletion_details(structure: dict[str, Any]) -> list[str]:
    """Report Git-measured removals without treating prose as proof of safety.

    Every review outcome builder calls this, so a failure or a correctable
    invocation never hides a removal. Each path says whether the same diff
    re-added its lines elsewhere (moved) or not (removed, with what vanished).
    """

    return removal_notice(structure.get("net_deletions") or [])


def raised_addition_limit_failures(
    structure: dict[str, Any], structure_evidence: str
) -> list[str]:
    """Keep a raised per-file addition limit an explicitly reviewed decision.

    Raising the limit is legitimate for a file that cannot be split, such as one
    distributed as a single standalone artifact. It stops being legitimate the
    moment it is raised silently, so the reviewer has to say why in the
    structure review evidence.
    """

    limit = structure.get("max_added_lines")
    if not isinstance(limit, int) or limit <= REVIEW_ADDED_LINE_LIMIT:
        return []
    text = structure_evidence.lower()
    if not any(
        phrase in text
        for phrase in (
            "addition limit",
            "added line",
            "added-line",
            "single file",
            "single-file",
            "standalone",
            "cannot be split",
            "추가 줄",
            "단일 파일",
            "분할 불가",
        )
    ):
        return [
            f"per-file addition limit was raised to {limit} from {REVIEW_ADDED_LINE_LIMIT}; "
            "structure-review-evidence must name the file that cannot be split and why, "
            "for example a source file distributed and installed as a single standalone artifact"
        ]
    return []


def review_outcome_failures(outcome: str) -> list[str]:
    """Require a structural review decision instead of interpreting prose."""

    normalized = outcome.strip().lower()
    reply = _native_hook_review("hook-review-scope-rules", {
        "kind": "format_helpers", "subkind": "review_outcome_failures", "data": {"outcome": outcome},
    })
    if (reply is not None and set(reply) == {"failures"} and type(reply["failures"]) is list
            and all(type(x) is str and x for x in reply["failures"])
            and (len(reply["failures"]) == 0) == (normalized == "pass")):
        return reply["failures"]
    if normalized == "pass":
        return []
    if normalized == "findings":
        return ["review outcome reports unresolved findings"]
    return ["review outcome is required and must be pass or findings"]


def read_only_review_run(project: Path, evidence_path: Path | None) -> bool:
    """Whether this run claims no project write: a read-floor route or `--read-only`."""
    from workflow_effect_policy import route_minimum_effect

    path = evidence_path if evidence_path else project_state_dir_target(project) / "preflight.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        command = str((payload.get("route") or {}).get("command") or "")
        explicit = bool((payload.get("execution_mode") or {}).get("read_only"))
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    return explicit or route_minimum_effect(command) == "read"


def reported_review_findings(evidence_path: Path) -> bool:
    """Whether the current review hook record closed a read-only review with findings."""
    try:
        route = json.loads(evidence_path.read_text(encoding="utf-8")).get("route") or {}
        _evidence, diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=evidence_path)
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    fields = (diagnostics.get("entry_fields") or {}).get("review hook") or {}
    return fields.get("review_outcome") == "findings"


def review_route_gates(project: Path, evidence_path: Path | None) -> list[str]:
    path = evidence_path if evidence_path else project_state_dir_target(project) / "preflight.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    gates = (payload.get("route") or {}).get("gates") or []
    return [gate for gate in gates if isinstance(gate, str)]


def review_pathspec(args: Any) -> list[str]:
    return [path.strip() for path in getattr(args, "review_path", []) if path.strip()]


def _validate_initial_import_inputs(
    base: str, review_paths: list[str], review_scope: str, porcelain_entries: list[str] | None = None
) -> None:
    reply = _native_hook_review("hook-review-scope-rules", {
        "kind": "initial_import_validate", "base": base, "review_paths": review_paths,
        "review_scope": review_scope, "porcelain_entries": porcelain_entries,
    })
    if reply is not None:
        if set(reply) == {"ok", "error"} and reply["ok"] is False and type(reply["error"]) is str and reply["error"].startswith("initial import "):
            raise ValueError(reply["error"])
        if reply.get("ok") is True and not review_paths and review_scope == "working-tree" and bool(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base)):
            if porcelain_entries is None or (bool(porcelain_entries) and all(entry.startswith("A  ") for entry in porcelain_entries)):
                return
    if review_paths or review_scope != "working-tree":
        raise ValueError("initial import requires whole working-tree review")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
        raise ValueError("initial import requires a full upstream commit SHA")
    if porcelain_entries is not None and (not porcelain_entries or any(not entry.startswith("A  ") for entry in porcelain_entries)):
        raise ValueError("initial import requires all paths staged with no unstaged or untracked paths")


def initial_import_comparison(
    args: Any, run_command: CommandRunner, review_paths: list[str]
) -> tuple[str, str] | None:
    """Bind the comparison to an immutable upstream commit and a fully staged first tree."""
    base = getattr(args, "initial_import_base", "").strip()
    if not base:
        return None
    _validate_initial_import_inputs(base, review_paths, args.review_scope)
    head = run_command(["git", "symbolic-ref", "--quiet", "HEAD"], args.project)
    ref = head["stdout"].strip()
    if head["returncode"] or not ref.startswith("refs/heads/"):
        raise ValueError("initial import requires an unborn branch")
    present = run_command(["git", "show-ref", "--verify", "--quiet", ref], args.project)
    if present["returncode"] != 1:
        raise ValueError("initial import requires an unborn branch")
    resolved = run_command(["git", "rev-parse", "--verify", f"{base}^{{commit}}"], args.project)
    if resolved["returncode"] or resolved["stdout"].strip() != base:
        raise ValueError("initial import upstream commit is unavailable")
    status = run_command(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all"], args.project,
    )
    entries = [entry for entry in status["stdout"].split("\0") if entry]
    if status["returncode"]:
        raise ValueError("initial import requires all paths staged with no unstaged or untracked paths")
    _validate_initial_import_inputs(base, review_paths, args.review_scope, porcelain_entries=entries)
    tree = run_command(["git", "write-tree"], args.project)
    if tree["returncode"]:
        raise ValueError("initial import could not materialize the index tree")
    return base, tree["stdout"].strip()


def resolve_review_subject(
    args: Any,
    run_command: CommandRunner,
    review_paths: list[str] | None = None,
) -> dict[str, Any]:
    scope = getattr(args, "review_scope", "working-tree")
    if scope == "local-config":
        return ReviewAttestation.local_config_subject(
            args.project,
            list(review_paths or review_pathspec(args)),
        )
    if scope != "commit-range":
        return {"kind": "working-tree"}
    return resolve_commit_range_subject(
        args.project,
        str(getattr(args, "review_base", "") or ""),
        str(getattr(args, "review_head", "") or ""),
        run_command,
    )


def _native_subject_and_commands(
    raw_scope: str, project: str, review_paths: list[str],
    review_subject: dict[str, Any] | None, base_vibeguard: list[str] | None = None,
) -> dict[str, Any] | None:
    subject = review_subject if isinstance(review_subject, dict) else {"kind": "working-tree"}
    if len(review_paths) > 4096 or not all(isinstance(p, str) for p in review_paths):
        return None
    reply = _native_hook_review("hook-review-scope-rules", {
        "kind": "subject_and_commands", "raw_review_scope": raw_scope, "project": project,
        "review_paths": list(review_paths), "base_vibeguard_command": list(base_vibeguard or []),
        "review_subject": subject,
    })
    expected = {"subject_record", "scope_label", "structure_review_paths", "structure_review_commits", "diff_check_command", "local_config_diff_check", "vibeguard_help_command"}
    return reply if reply is not None and set(reply) == expected else None


def review_subject_record(subject: dict[str, Any]) -> dict[str, Any]:
    native = _native_subject_and_commands("working-tree", "", [], subject)
    if native is not None and type(native["subject_record"]) is dict and native["subject_record"].get("kind") in {"working-tree", "commit-range", "local-config"}:
        return native["subject_record"]
    if subject.get("kind") == "local-config":
        return {
            "kind": "local-config",
            "files": [dict(record) for record in subject.get("files") or []],
        }
    if subject.get("kind") != "commit-range":
        return {"kind": "working-tree"}
    return {
        "kind": "commit-range",
        "base_sha": str(subject["base_sha"]),
        "head_sha": str(subject["head_sha"]),
    }


def review_scope_label(
    args: Any,
    review_paths: list[str],
    review_subject: dict[str, Any] | None = None,
) -> str:
    raw_scope = str(getattr(args, "review_scope", "working-tree"))
    native = _native_subject_and_commands(raw_scope, "", review_paths, review_subject)
    if native is not None and type(native["scope_label"]) is str and native["scope_label"]:
        return native["scope_label"]
    if (review_subject or {}).get("kind") == "commit-range":
        return (
            f"commit-range: {review_subject['base_sha']}..{review_subject['head_sha']}"
        )
    if (review_subject or {}).get("kind") == "local-config":
        return "local-config: " + ", ".join(review_paths)
    if review_paths:
        return "pathspec: " + ", ".join(review_paths)
    return raw_scope


def git_status_for_review(
    project: Path,
    run_command: CommandRunner,
    git_status: Callable[[Path], tuple[dict[str, Any], list[str]]],
    review_paths: list[str],
) -> tuple[dict[str, Any], list[str]]:
    if not review_paths:
        return git_status(project)
    # Scoped publication binds both the removed and added paths of a rename.
    # Count those same paths when recording the review attestation.
    result = run_command(
        ["git", "status", "--short", "--no-renames", "--untracked-files=all", "--", *review_paths],
        project,
    )
    lines = [line for line in result["stdout"].splitlines() if line.strip()]
    return result, lines


def _structure_review_paths(
    review_subject: dict[str, Any], review_paths: list[str]
) -> list[str] | None:
    """The pathspec the structure review is limited to, or None for the whole range.

    A merge brings in content this range did not author, so a range that merged
    another line looks only at what it authored. A range without one keeps the
    whole diff.
    """

    if review_subject["kind"] != "commit-range":
        return review_paths
    return review_paths if review_subject.get("integrated_paths") else None


def _structure_review_commits(review_subject: dict[str, Any]) -> tuple[str, str] | None:
    if review_subject["kind"] != "commit-range":
        return None
    base, head = str(review_subject["base_sha"]), str(review_subject["head_sha"])
    # A range that only merged another line authored nothing: its authored delta
    # is empty, which is head against itself.
    return (head, head) if review_subject.get("integration_only") else (base, head)


def diff_check_command(
    review_paths: list[str],
    review_subject: dict[str, Any] | None = None,
) -> list[str]:
    native = _native_subject_and_commands("working-tree", "", review_paths, review_subject)
    if native is not None and type(native["diff_check_command"]) is list and native["diff_check_command"][:3] == ["git", "diff", "--check"] and all(type(x) is str for x in native["diff_check_command"]):
        return native["diff_check_command"]
    if (review_subject or {}).get("kind") == "commit-range":
        base, head = _structure_review_commits(review_subject)
        command = ["git", "diff", "--check", base, head, "--"]
        # A merge brings in content this range did not author; check what it did.
        if review_subject.get("integrated_paths"):
            command.extend(review_paths)
        return command
    if not review_paths:
        return ["git", "diff", "--check"]
    return ["git", "diff", "--check", "--", *review_paths]


def local_config_diff_check(project: Path, review_paths: list[str]) -> dict[str, Any]:
    """Represent byte-snapshot validation without claiming an ignored Git diff exists."""

    native = _native_subject_and_commands("local-config", str(project), review_paths, {"kind": "local-config"})
    if native is not None and type(native["local_config_diff_check"]) is dict and native["local_config_diff_check"].get("cwd") == str(project) and native["local_config_diff_check"].get("skipped") is True:
        return native["local_config_diff_check"]
    return {
        "command": ["local-config-byte-snapshot", *review_paths],
        "cwd": str(project),
        "returncode": 0,
        "stdout": "",
        "stderr": "",
        "skipped": True,
        "review_note": "Git-ignored local config integrity is enforced by attestation hashes",
    }


def review_vibeguard_command(
    project: Path,
    rules: Path,
    run_command: CommandRunner,
    vibeguard_command: Callable[[Path, Path], list[str]],
    review_paths: list[str],
) -> Callable[[Path, Path], list[str]]:
    supports_path = bool(review_paths) and vibeguard_supports_path_option(
        vibeguard_command(project, rules),
        run_command,
        project,
    )

    def command(project_path: Path, rules_path: Path) -> list[str]:
        base = list(vibeguard_command(project_path, rules_path))
        if not review_paths:
            return base
        scoped = [*base, "--changed-only"]
        if supports_path:
            for review_path in review_paths:
                scoped.extend(["--path", review_path])
        return scoped

    setattr(command, "path_option_supported", supports_path)
    return command


def vibeguard_supports_path_option(
    base_command: list[str],
    run_command: CommandRunner,
    project: Path,
) -> bool:
    if not base_command:
        return False
    command = _vibeguard_help_command(base_command)
    with stage("vibeguard_capability"):
        return cached_vibeguard_path_support(
            project=project,
            base_command=base_command,
            help_command=command,
            run_command=run_command,
        )


def _vibeguard_help_command(base_command: list[str]) -> list[str]:
    native = _native_subject_and_commands("working-tree", "", [], None, base_vibeguard=base_command)
    if native is not None and type(native["vibeguard_help_command"]) is list and native["vibeguard_help_command"] and native["vibeguard_help_command"][-1] == "--help" and all(type(x) is str for x in native["vibeguard_help_command"]):
        return native["vibeguard_help_command"]
    if base_command[:2] == ["npx", "--yes"] and len(base_command) >= 3:
        return [*base_command[:3], "--help"]
    return [base_command[0], "--help"]


def review_success_details(
    structure: dict[str, Any],
    review_scope: str,
    vibeguard_overall: str = "",
    accepted_vibeguard_reason: str = "",
) -> list[str]:
    net_del = net_deletion_details(structure)
    checked_count = structure["checked_path_count"]
    if type(checked_count) is int and checked_count >= 0:
        native = _native_verdict_details({
            "kind": "success",
            "review_scope": review_scope,
            "structure_scope": str(structure["scope"]),
            "net_deletions": net_del,
            "checked_path_count": checked_count,
            "vibeguard_overall": vibeguard_overall,
            "accepted_vibeguard_reason": accepted_vibeguard_reason,
            "warnings": [w for w in (structure.get("warnings") or []) if isinstance(w, str)],
        })
        if native is not None:
            return native
    details = [
        "code review evidence recorded",
        "docs freshness evidence recorded",
        f"review scope: {review_scope}",
        f"structure review passed for {structure['checked_path_count']} development source/style file(s)",
        f"structure scope: {structure['scope']}",
        "review scope guard passed",
        "review hook left worktree unchanged",
        "diff whitespace check passed",
        "documentation reference check passed",
        "workflow validation passed",
        _vibeguard_success_detail(vibeguard_overall, accepted_vibeguard_reason),
        "next required checkpoint: record every remaining route gate and run finish "
        "before commit, push, release, or handoff; changing the worktree first "
        "invalidates this review attestation",
    ]
    if accepted_vibeguard_reason:
        # Without this, a review that says "passed" is followed by a finish that
        # says "VibeGuard overall: Needs review" about the same audit, and the
        # reason already given here has to be discovered a second time.
        details.append(
            "finish judges the same VibeGuard state and does not read this "
            "review's reason: pass --allow-vibeguard-review to finish as well"
        )
    for warning in structure.get("warnings") or []:
        if isinstance(warning, str) and warning.startswith("structure rules:"):
            details.append(f"warning: {warning}")
    details.extend(net_deletion_details(structure))
    return details


def _vibeguard_success_detail(overall: str, accepted_reason: str) -> str:
    """Say what the audit found, not only that the hook let it through."""

    if not accepted_reason:
        return f"VibeGuard overall is {overall}" if overall and overall != "Ready" else "VibeGuard audit passed"
    state = overall or "not Ready"
    return f"VibeGuard overall is {state}, accepted under the reason you passed"


def review_failure_details(
    failures: list[str],
    structure: dict[str, Any],
    review_scope: str,
) -> list[str]:
    net_del = net_deletion_details(structure)
    has_struct = any(failure.startswith(STRUCTURE_EVIDENCE_FAILURES) for failure in failures)
    tpl = structure_evidence_template(structure) if has_struct else ""
    native = _native_verdict_details({
        "kind": "failure",
        "review_scope": review_scope,
        "structure_scope": str(structure["scope"]),
        "net_deletions": net_del,
        "failures": failures,
        "checked_paths": [str(p) for p in structure.get("checked_paths", [])],
        "evidence_template": tpl,
    })
    if native is not None:
        return native
    details = [
        f"review scope: {review_scope}",
        f"structure scope: {structure['scope']}",
        f"checked development source/style files: {format_checked_paths(structure.get('checked_paths', []))}",
    ]
    details.extend(f"failure detail: {failure}" for failure in failures)
    details.extend(net_deletion_details(structure))
    if any(failure.startswith(STRUCTURE_EVIDENCE_FAILURES) for failure in failures):
        details.append(structure_evidence_template(structure))
    details.append("Correct the reported failure at its owner, verify the correction, and rerun review.")
    details.append("do not finalize with FAIL; ask only when recovery needs a scope decision, destructive action, credential change, external state, or a broader refactor")
    return details


def _empty_scope_details(args: Any, run_command: Any, review_scope: Any, checks: dict[str, Any]) -> list[str]:
    """Record and explain an empty review scope: the commit-range rerun and the no-change close-out."""

    scope_failure = (
        "review scope has no changed paths; the working-tree review hook cannot "
        "attest a clean checkout or a committed diff"
    )
    suggested_range = _empty_scope_suggested_range(args, run_command)
    checks["review_scope_failure"] = scope_failure
    if suggested_range:
        checks["suggested_commit_range"] = suggested_range
    checks["no_change_closeout"] = (
        "verified no-change close-out requires start --command analysis or "
        "start --command cleanup; an empty working-tree diff never passes code review"
    )
    details = empty_review_scope_invocation_failure_details(scope_failure, review_scope, suggested_range)
    extra_details: list[str] = []
    if suggested_range:
        extra_details.append(
            f"commit-range review: working tree is clean but work was committed; "
            f"rerun review with {suggested_range}"
        )
    extra_details.append(
        "no-change close-out: rerun with --review-scope no-change if this run has "
        "clean Git status, unchanged HEAD and no mutations. Use start --command analysis "
        "for future investigations or start --command cleanup for state-only cleanup."
    )
    return [*details[:-1], *extra_details, details[-1]]


def _empty_scope_suggested_range(args: Any, run_command: Any) -> str:
    """Suggest a commit-range review for a clean tree: since run start, else the merge-base with main/master."""

    suggested_range = suggested_commit_range(args.project, run_command)
    if not suggested_range:
        head_res = run_command(["git", "rev-parse", "HEAD"], args.project)
        head_sha = head_res["stdout"].strip() if head_res["returncode"] == 0 else ""
        if head_sha and getattr(args, "evidence", None):
            continuation_file = Path(args.evidence).with_name("continuation.json")
            if continuation_file.is_file():
                try:
                    packet_data = json.loads(continuation_file.read_text(encoding="utf-8"))
                    initial_head = str(
                        ((packet_data.get("checkpoint") or {}).get("initial_head") or "")
                    ).strip()
                    if (
                        initial_head
                        and initial_head not in {"unborn", "directory-state"}
                        and initial_head != head_sha
                    ):
                        suggested_range = (
                            f"(since run start): --review-scope commit-range "
                            f"--review-base {initial_head} --review-head {head_sha}"
                        )
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    pass
        if not suggested_range and head_sha:
            for local_ref in ("main", "master"):
                ref_res = run_command(["git", "rev-parse", "--verify", "--quiet", local_ref], args.project)
                if ref_res["returncode"] == 0 and ref_res["stdout"].strip():
                    mb_res = run_command(["git", "merge-base", "HEAD", local_ref], args.project)
                    base_sha = mb_res["stdout"].strip() if mb_res["returncode"] == 0 else ""
                    if base_sha and base_sha != head_sha:
                        suggested_range = (
                            f"(merge-base with {local_ref}): --review-scope commit-range "
                            f"--review-base {base_sha} --review-head {head_sha}"
                        )
                        break
    return suggested_range


def _review_remaining_gate_lines(args: Any, *, include_structure_preview: bool = False) -> list[str]:
    """Preview the bound run's remaining gates, required fields, and optional structure preview."""

    evidence_path = args.evidence if args.evidence else project_state_dir_target(args.project) / "preflight.json"
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        route = preflight.get("route") or {}
        gates = route.get("gates") or []
        if not isinstance(gates, list) or not all(isinstance(gate, str) for gate in gates):
            return []
        evidence, diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=evidence_path)
        if diagnostics.get("warnings"):
            return []
        remaining = [gate for gate in gates if not evidence.get(gate)]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    from agent_gate_record_template import remaining_gate_requirement_lines
    from agent_route_state import required_docs_for_route
    from agent_skill_catalog import skill_ids_from_doc_paths

    loaded = skill_ids_from_doc_paths(required_docs_for_route(route) or [])
    lines = remaining_gate_requirement_lines(remaining, loaded)
    if include_structure_preview and "review hook" in remaining:
        from agent_review_structure_preview import structure_review_preview
        lines.extend(structure_review_preview(Path(args.project)))
    return lines


def review_prerequisite_failure_details(failures: list[str]) -> list[str]:
    if len(failures) <= 4096 and all(isinstance(f, str) for f in failures):
        reply = _native_hook_review("hook-review-scope-rules", {
            "kind": "format_helpers", "subkind": "prerequisite_details", "data": {"failures": list(failures)},
        })
        if reply is not None and set(reply) == {"details"} and type(reply["details"]) is list and len(reply["details"]) == len(failures) + 1 and all(type(x) is str for x in reply["details"]):
            return reply["details"]
    details = [f"review prerequisite: {failure}" for failure in failures]
    details.append(
        "review did not start: record or correct the missing prerequisite gate evidence, "
        "then rerun the same review hook without a repair cycle"
    )
    return details


def review_scope_invocation_failure_details(
    failure: str,
    review_scope: str,
    changed_path_count: int,
    small_change_cap: bool = False,
    limit: int = 4,
) -> list[str]:
    if type(changed_path_count) is int and type(limit) is int:
        reply = _native_hook_review("hook-review-scope-rules", {
            "kind": "format_helpers", "subkind": "scope_invocation_details",
            "data": {"failure": failure, "review_scope": review_scope, "changed_path_count": changed_path_count, "small_change_cap": bool(small_change_cap), "limit": limit},
        })
        if reply is not None and set(reply) == {"details"} and type(reply["details"]) is list and len(reply["details"]) == 3 and all(type(x) is str for x in reply["details"]):
            return reply["details"]
    if small_change_cap:
        # The small-change route clamps the limit, so --max-changed-paths cannot help here.
        hint = (
            f"review did not start: this run's small-change route allows at most {limit} changed paths "
            "and --max-changed-paths cannot raise it above 4; narrow the review pathspec, or start a run "
            "on a route sized for the change (for example --command feature) and review there; "
            "keep every requested path and continue, do not drop work or stop to ask"
        )
    else:
        hint = (
            "review did not start: narrow the review pathspec or rerun with "
            f"--max-changed-paths {changed_path_count} after confirming the change is one cohesive scope"
        )
    return [
        f"review scope: {review_scope}",
        f"review invocation: {failure}",
        hint,
    ]


def format_checked_paths(paths: list[str]) -> str:
    if len(paths) <= 4096 and all(isinstance(p, str) for p in paths):
        reply = _native_hook_review("hook-review-scope-rules", {
            "kind": "format_helpers", "subkind": "format_checked_paths", "data": {"paths": list(paths)},
        })
        if reply is not None and set(reply) == {"formatted"} and type(reply["formatted"]) is str and reply["formatted"]:
            return reply["formatted"]
    if not paths:
        return "none"
    visible = paths[:8]
    suffix = "" if len(paths) <= len(visible) else f" ... (+{len(paths) - len(visible)} more)"
    return ", ".join(visible) + suffix
