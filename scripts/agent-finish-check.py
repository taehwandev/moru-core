#!/usr/bin/env python3
"""Verify Moru Core gate evidence before final report, commit, or handoff."""

from __future__ import annotations


import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_delegation_plan import read_delegation_plan
from agent_execution_capsule_docs import required_doc_baseline_sha256
from agent_execution_capsule_state import contained_doc_path, doc_hash_record
from org_layer import organization_drift_failures
from agent_block_lessons import resolve_fixed_lesson
from agent_global_lessons import state_home, write_retrospective_candidate
from agent_runtime_session import (
    FINISHED_SUFFIX,
    record_session_close,
    runtime_session,
)
from agent_skill_catalog import canonical_skill_ids
from agent_finish_check_steps import (
    check_preflight_vibeguard,
    check_read_only_execution,
    check_request_intake,
    check_required_gates,
    reconcile_failed_gate,
    revalidate_project_memory_closeout,
    enforce_review_hook_attestation,
    read_preflight,
    resolve_paths,
    route_gate_capsule_binding_failures,
)
from agent_finish_common import (
    add_gate_signal,
    display_signal,
    requires_retrospective,
    write_json,
)
from agent_finish_final_checks import run_final_checks
from agent_gate_evidence import (
    incomplete_gate_evidence_failures,
    merge_gate_evidence_from_ledger,
)
from agent_hq_report import emit_hq_report_for_finish
from agent_finish_evidence import write_run_finish
from agent_repair_ledger import failure_signature, finish_policy_groups, record_failure_checkpoints
from agent_review_attestation import REVIEW_HOOK_GATE
from agent_skill_backlog import skill_backlog_notice
from agent_skill_followup import skill_followup_failures
from support.git_read_scope import invalidate_worktree_reads
from support.native_probe_transport import NativeProbe
from workflow_effect_policy import route_minimum_effect


def build_parser(moru_root: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check route gate evidence, validation, diff hygiene, and VibeGuard."
    )
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--rules", type=Path, default=moru_root)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--allow-vibeguard-review",
        help="required reason when final VibeGuard is not Ready",
    )
    return parser


def build_result(
    *,
    moru_root: Path,
    project: Path,
    rules: Path,
    evidence_path: Path,
    args: argparse.Namespace,
    preflight: dict[str, Any],
    required_gates: list[str],
    gate_evidence: dict[str, str],
    gate_signals: list[dict[str, str]],
    missed_gates: list[str],
    gate_evidence_ledger: dict[str, Any],
    delegation_plan: dict[str, Any],
    grill_me_required: bool,
    retrospective_required: bool,
    validate: dict[str, Any],
    diff_check: dict[str, Any],
    vibeguard: dict[str, Any],
    retrospective_lesson: dict[str, Any],
    skill_followup: list[str],
    failures: list[str],
) -> dict[str, Any]:
    route = preflight.get("route") or {}
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "moru_root": str(moru_root),
        "project": str(project),
        "rules": str(rules),
        "preflight_evidence": str(evidence_path),
        "request_intake": preflight.get("request_intake") or {},
        "execution_mode": preflight.get("execution_mode") or {},
        "request_classification": route.get("request_classification") or {},
        "required_gates": required_gates,
        "gate_evidence": gate_evidence,
        "gate_evidence_ledger": gate_evidence_ledger,
        "gate_signals": gate_signals,
        "missed_gates": missed_gates,
        "agent_delegation_plan": delegation_plan,
        "grill_me_required": grill_me_required,
        "question_drill_required": grill_me_required,
        "retrospective_required": retrospective_required,
        "allow_vibeguard_review": args.allow_vibeguard_review,
        "validate": validate,
        "diff_check": diff_check,
        "vibeguard": vibeguard,
        "retrospective_lesson": retrospective_lesson,
        "skill_followup": {
            "pending": bool(skill_followup),
            "failures": skill_followup,
        },
        "failures": failures,
    }


def _finish_console_request(output_path, required_gates, overall, result):
    if (type(required_gates) is not list or any(type(gate) is not str for gate in required_gates)
            or type(result.get("retrospective_required")) is not bool or type(overall) is not str):
        return None
    signals = result.get("gate_signals")
    keys = ("gate", "signal", "status")
    if type(signals) is not list or any(
        type(row) is not dict or any(type(row.get(key)) is not str for key in keys) for row in signals
    ):
        return None
    vig, diff, lesson = [result.get(key) or {} for key in
                         ("vibeguard", "diff_check", "retrospective_lesson")]
    if any(type(section) is not dict for section in (vig, diff, lesson)):
        return None
    review_note = vig.get("review_note") or ""
    diff_note = diff.get("review_note", "")
    if type(review_note) is not str or type(diff_note) is not str:
        return None
    lesson_text = None
    if lesson.get("created"):
        lesson_text = str(lesson.get("relative_path"))
    elif result["retrospective_required"]:
        lesson_text = str(lesson.get("reason", "not_created"))
    return {
        "path": str(output_path), "required_gates": required_gates, "gates_repr": repr(required_gates),
        "overall": overall, "retrospective_required": result["retrospective_required"],
        "review_note": review_note, "diff_note": diff_note if diff.get("skipped") and "Git" in diff_note else "",
        "lesson": lesson_text, "signals": [{key: row[key] for key in keys} for row in signals],
    }


def print_result(output_path: Path, required_gates: list[str], overall: str, result: dict[str, Any]) -> None:
    backlog_line = None
    if NativeProbe.available():
        request = _finish_console_request(output_path, required_gates, overall, result)
        if request is not None:
            backlog_line = skill_backlog_notice(state_home())
            request["backlog"] = backlog_line
            reply = NativeProbe.request("--completion-probe", "finish-console-report", request)
            if reply is not None and set(reply) == {"lines"}:
                lines = reply["lines"]
                if (type(lines) is list and len(lines) >= 6
                        and all(type(line) is str for line in lines)
                        and lines[0] == f"Finish evidence: {output_path}"
                        and len(lines) > len(request["signals"])
                        and lines[-len(request["signals"]) - 1] == "Gate signals:"):
                    for line in lines:
                        print(line)
                    return
    print(f"Finish evidence: {output_path}")
    print(f"Required gates: {required_gates}")
    print(f"VibeGuard overall: {overall}")
    # Failure repair and successful-task reflection are separate. A route may
    # omit reflection (including older pinned runs); never invent its evidence.
    print(
        "Failure retrospective required: "
        f"{str(result['retrospective_required']).lower()}"
    )
    if note := (result.get("vibeguard") or {}).get("review_note"):
        print("VibeGuard review note: " + note)
    diff = result.get("diff_check") or {}
    if diff.get("skipped") and "Git" in diff.get("review_note", ""):
        print("Git diff check skipped: " + diff["review_note"])
    retrospective = "retrospective check"
    if retrospective not in required_gates:
        print("Closeout retrospective: not required by this run's route")
    elif (any(signal.get("gate") == retrospective and signal.get("signal") == "SUCCESS"
              for signal in result.get("gate_signals", []))
          and not any(signal.get("gate") == "gate evidence policy" and signal.get("signal") == "FAIL"
                      for signal in result.get("gate_signals", []))):
        print("Closeout retrospective: recorded by the required `retrospective check` gate")
    else:
        print("Closeout retrospective: required, no successful check recorded")
    lesson = result.get("retrospective_lesson") or {}
    if lesson.get("created"):
        print(f"Retrospective lesson candidate: {lesson.get('relative_path')}")
    elif result["retrospective_required"]:
        print(f"Retrospective lesson candidate: {lesson.get('reason', 'not_created')}")
    # Finish is where a run's learning is judged, and until now it judged only
    # the candidate this run raised. A queue drained by nobody is the other half
    # of the same question, so closeout says how much is waiting.
    if backlog_line is None:
        backlog_line = skill_backlog_notice(state_home())
    if backlog_line:
        print(backlog_line)
    print("Gate signals:")
    for gate_signal in result["gate_signals"]:
        print(
            f"- {display_signal(gate_signal['signal'])} | gate: {gate_signal['gate']} | "
            f"status: {gate_signal['status']}"
        )


def _retrospective_decision_local(
    missed_gates: list[str], gate_policy_failures: list[str], failures: list[str],
) -> tuple[bool, bool, list[str]]:
    repair_required = [f for f in failures if not _is_intrinsic_analysis_workspace_drift(f)]
    retro = requires_retrospective(missed_gates, gate_policy_failures, repair_required)
    stale_review_only = bool(
        failures
        and all(
            f in {
                "review hook attestation project worktree binding is stale",
                "review hook attestation rules worktree binding is stale",
                "missing required gate evidence: review hook",
            }
            for f in failures
        )
        and any("binding is stale" in f for f in failures)
    )
    if stale_review_only and not gate_policy_failures and set(missed_gates) <= {"review hook"}:
        retro = False
    drifted = sorted({
        f.split(": ", 1)[1] for f in failures if f.startswith(_DRIFT_PREFIXES) and ": " in f
    })
    return retro, stale_review_only, drifted


def process_failure_learning(
    *,
    preflight: dict[str, Any],
    missed_gates: list[str],
    gate_policy_failures: list[str],
    gate_signals: list[dict[str, str]],
    failures: list[str],
    rules: Path | None = None,
    evidence_path: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    expected_retro, expected_stale, expected_drifted = _retrospective_decision_local(
        missed_gates, gate_policy_failures, failures,
    )
    reply = NativeProbe.request("--completion-probe", "finish-retrospective-decision", {
        "missed_gates": list(missed_gates),
        "gate_policy_failures": list(gate_policy_failures),
        "failures": list(failures),
    })
    if (
        isinstance(reply, dict)
        and set(reply) == {"retrospective_required", "stale_review_only", "drifted_required_docs"}
        and reply["retrospective_required"] is expected_retro
        and reply["stale_review_only"] is expected_stale
        and reply["drifted_required_docs"] == expected_drifted
    ):
        retrospective_required = reply["retrospective_required"]
        drifted_docs = reply["drifted_required_docs"]
    else:
        retrospective_required = expected_retro
        drifted_docs = expected_drifted
    if drifted_docs:
        failures.append(_required_doc_drift_recovery(
            rules or Path("."), failures, evidence_path=evidence_path, preflight=preflight))
    lesson = write_retrospective_candidate(
        {
            "missed_gates": missed_gates,
            "gate_signals": gate_signals,
            "retrospective_required": retrospective_required,
            "occurrence_id": str(preflight.get("agent_run_id") or ""),
        }
    )
    return retrospective_required, lesson


def _is_intrinsic_analysis_workspace_drift(failure: str) -> bool:
    """Separate stale analysis evidence from a runtime defect or write bypass."""

    return (
        failure.startswith("read-only execution was declared but the ")
        and " root changed after start; " in failure
        and "the analysis route is intrinsically read-only; wait for concurrent writers "
        "to settle, then rerun start and finish with refreshed workspace fingerprints"
        in failure
    )


def _report_finish_failures(
    *,
    failures: list[str],
    gate_policy_failures: list[str],
    required_gates: list[str],
    missed_gates: list[str],
    gate_evidence: dict[str, str],
    evidence_path: Path,
    preflight: dict[str, Any],
    pending_closeout: bool = False,
) -> int:
    from workflow_core_profile import emit_finish_compact_verdict

    if not failures:
        return emit_finish_compact_verdict(0, missed_gates, failures)
    exit_code = 3 if pending_closeout else 1
    try:
        groups = finish_policy_groups(
            [gate for gate in required_gates if gate_evidence.get(gate, "").strip()],
            gate_policy_failures,
        )
        checkpoint_signatures = {
            gate: failure_signature([f"missing required gate evidence: {gate}"])
            for gate in missed_gates
        }
        for gate, gate_failures in groups:
            checkpoint_signatures[gate] = failure_signature(gate_failures)
        checkpoint_signatures["finish"] = failure_signature(failures)
        rejected = [gate for gate, _ in groups]
        checkpoints = [*missed_gates, *rejected, "finish"]
        reply = NativeProbe.request("--completion-probe", "finish-failure-plan", {
            "pending_closeout": pending_closeout, "missed": missed_gates, "rejected": rejected,
        })
        if (isinstance(reply, dict) and type(reply.get("exit_code")) is int
                and reply == {"exit_code": exit_code, "checkpoints": checkpoints}):
            exit_code, checkpoints = reply["exit_code"], reply["checkpoints"]
        record_failure_checkpoints(
            evidence_path=evidence_path,
            preflight=preflight,
            checkpoints=checkpoints,
            signature=checkpoint_signatures["finish"],
            checkpoint_signatures=checkpoint_signatures,
        )
    except (OSError, ValueError):
        pass
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    return emit_finish_compact_verdict(exit_code, missed_gates, failures)


def process_skill_followup(
    *,
    preflight: dict[str, Any],
    gate_signals: list[dict[str, str]],
    failures: list[str],
    gate_evidence_ledger: dict[str, Any] | None = None,
) -> list[str]:
    """Block only a clean finish whose current occurrence needs follow-up."""

    if failures:
        return []
    try:
        pending = skill_followup_failures(
            state_root=state_home(),
            preflight=preflight,
            gate_evidence_ledger=gate_evidence_ledger,
        )
    except (OSError, ValueError):
        pending = None
    if pending == []:
        return []
    count = None if pending is None else len(pending)
    if pending is None:
        pending = ["skill follow-up state unavailable"]
    # Keep candidate identifiers local. The probe refers to diagnostics by position.
    expected = [
        {"gate": "skill learning follow-up", "signal": "FAIL", "status": "failed",
         "evidence": failure if count is None else index}
        for index, failure in enumerate(pending)
    ]
    reply = NativeProbe.request("--completion-probe", "finish-skill-followup", {"pending_count": count})
    if (isinstance(reply, dict) and reply == {"signals": expected}
            and (count is None or all(type(row["evidence"]) is int for row in reply["signals"]))):
        expected = reply["signals"]
    for row, failure in zip(expected, pending):
        gate_signals.append({**row, "evidence": failure})
        failures.append(failure)
    return pending


def process_closeout_learning(
    *,
    preflight: dict[str, Any],
    missed_gates: list[str],
    gate_policy_failures: list[str],
    gate_signals: list[dict[str, str]],
    failures: list[str],
    rules: Path | None = None,
    gate_evidence_ledger: dict[str, Any] | None = None,
    evidence_path: Path | None = None,
) -> tuple[bool, dict[str, Any], list[str]]:
    """Keep failure learning and successful closeout follow-up in one boundary."""

    retrospective_required, retrospective_lesson = process_failure_learning(
        preflight=preflight,
        missed_gates=missed_gates,
        gate_policy_failures=gate_policy_failures,
        gate_signals=gate_signals,
        failures=failures,
        rules=rules,
        evidence_path=evidence_path,
    )
    skill_followup = process_skill_followup(
        preflight=preflight,
        gate_signals=gate_signals,
        failures=failures,
        gate_evidence_ledger=gate_evidence_ledger,
    )
    return retrospective_required, retrospective_lesson, skill_followup


def record_session_finished(project: Path, session: dict[str, Any]) -> None:
    """Leave a per-session record that this session finished cleanly.

    `finish.json` is one shared file. A later finish -- another runtime, another
    session, a re-verification run -- overwrites it, which erases the proof that
    *this* session completed and leaves the Claude Stop gate blocking work that
    was properly finished. Stamping the session was not enough on its own; the
    record has to be one that a later run cannot clobber.
    """
    record_session_close(project, session, FINISHED_SUFFIX)


def effective_read_only(
    preflight: dict[str, Any],
    route: dict[str, Any],
) -> bool:
    command = str(route.get("command") or "")
    declared = bool((preflight.get("execution_mode") or {}).get("read_only"))
    expected_floor = route_minimum_effect(command)
    expected = declared or expected_floor == "read"
    reply = NativeProbe.request("--completion-probe", "finish-read-only-mode", {
        "command": command, "declared_read_only": declared,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"route_minimum_effect", "read_only"}
        and reply["route_minimum_effect"] == expected_floor
        and reply["read_only"] is expected
    ):
        return reply["read_only"]
    return expected


_DRIFT_PREFIXES = (
    "execution capsule required doc size changed: ",
    "execution capsule required doc hash changed: ",
)


def _required_doc_drift_recovery(
    rules: Path,
    failures: list[str],
    *,
    evidence_path: Path | None = None,
    preflight: dict[str, Any] | None = None,
) -> str:
    """Name the receipt fields the validator actually requires, with their values.

    The previous text asked for `repair_evidence` and `resume_checkpoint`, which
    the receipt validator never reads, so an agent that followed it exactly could
    never clear the drift and reasonably concluded the check was unsatisfiable.
    The four fields below are the ones that are read. The final bytes are
    computed here, and the baseline comes from the same snapshot record the
    failure compared against, so recovery depends on neither the validator
    source nor a manual dig through the preflight or capsule.
    """

    drifted = sorted(
        {
            failure.split(": ", 1)[1]
            for failure in failures
            if failure.startswith(_DRIFT_PREFIXES) and ": " in failure
        }
    )
    lines = [
        "required-doc drift recovery: record one documentation SUCCESS entry per required "
        "doc with the exact route-relative required doc target. Use decision=updated when "
        "this run intentionally changed the document. Use decision=unchanged when another "
        "session changed it while this run was working: re-read the document at its current "
        "bytes first, and say why the work still conforms. Do not claim decision=updated for "
        "a change this run did not make. A document this route already lists as required "
        "needs the receipt fields artifact_receipt_version=1, baseline_sha256 (the snapshot "
        "hash this failure compared against), final_sha256 and final_size_bytes (the current "
        "bytes); all three values are reported below. A document outside this route's required_docs instead needs "
        "repair_evidence and resume_checkpoint: run repair-verify for the actual failed "
        "checkpoint first. Either way this binds the verified final document without "
        "bypassing the snapshot check"
    ]
    documents = []
    for relative in drifted:
        baseline = (
            required_doc_baseline_sha256(evidence_path, preflight, relative)
            if evidence_path is not None and preflight is not None
            else None
        )
        baseline_text = (
            f"baseline_sha256={baseline}"
            if baseline
            else "baseline_sha256 unavailable (no trusted snapshot record for this "
            "document; a receipt cannot bind without one)"
        )
        current = _current_doc_record(rules, relative)
        documents.append({
            "path": relative, "baseline": baseline or None,
            "current": {key: current[key] for key in ("sha256", "size_bytes")} if current else None,
        })
        if current:
            lines.append(
                f"required-doc drift recovery for {relative}: {baseline_text} "
                f"final_sha256={current['sha256']} "
                f"final_size_bytes={current['size_bytes']}"
            )
        else:
            # Naming the document still matters when its bytes cannot be read:
            # the agent needs to know which receipt to record even if it has to
            # compute the values itself.
            lines.append(
                f"required-doc drift recovery for {relative}: {baseline_text}; current "
                "bytes are unreadable from the rules root, so compute final_sha256 and "
                "final_size_bytes from the document itself"
            )
    if documents:
        reply = NativeProbe.request("--completion-probe", "finish-drift-receipts", {"documents": documents})
        if isinstance(reply, dict) and reply == {"lines": lines[1:]}:
            return "; ".join([lines[0], *reply["lines"]])
    return "; ".join(lines)


def _current_doc_record(rules: Path, relative: str) -> dict[str, Any] | None:
    # The containment check compares resolved paths, so a caller that passed a
    # relative rules root would see every doc "escape" it and lose the byte
    # values this guidance exists to hand over.
    try:
        return doc_hash_record(relative, contained_doc_path(rules.resolve(), relative))
    except (OSError, ValueError):
        return None


def _validated_gate_evidence(
    *,
    route: dict[str, Any],
    project: Path,
    rules: Path,
    evidence_path: Path,
    failures: list[str],
) -> tuple[dict[str, str], dict[str, Any]]:
    gate_evidence, ledger = merge_gate_evidence_from_ledger(
        route=route,
        evidence_path=evidence_path,
    )
    failures.extend(incomplete_gate_evidence_failures(ledger))
    if "tests" in gate_evidence and ledger.get("has_observed_test_attempt"):
        from agent_next_action import pending_observed_batch

        count, batch = pending_observed_batch(project, rules, evidence_path)
        first = batch[0] if count else None
        failure = (f"tests verification has {count} pending targets; "
                   f"run the next verification batch (first: {first})") if count else None
        reply = NativeProbe.request("--completion-probe", "finish-pending-verification", {
            "count": count, "first": first,
        })
        if (isinstance(reply, dict) and reply.get("withdraw") is bool(count)
                and reply == {"withdraw": bool(count), "failure": failure}):
            failure = reply["failure"]
        if failure is not None:
            gate_evidence.pop("tests")
            failures.append(failure)
    enforce_review_hook_attestation(
        route=route,
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        gate_evidence=gate_evidence,
        gate_evidence_ledger=ledger,
        failures=failures,
    )
    if _no_change_test_exemption(route, project, evidence_path, gate_evidence, ledger):
        ledger["tests_not_applicable"] = True
        return gate_evidence, ledger
    from agent_observed_tests import enforce_observed_test_execution

    enforce_observed_test_execution(
        route=route,
        project=project,
        evidence_path=evidence_path,
        gate_evidence=gate_evidence,
        gate_evidence_ledger=ledger,
        failures=failures,
    )
    return gate_evidence, ledger


def _no_change_test_exemption(route, project, evidence_path, gate_evidence, ledger) -> bool:
    route_has_tests = "tests" in (route.get("gates") or [])
    tests_in_evidence = "tests" in gate_evidence
    has_observed = bool(ledger.get("has_observed_test_attempt"))
    tests_has_errors = any(
        "tests" in (ledger.get(field) or {})
        for field in ("failed_gates", "invalid_statuses", "missing_fields")
    )
    review_in_evidence = REVIEW_HOOK_GATE in gate_evidence
    review_valid = (ledger.get("review_attestation") or {}).get("valid") is True
    fields = (ledger.get("entry_fields") or {}).get(REVIEW_HOOK_GATE) or {}
    review_scope = str(fields.get("review_scope") or "")
    expected_eligible = (
        route_has_tests and not tests_in_evidence and not has_observed and not tests_has_errors
        and review_in_evidence and review_valid and review_scope == "no-change"
    )
    reply = NativeProbe.request("--completion-probe", "finish-no-change-exemption", {
        "route_has_tests": route_has_tests,
        "tests_in_evidence": tests_in_evidence,
        "has_observed_test_attempt": has_observed,
        "tests_has_ledger_errors": tests_has_errors,
        "review_hook_in_evidence": review_in_evidence,
        "review_attestation_valid": review_valid,
        "review_scope": review_scope,
    })
    eligible = (
        reply["eligible"]
        if isinstance(reply, dict) and set(reply) == {"eligible"} and reply["eligible"] is expected_eligible
        else expected_eligible
    )
    if not eligible:
        return False
    from agent_hook_runtime import git_status
    from agent_review_hook import _verified_no_change_scope

    args = argparse.Namespace(project=project, evidence=evidence_path, review_path=[])
    return _verified_no_change_scope(args, git_status(project)[0])


def _revalidate_review_attestation_after_final_checks(
    route: dict[str, Any],
    project: Path,
    rules: Path,
    evidence_path: Path,
    gate_evidence: dict[str, str],
    gate_evidence_ledger: dict[str, Any],
    missed_gates: list[str],
    gate_signals: list[dict[str, str]],
    failures: list[str],
) -> None:
    """Close drift between the initial gate merge and the final checks."""

    if REVIEW_HOOK_GATE not in gate_evidence:
        return
    enforce_review_hook_attestation(
        route=route,
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        gate_evidence=gate_evidence,
        gate_evidence_ledger=gate_evidence_ledger,
        failures=failures,
    )
    if REVIEW_HOOK_GATE in gate_evidence:
        return
    missed_gates.append(REVIEW_HOOK_GATE)
    reconcile_failed_gate(
        gate_signals,
        REVIEW_HOOK_GATE,
        "review attestation no longer matched after the final checks",
    )


def main() -> int:
    moru_root = Path(__file__).resolve().parents[1]
    args = build_parser(moru_root).parse_args()
    worker_error = _apply_worker_evidence_boundary(args)
    if worker_error:
        print(f"FAIL: {worker_error}", file=sys.stderr)
        return 2
    project, rules, evidence_path, output_path = resolve_paths(args)
    failures: list[str] = []
    preflight = read_preflight(evidence_path, failures, project=project)
    route = preflight.get("route") or {}
    delegation_plan = read_delegation_plan(project)
    (
        gate_evidence,
        gate_evidence_ledger,
        gate_signals,
        required_gates,
        missed_gates,
        gate_policy_failures,
        grill_me_required,
    ) = _evaluate_route_gates(
        route=route,
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        preflight=preflight,
        delegation_plan=delegation_plan,
        failures=failures,
    )
    read_only = effective_read_only(preflight, route)
    check_preflight_vibeguard(preflight, failures, read_only=read_only)
    check_read_only_execution(
        preflight,
        project,
        failures,
        read_only=read_only,
        intrinsically_read_only=route.get("command") == "analysis",
    )
    failures.extend(organization_drift_failures(route.get("organization")))
    validate, diff_check, vibeguard, overall = run_final_checks(
        moru_root,
        project,
        rules,
        args.allow_vibeguard_review,
        gate_signals,
        failures,
        read_only=read_only,
        intrinsically_read_only=route.get("command") == "analysis",
    )
    # The final checks ran validators and VibeGuard after the first
    # attestation read. Everything from here on -- the revalidation below and
    # the closing checkpoint -- must see what they left, so no worktree answer
    # from before them may stand in.
    invalidate_worktree_reads()
    _revalidate_review_attestation_after_final_checks(
        route, project, rules, evidence_path, gate_evidence,
        gate_evidence_ledger, missed_gates, gate_signals, failures,
    )
    revalidate_project_memory_closeout(route, project, gate_evidence, gate_signals, failures, gate_policy_failures)
    retrospective_required, retrospective_lesson, skill_followup = process_closeout_learning(
        preflight=preflight,
        missed_gates=missed_gates,
        gate_policy_failures=gate_policy_failures,
        gate_signals=gate_signals,
        failures=failures,
        rules=rules,
        gate_evidence_ledger=gate_evidence_ledger,
        evidence_path=evidence_path,
    )

    result = build_result(
        moru_root=moru_root,
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        args=args,
        preflight=preflight,
        required_gates=required_gates,
        gate_evidence=gate_evidence,
        gate_signals=gate_signals,
        missed_gates=missed_gates,
        gate_evidence_ledger=gate_evidence_ledger,
        delegation_plan=delegation_plan,
        grill_me_required=grill_me_required,
        retrospective_required=retrospective_required,
        validate=validate,
        diff_check=diff_check,
        vibeguard=vibeguard,
        retrospective_lesson=retrospective_lesson,
        skill_followup=skill_followup,
        failures=failures,
    )
    # Stamp the producing session so the Stop gate can tell a finish from this
    # session apart from one this project happens to have on disk. Only a clean
    # finish counts; recording a failed run would let it satisfy the gate.
    if not failures:
        result["runtime_session"] = runtime_session()
    write_run_finish(write_json, output_path, project, preflight, result, failures)
    if not failures:
        record_session_finished(project, result["runtime_session"])
    print_result(output_path, required_gates, overall, result)
    if not failures:
        # A clean finish whose retrospective names the recurring lesson it
        # fixed retires that lesson, so it stops surfacing at start.
        if resolved := resolve_fixed_lesson(gate_evidence_ledger, preflight):
            print(f"Retrospective lesson resolved: {resolved}")
        emit_hq_report_for_finish(project, preflight, gate_signals)

    return _report_finish_failures(
        failures=failures,
        gate_policy_failures=gate_policy_failures,
        required_gates=required_gates,
        missed_gates=missed_gates,
        gate_evidence=gate_evidence,
        evidence_path=evidence_path,
        preflight=preflight,
        pending_closeout=bool(skill_followup),
    )


def _evaluate_route_gates(
    *,
    route: dict,
    project: Path,
    rules: Path,
    evidence_path: Path,
    preflight: dict,
    delegation_plan: dict | None,
    failures: list[str],
) -> tuple:
    """Run the route's gate-evidence checks and return their combined state."""

    gate_evidence, gate_evidence_ledger = _validated_gate_evidence(
        route=route,
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        failures=failures,
    )
    gate_signals: list[dict[str, str]] = []
    gate_route = route
    if gate_evidence_ledger.get("tests_not_applicable"):
        add_gate_signal(gate_signals, "SUCCESS", "tests", "not applicable", "verified no-change review")
        remaining = [gate for gate in route["gates"] if gate != "tests"]
        reply = NativeProbe.request("--completion-probe", "finish-exempt-route", {
            "gates": route["gates"], "tests_not_applicable": gate_evidence_ledger["tests_not_applicable"],
        })
        if isinstance(reply, dict) and reply == {"gates": remaining, "signal": gate_signals[0]}:
            remaining = reply["gates"].copy()
            gate_signals[0] = reply["signal"].copy()
        gate_route = {**route, "gates": remaining}
    required_gates, missed_gates, gate_policy_failures = check_required_gates(
        gate_route,
        gate_evidence,
        gate_signals,
        failures,
        delegation_plan,
        allowed_skill_ids=canonical_skill_ids(project, rules),
        project=project,
    )

    def bind_capsule(intake):
        capsule_binding_failures = route_gate_capsule_binding_failures(
            route, project, rules, evidence_path, gate_evidence, gate_evidence_ledger, intake=intake,
        )
        for failure in capsule_binding_failures:
            add_gate_signal(gate_signals, "FAIL", "execution capsule", "failed", failure)
            failures.append(failure)
        gate_policy_failures.extend(capsule_binding_failures)

    grill_me_required = check_request_intake(
        route, preflight.get("request_intake") or {}, route.get("request_classification") or {},
        gate_evidence, gate_signals, missed_gates, failures, bind_capsule=bind_capsule,
    )
    return (
        gate_evidence,
        gate_evidence_ledger,
        gate_signals,
        required_gates,
        missed_gates,
        gate_policy_failures,
        grill_me_required,
    )


def _apply_worker_evidence_boundary(args: argparse.Namespace) -> str:
    parent_readonly = os.environ.get("MORU_PARENT_EVIDENCE_READONLY", "")
    expected = os.environ.get("MORU_WORKER_EVIDENCE", "")
    expected_path = Path(expected).expanduser().resolve() if expected else None
    actual_str = str(args.evidence.resolve()) if args.evidence else None
    expected_str = str(expected_path) if expected_path is not None else ""
    must_fail = parent_readonly == "1" or (
        bool(expected_str) and actual_str is not None and actual_str != expected_str
    )
    reply = NativeProbe.request("--completion-probe", "finish-worker-boundary", {
        "parent_readonly": parent_readonly,
        "expected_evidence": expected_str,
        "actual_evidence": actual_str,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error", "evidence"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
        and (not reply["ok"] or not expected_str or reply["evidence"] == expected_str)
    ):
        if not reply["ok"]:
            return reply["error"]
        if expected_path is not None:
            args.evidence = expected_path
        return ""
    if parent_readonly == "1":
        return "reusable worker capsule cannot run a finish check against parent evidence"
    if expected_path is None:
        return ""
    if args.evidence and args.evidence.resolve() != expected_path:
        return "worker finish check must use the launcher-issued isolated evidence path"
    args.evidence = expected_path
    return ""


if __name__ == "__main__":
    sys.exit(main())
