"""Runtime helpers shared by the Moru Core hook CLI."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_continuation_outbound import assert_no_continuation_outbound
from agent_repair_ledger import (
    checkpoint_failure_signature,
    checkpoint_has_recorded_failure,
    register_repair_attempt,
)
from agent_repair_receipt_validation import validate_repair_receipt
from workflow_common import (
    REPAIR_CYCLE_LIMIT,
    REPAIR_POLICY,
    REPAIR_STOP_CONDITION,
    RESUME_SCOPE,
)
from support.native_probe_transport import NativeProbe
from support.stage_timing import recorded_stages

REVIEW_CHANGED_PATH_LIMIT = 25


from agent_command_runtime import (
    parse_overall,
    run_command,
    vibeguard_command,
)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    assert_no_continuation_outbound(
        {"path": path, "payload": payload},
        boundary="diagnostic",
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def print_status(name: str, success: bool, details: list[str]) -> None:
    from workflow_core_profile import compact_hook_lines, is_compact_output

    print(f"{'SUCCESS' if success else 'FAIL'} {name}")
    lines = compact_hook_lines(name, success, details) if is_compact_output() else details
    for detail in lines:
        print(f"- {detail}" if not detail.startswith(("STATUS:", "NEXT:", "DETAIL:")) else detail)


# Installed dependencies are never reviewable work. A new project without a .gitignore would
# otherwise count thousands of node_modules files as changed paths and fail the review scope.
DEPENDENCY_PATHSPEC = ":(exclude,glob)**/node_modules/**"


def git_status(project: Path) -> tuple[dict[str, Any], list[str]]:
    result = run_command(["git", "status", "--short", "--untracked-files=all", "--", ".", DEPENDENCY_PATHSPEC], project)
    lines = [line for line in result["stdout"].splitlines() if line.strip()]
    return result, lines


def finish_with_result(
    name: str,
    success: bool,
    details: list[str],
    output: Path | None,
    payload: dict[str, Any],
    repair_cycle: int,
    invocation_error: bool = False,
    pending_closeout: bool = False,
    refreshable_failure: bool = False,
    fresh_start_required: bool = False,
    drift_receipt: str = "",
    verification_failure: str = "",
) -> int:
    policy, policy_details = hook_failure_policy(
        success,
        repair_cycle,
        invocation_error=invocation_error,
        pending_closeout=pending_closeout,
        refreshable_failure=refreshable_failure,
        fresh_start_required=fresh_start_required,
        drift_receipt=drift_receipt,
        verification_failure=verification_failure,
    )
    details = [*details, *policy_details]
    evidence = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "hook": name,
        "status": "SUCCESS" if success else "FAIL",
        "policy": policy,
        "details": details,
        # Stage names and durations only, for the callers that ask for this
        # record. Most do not: `output` is optional, and the lifecycle's own
        # review and finish invocations omit it, which is why the hook entry
        # also appends them to a run-local file once per invocation.
        **({"timings": recorded_stages()} if recorded_stages() else {}),
        **payload,
    }
    if output:
        try:
            write_json(output, evidence)
        except OSError as error:
            # A requested result file is diagnostic output, not permission to
            # turn an otherwise useful hook result into a Python traceback.
            # The CLI probes the parent before costly hooks, but the fallback
            # still owns races such as a workspace becoming read-only while a
            # hook is running.
            output_failure = (
                f"result output was not written ({type(error).__name__}); "
                "omit --output or use a writable path under the current "
                "project's .moru root"
            )
            if success:
                policy, output_policy_details = hook_failure_policy(
                    False,
                    repair_cycle,
                    invocation_error=True,
                )
                details = [*details, output_failure, *output_policy_details]
            else:
                details = [*details, output_failure]
            print_status(name, False, details)
            return 1
    print_status(name, success, details)
    return 0 if success else 1


def hook_failure_policy(
    success: bool,
    repair_cycle: int,
    *,
    invocation_error: bool = False,
    pending_closeout: bool = False,
    refreshable_failure: bool = False,
    fresh_start_required: bool = False,
    drift_receipt: str = "",
    verification_failure: str = "",
) -> tuple[dict[str, Any], list[str]]:
    if type(repair_cycle) is int and repair_cycle >= 0:
        reply = NativeProbe.request("--completion-probe", "hook-failure-policy", {
            "success": bool(success),
            "repair_cycle": repair_cycle,
            "invocation_error": bool(invocation_error),
            "pending_closeout": bool(pending_closeout),
            "refreshable_failure": bool(refreshable_failure),
            "fresh_start_required": bool(fresh_start_required),
            "drift_receipt": str(drift_receipt or ""),
            "verification_failure": str(verification_failure or ""),
        })
        if (
            isinstance(reply, dict) and set(reply) == {"policy", "details"}
            and isinstance(reply["policy"], dict)
            and reply["policy"].get("repair_cycle") == repair_cycle
            and reply["policy"].get("repair_cycle_limit") == REPAIR_CYCLE_LIMIT
            and type(reply["policy"].get("next_action")) is str and bool(reply["policy"]["next_action"])
            and isinstance(reply["details"], list)
            and all(type(line) is str for line in reply["details"])
            and (bool(success) == (len(reply["details"]) == 0))
        ):
            return reply["policy"], reply["details"]
    if success:
        next_action = "resume_failed_checkpoint" if repair_cycle else "continue"
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "next_action": next_action,
        }, []
    if fresh_start_required:
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "next_action": "fresh_start_and_rerun_review",
            "recovery_required": "fresh_lifecycle",
            "resume_scope": "review hook",
        }, [
            "fresh-start request: the bound run is already settled and must remain immutable. "
            "Carry the same bounded objective and approvals into a new start/preflight, then "
            "rerun review against the current worktree. This is lifecycle rollover, not a Moru "
            "Agent Runtime repair; do not run repair-verify",
        ]
    if invocation_error:
        # The call was rejected before the lifecycle started, so no checkpoint
        # failed and none can be repaired. Demanding a repair receipt here is a
        # deadlock: repair-verify can only build one from a recorded failure,
        # and this failure never reached the ledger. Fix the call and rerun.
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "next_action": "fix_invocation_and_rerun",
        }, [
            "invocation request: this call was rejected before any gate ran, so no checkpoint "
            "failed and there is nothing to repair. Do not run repair-verify; correct the "
            "reported argument and rerun the same hook",
        ]
    if pending_closeout:
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "next_action": "complete_skill_followup_then_retry_finish",
            "recovery_required": "bounded_skill_review_or_verified_maintenance",
            "resume_scope": "finish",
        }, [
            "closeout request: the current task recorded a reusable skill gap. Run the "
            "same-closeout skill-draft, skill-review, and verified skill-maintenance "
            "steps, then retry finish. This is expected closeout work, not a Moru Core repair cycle; "
            "do not run repair-verify",
        ]
    if drift_receipt:
        return _drift_receipt_policy(
            repair_cycle, rerun_review=drift_receipt == "doc_receipt_then_review"
        )
    if refreshable_failure:
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "next_action": "refresh_lifecycle_and_retry_finish",
            "recovery_required": "fresh_lifecycle",
            "resume_scope": "failed hook",
        }, [
            "refresh request: the worktree or rules changed after start or a successful review. "
            "Wait for concurrent writers to settle and reconcile the intended change; for stale "
            "review drift on a writable run, rerun review and finish in this same unsettled run "
            "(or start a fresh lifecycle with --continue-from <run_id> and re-verify before finish). "
            "This is stale workspace evidence, not a Moru Core repair; do not run repair-verify",
        ]
    if verification_failure and repair_cycle < REPAIR_CYCLE_LIMIT:
        stopped = verification_failure == "no_progress"
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "next_action": "stop_unchanged_verification" if stopped else "diagnose_task_failure",
            "recovery_required": "changed_inputs_or_external_condition",
            "resume_scope": "tests",
        }, [
            "verification request: inspect the test failure and correct the owning task or "
            "environment; do not run repair-verify or change Moru Core unless evidence "
            "identifies a framework defect. After two attempts without a verified pass and unchanged "
            "inputs, stop and change the failing inputs or use --retry-reason to name a "
            "changed external condition before revalidation",
        ]
    if repair_cycle < REPAIR_CYCLE_LIMIT:
        return {
            "repair_cycle": repair_cycle,
            "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
            "repair_policy": REPAIR_POLICY,
            "next_action": "diagnose_correct_verify_resume",
            "recovery_required": "verified_owner_correction",
            "resume_scope": RESUME_SCOPE,
        }, [
            "recovery request: classify the failed checkpoint and correct its owning task, "
            "missing evidence, invocation or environment; verify the correction and resume "
            "only the failed scope. A failed gate alone does not require a Moru Core edit "
            "or an actionable retrospective. Only an evidenced framework defect uses "
            "repair-verify with --repair-cycle 1, --repair-target, --repair-evidence and "
            "--resume-checkpoint; preserve that bounded repair limit",
        ]
    return {
        "repair_cycle": repair_cycle,
        "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
        "next_action": "stop_after_repair_verification_failed",
        "recovery_required": "promote_or_handoff_lesson",
        "stop_condition": REPAIR_STOP_CONDITION,
    }, [
        "stop request: the same checkpoint failed after one repair cycle; promote the lesson "
        "or hand off the blocker and do not resume the original task",
    ]


def _drift_receipt_policy(
    repair_cycle: int, *, rerun_review: bool
) -> tuple[dict[str, Any], list[str]]:
    """Bind required-doc drift to its receipt in the same run.

    The failed checkpoint stays in the ledger; the documentation receipts the
    finish names bind the verified final bytes to the snapshot baseline. A fresh
    lifecycle would erase that checkpoint instead, which the lifecycle contract
    forbids once a hook has failed on drift.
    """

    detail = (
        "drift receipt request: required documents changed after the snapshot this run "
        "bound. Follow the finish's own `required-doc drift recovery` lines: record those "
        "documentation receipts in this same run, bound to the snapshot baseline. For a "
        "document outside this route's required_docs, run repair-verify for the actual "
        "failed checkpoint and pass repair_evidence and resume_checkpoint. Do not start a "
        "fresh lifecycle or erase the failed checkpoint"
    )
    if rerun_review:
        detail += (
            ". The review attestation is also stale: after the receipts, wait for "
            "concurrent writers to settle and rerun the review hook in this same run, "
            "which a failed finish leaves unsettled"
        )
    return {
        "repair_cycle": repair_cycle,
        "repair_cycle_limit": REPAIR_CYCLE_LIMIT,
        "next_action": (
            "record_drift_receipts_rerun_review_and_retry_finish"
            if rerun_review
            else "record_drift_receipts_and_retry_finish"
        ),
        "recovery_required": "bound_drift_receipt",
        "resume_scope": "finish",
    }, [detail + "; then retry finish"]


def existing_path(value: str) -> Path:
    return Path(value).resolve()


def existing_directory(value: str) -> Path:
    path = existing_path(value)
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"expected a directory: {value}")
    return path


def directory_or_new_child(value: str) -> Path:
    """Accept an existing directory, or a not-yet-created child of an existing one.

    Whether a new child is allowed depends on the hook, `--create-project` and
    the approved effect, none of which the argparse type can see; the caller
    re-checks after parsing (`agent-hook.py::_materialize_new_project`).
    """

    path = existing_path(value)
    if path.is_dir():
        return path
    if path.exists() or path.parent == path or not path.parent.is_dir():
        raise argparse.ArgumentTypeError(f"expected a directory: {value}")
    return path


def repair_cycle(value: str) -> int:
    cycle = int(value)
    if cycle < 0 or cycle > REPAIR_CYCLE_LIMIT:
        raise argparse.ArgumentTypeError(
            f"repair cycle must be 0 or {REPAIR_CYCLE_LIMIT}"
        )
    return cycle


def repair_context_failures(
    target: str,
    evidence: str,
    checkpoint: str,
    *,
    route: dict[str, Any] | None = None,
    evidence_path: Path | None = None,
    preflight: dict[str, Any] | None = None,
    project: Path | None = None,
    rules: Path | None = None,
) -> list[str]:
    failures: list[str] = []
    checkpoint_text = checkpoint.strip()
    if not target.strip():
        failures.append("--repair-target must name the changed repair file")
    if not evidence.strip():
        failures.append("--repair-evidence must name a structural repair receipt")
    if not checkpoint_text:
        failures.append("--resume-checkpoint must name the failed checkpoint to resume")
    if failures:
        return failures
    if evidence_path is None or preflight is None or project is None or rules is None:
        return [
            "repair verification requires current project, rules, preflight, and failure ledger state"
        ]
    try:
        checkpoint_failed = checkpoint_has_recorded_failure(
            route=route or preflight.get("route") or {},
            evidence_path=evidence_path,
            checkpoint=checkpoint_text,
        )
    except OSError:
        checkpoint_failed = False
    if not checkpoint_failed:
        failures.append(
            f"--resume-checkpoint {checkpoint_text!r} has no recorded finish-check failure "
            "for the current preflight/route; repair only the checkpoint that actually failed"
        )
        return failures
    failures.extend(
        validate_repair_receipt(
            project=project,
            rules=rules,
            evidence_path=evidence_path,
            preflight=preflight,
            target=target,
            checkpoint=checkpoint_text,
            receipt_path=Path(evidence).expanduser(),
        )
    )
    if failures:
        return failures
    try:
        failure_signature = checkpoint_failure_signature(
            route=route or preflight.get("route") or {},
            evidence_path=evidence_path,
            checkpoint=checkpoint_text,
        )
    except OSError:
        failure_signature = ""
    try:
        allowed, _count = register_repair_attempt(
            evidence_path=evidence_path,
            preflight=preflight,
            checkpoint=checkpoint_text,
            limit=REPAIR_CYCLE_LIMIT,
            failure_signature=failure_signature,
        )
    except PermissionError as error:
        failures.append(str(error))
        return failures
    if not allowed:
        failures.append(
            f"repair cycle limit ({REPAIR_CYCLE_LIMIT}) already used for checkpoint "
            f"{checkpoint_text!r}; promote the lesson or hand off instead of repairing again"
        )
    return failures


def non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be non-negative")
    return parsed
