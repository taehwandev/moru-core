"""Step functions for Moru Core finish checks."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from agent_delegation_plan import validate_delegation_plan_evidence
from agent_execution_capsule import capsule_path_for_evidence, read_execution_capsule
from agent_execution_capsule_state import (
    execution_capsule_binding_fingerprint,
    git_states_for_paths,
    is_sha256,
    preflight_snapshot_binding_fingerprint,
)
from agent_execution_capsule_validation import (
    validate_preflight_snapshot,
    validate_source_docs_binding,
)
from agent_finish_common import add_gate_signal, append_unique
from agent_finish_gate_policy import SOURCE_DOCS_GATE, validate_gate_evidence
from agent_finish_gate_learning_validators import retrospective_memory_failures
from agent_finish_documentation import documented_required_doc_updates
from agent_review_attestation import REVIEW_HOOK_GATE, ReviewAttestation
from agent_route_state import preflight_evidence_sha256, request_fingerprint, route_fingerprint
from workflow_common import QUESTION_ROUTE_COMMANDS
from workflow_request import (
    classified_route_block_reason,
    classification_evidence_allows_command_work,
    classification_evidence_requires_clarification,
)
from workflow_request_patterns import GRILL_ME_REQUEST_PATTERNS
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


LEGACY_GRILL_ME_FLAGS = (
    "grill_me: true",
    "grill_me true",
    "question_drill: true",
    "question_drill true",
)
GRILL_ME_EVIDENCE_GATES = (
    "grill-me if needed",
    "grill-me",
    "question drill if needed",
    "ask blockers",
    "question drill",
    "clarification drill",
)


def enforce_review_hook_attestation(
    *,
    route: dict[str, Any],
    project: Path,
    rules: Path,
    evidence_path: Path,
    gate_evidence: dict[str, str],
    gate_evidence_ledger: dict[str, Any],
    failures: list[str],
) -> None:
    """Remove a ledger-only review success unless the real hook attested it."""

    if REVIEW_HOOK_GATE not in (route.get("gates") or []):
        return
    if REVIEW_HOOK_GATE not in gate_evidence:
        return
    entry_fields = (gate_evidence_ledger.get("entry_fields") or {}).get(
        REVIEW_HOOK_GATE, {}
    )
    source = (gate_evidence_ledger.get("sources") or {}).get(REVIEW_HOOK_GATE, "")
    attestation_failures = ReviewAttestation.failures(
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        route=route,
        ledger_fields=entry_fields,
        ledger_source=source,
    )
    gate_evidence_ledger["review_attestation"] = {
        "valid": not attestation_failures,
        "failures": attestation_failures,
    }
    if not attestation_failures:
        return
    gate_evidence.pop(REVIEW_HOOK_GATE, None)
    failures.extend(attestation_failures)


def resolve_paths(args: argparse.Namespace) -> tuple[Path, Path, Path, Path]:
    project = args.project.resolve()
    rules = args.rules.resolve()
    evidence_path = (
        args.evidence.resolve()
        if args.evidence
        else project_state_dir_target(project) / "preflight.json"
    )
    output_path = (
        args.output.resolve()
        if args.output
        else project_state_dir_target(project) / "finish.json"
    )
    return project, rules, evidence_path, output_path


def read_preflight(evidence_path: Path, failures: list[str], *, project: Path | None = None) -> dict[str, Any]:
    if not evidence_path.exists():
        failures.append(f"missing preflight evidence at {evidence_path}")
        return {}
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        failures.append(f"preflight evidence is not valid JSON: {error}")
        return {}
    if project is not None:
        from agent_work_completion import work_completion_failures

        failures.extend(work_completion_failures(project, evidence_path))
    return preflight


def project_memory_closeout_failures(route: dict[str, Any], gate_evidence: dict[str, str], project: Path) -> list[str]:
    """Recheck mutable memory with the initial gate's policy, without writing it."""
    if "project_memory_contract" not in route or "retrospective check" not in (route.get("gates") or []):
        return []
    evidence = gate_evidence.get("retrospective check", "")
    if not evidence:
        return []  # Initial gate validation owns missing-gate reporting.
    return retrospective_memory_failures(
        evidence,
        contract=str(route.get("retrospective_contract") or "legacy"),
        memory_contract=route["project_memory_contract"],
        project=project,
        scope=str(route.get("command") or "all"),
    )


def reconcile_failed_gate(
    signals: list[dict[str, str]], target: str, evidence: str
) -> None:
    """Replace all stale signals in place after a final freshness rejection."""
    known = (REVIEW_HOOK_GATE, "retrospective check")
    gates = [row.get("gate") for row in signals]
    reply = NativeProbe.request("--completion-probe", "finish-reconcile-signals", {
        "target": target,
        "gates": [gate if gate in known else "other" for gate in gates],
    })
    # Never let an adapter retain a revoked success or discard another gate.
    if type(reply) is dict and reply.keys() == {"keep", "replacement"}:
        keep = reply["keep"]
        replacement = reply["replacement"]
        if (
            type(keep) is list and len(keep) == len(signals)
            and all(flag is (gate != target) for flag, gate in zip(keep, gates))
            and replacement == {"gate": target, "signal": "FAIL", "status": "failed"}
        ):
            signals[:] = [row for row, retain in zip(signals, keep) if retain]
            add_gate_signal(signals, replacement["signal"], target, replacement["status"], evidence)
            return
    signals[:] = [row for row in signals if row.get("gate") != target]
    add_gate_signal(signals, "FAIL", target, "failed", evidence)


def revalidate_project_memory_closeout(
    route: dict[str, Any],
    project: Path,
    gate_evidence: dict[str, str],
    gate_signals: list[dict[str, str]],
    failures: list[str],
    gate_policy_failures: list[str],
) -> None:
    """Replace a stale success signal when the final memory read fails."""
    memory_failures = project_memory_closeout_failures(route, gate_evidence, project)
    if not memory_failures:
        return
    failures.extend(error for error in memory_failures if error not in failures)
    gate_policy_failures.extend(error for error in memory_failures if error not in gate_policy_failures)
    reconcile_failed_gate(gate_signals, "retrospective check", "; ".join(memory_failures))


def _required_signals(present: list[bool]) -> list[list[str]]:
    expected = [["SUCCESS", "executed"] if flag else ["FAIL", "missed"] for flag in present]
    if not present or len(present) > 256:
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "finish-required-signals", {"present": present})
    except (OSError, ValueError, RuntimeError):
        return expected
    if type(reply) is dict and reply == {"signals": expected}:
        return reply["signals"]
    return expected


def check_required_gates(
    route: dict[str, Any],
    gate_evidence: dict[str, str],
    gate_signals: list[dict[str, str]],
    failures: list[str],
    delegation_plan: dict[str, Any] | None = None,
    *,
    allowed_skill_ids: set[str] | None = None,
    project: Path | None = None,
) -> tuple[list[str], list[str], list[str]]:
    required_gates = route.get("gates") or []
    if not required_gates:
        failures.append("preflight evidence is missing route gates")
    missed_gates: list[str] = []
    gate_policy_failures = validate_gate_evidence(
        gate_evidence,
        required_gates,
        route=route,
        allowed_skill_ids=allowed_skill_ids,
        project=project, missing=missed_gates,
    )
    evidence_rows = [gate_evidence.get(gate, "") for gate in required_gates]
    signals = _required_signals([bool(row) for row in evidence_rows])
    for gate, evidence, (signal, status) in zip(required_gates, evidence_rows, signals):
        add_gate_signal(gate_signals, signal, gate, status, evidence or "missing evidence")

    if missed_gates:
        failures.append("missing required gate evidence: " + ", ".join(missed_gates))

    gate_policy_failures.extend(
        validate_delegation_plan_evidence(required_gates, gate_evidence, delegation_plan or {}, project=project)
    )
    for failure in gate_policy_failures:
        add_gate_signal(gate_signals, "FAIL", "gate evidence policy", "failed", failure)
        failures.append(failure)
    return required_gates, missed_gates, gate_policy_failures


@dataclass
class _IntakeCheck:
    """Share only the wire data for one binding probe, never a policy decision."""

    payload: dict
    attempted: bool = False
    reply: dict | None = None


def route_gate_capsule_binding_failures(
    route: dict[str, Any],
    project: Path,
    rules: Path,
    evidence_path: Path,
    gate_evidence: dict[str, str],
    gate_evidence_ledger: dict[str, Any],
    *,
    intake: _IntakeCheck | None = None,
) -> list[str]:
    """Bind every completed gate to one capsule and validate source docs when required."""

    required_gates = [str(gate) for gate in (route.get("gates") or [])]
    if not required_gates:
        return []
    capsule = read_execution_capsule(capsule_path_for_evidence(evidence_path))
    preflight = read_preflight(evidence_path, failures=[])
    snapshot = preflight.get("execution_snapshot") if isinstance(preflight, dict) else None
    capsule_binding = _current_execution_capsule_binding(
        capsule, route=route, preflight=preflight, evidence_path=evidence_path,
    )
    snapshot_binding = _current_preflight_snapshot_binding(snapshot, route=route, preflight=preflight)
    failures: list[str] = []
    expected_binding: str | None = None
    if SOURCE_DOCS_GATE in required_gates:
        documented_updates = documented_required_doc_updates(evidence_path=evidence_path, route=route)
        context = dict(project=project, rules=rules, evidence_path=evidence_path, route=route,
                       documented_updates=documented_updates)
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        if capsule_binding:
            capsule_failures = validate_source_docs_binding(capsule, **context)
            if not capsule_failures:
                expected_binding = capsule_binding
            elif snapshot_binding:
                failures = validate_preflight_snapshot(snapshot, **context)
                if not failures:
                    expected_binding = snapshot_binding
            else:
                failures = capsule_failures
        else:
            failures = validate_preflight_snapshot(snapshot, **context)
            if not failures:
                expected_binding = snapshot_binding
        if failures:
            return list(dict.fromkeys(failures))
    expected_binding = expected_binding or capsule_binding or snapshot_binding
    if not expected_binding:
        return ["execution capsule or preflight snapshot is not ready for route gate evidence"]

    bindings = gate_evidence_ledger.get("capsule_bindings") or {}
    completed = list(dict.fromkeys(gate for gate in required_gates if gate_evidence.get(gate)))
    observed = [bindings.get(gate) if isinstance(bindings.get(gate), str) else None
                for gate in completed]
    payload = {"completed_bindings": observed, "expected_binding": expected_binding}
    if intake is not None:
        payload["intake"] = intake.payload
    native = NativeProbe.request("--completion-probe", "finish-gate-bindings-check", payload)
    if intake is not None:
        # An old runtime may decline the larger request. Do not probe twice.
        intake.attempted = True
        intake.reply = native.get("intake") if isinstance(native, dict) else None
    positions = native.get("mismatches") if isinstance(native, dict) else None
    # A partial or stale reply must never clear an unbound gate.
    expected = [i for i, value in enumerate(observed) if value != expected_binding]
    if (not isinstance(positions, list)
            or any(type(i) is not int for i in positions)
            or positions != expected):
        positions = expected
    return [f"gate evidence for {completed[i]} is not bound to the current execution capsule"
            for i in positions]


def _current_execution_capsule_binding(
    capsule: dict[str, Any],
    *,
    route: dict[str, Any],
    preflight: dict[str, Any],
    evidence_path: Path,
) -> str | None:
    """Return a capsule binding only when it belongs to this parent start.

    The finish check deliberately avoids full capsule validation here: that
    validation streams mutable worktree state and is only needed for worker
    reuse.  Gate binding needs the immutable parent-start identity instead.
    A capsule written for a prior serial request can otherwise be structurally
    valid yet select the wrong binding for routes without ``source docs``.
    """

    binding = execution_capsule_binding_fingerprint(capsule)
    if not binding:
        return None
    if capsule.get("route_fingerprint") != route_fingerprint(route):
        return None
    request_intake = preflight.get("request_intake")
    if not isinstance(request_intake, dict):
        request_intake = {}
    if capsule.get("request_fingerprint") != request_fingerprint(request_intake):
        return None
    preflight_record = capsule.get("preflight_evidence")
    if not isinstance(preflight_record, dict):
        return None
    if preflight_record.get("filename") != evidence_path.name:
        return None
    try:
        current_hash = preflight_evidence_sha256(evidence_path)
    except OSError:
        return None
    if preflight_record.get("sha256") != current_hash:
        return None
    return binding


def _current_preflight_snapshot_binding(
    snapshot: Any,
    *,
    route: dict[str, Any],
    preflight: dict[str, Any],
) -> str | None:
    """Return the current serial binding without revalidating mutable docs."""

    if not isinstance(snapshot, dict):
        return None
    binding = preflight_snapshot_binding_fingerprint(snapshot)
    if not binding:
        return None
    if snapshot.get("route_fingerprint") != route_fingerprint(route):
        return None
    request_intake = preflight.get("request_intake")
    if not isinstance(request_intake, dict):
        request_intake = {}
    if snapshot.get("request_fingerprint") != request_fingerprint(request_intake):
        return None
    return binding


def _local_intake(missing_classification, reason, required, gate, evidence):
    """Keep fallback diagnostics and validation of the native answer identical."""
    signals, missed, failures = [], [], []
    if missing_classification:
        message = "--request-classified used without classification evidence"
        missed.append("request intake")
        add_gate_signal(signals, "FAIL", "request intake", "missed", message)
        failures.append(message)
    if reason:
        append_unique(missed, "request intake")
        add_gate_signal(signals, "FAIL", "request intake", "failed", reason)
        failures.append(reason)
    if required and gate:
        problems = _local_skill_failures(evidence)
        if problems:
            missed.append("grill-me")
            for problem in problems:
                add_gate_signal(signals, "FAIL", "grill-me", "failed", problem)
                failures.append(problem)
        else:
            add_gate_signal(signals, "SUCCESS", "grill-me", "executed", f"{gate}: {evidence}")
    elif required:
        missed.append("grill-me")
        add_gate_signal(
            signals, "FAIL", "grill-me", "missed",
            "request classification required the Grill-Me protocol but no Grill-Me evidence was provided",
        )
        failures.append(
            "Grill-Me protocol was required by request classification but no Grill-Me gate evidence was provided"
        )
    return {"grill_me_required": required, "signals": signals, "missed_gates": missed, "failures": failures}


def check_request_intake(
    route: dict[str, Any],
    request_intake: dict[str, Any],
    request_classification: dict[str, Any],
    gate_evidence: dict[str, str],
    gate_signals: list[dict[str, str]],
    missed_gates: list[str],
    failures: list[str],
    *,
    bind_capsule: Callable[[_IntakeCheck], None] | None = None,
) -> bool:
    request_classified = bool(route.get("request_classified") or request_intake.get("request_classified"))
    question_resolution_route = route.get("command") in QUESTION_ROUTE_COMMANDS
    command = str(route.get("command") or "")
    classification_evidence = request_intake.get("classification_evidence", "")
    block_reason = (
        classified_route_block_reason(command, classification_evidence)
        if request_classified and not question_resolution_route
        else ""
    )
    clarification_required = (
        classification_evidence_requires_clarification(classification_evidence)
        and not classification_evidence_allows_command_work(command, classification_evidence)
    )
    text = _request_text(request_intake, request_classification)
    classified = _classification_requires_grill_me(request_classification)
    grill_me_required = classified or clarification_required or _local_grill_me_requested(text)
    grill_me_gate = next((gate for gate in GRILL_ME_EVIDENCE_GATES if gate_evidence.get(gate)), "")
    evidence = gate_evidence[grill_me_gate] if grill_me_gate else ""
    check = _IntakeCheck({
        "request_classified": request_classified,
        "classification_evidence": "present" if classification_evidence else "",
        "block_reason": block_reason,
        "clarification_required": clarification_required,
        "request_text": text,
        "request_classification": {"grill_me": classified},
        "gate_evidence": {grill_me_gate: str(evidence)} if grill_me_gate and grill_me_required else {},
    })
    if bind_capsule is not None:
        bind_capsule(check)
    native = check.reply if check.attempted else NativeProbe.request(
        "--completion-probe", "finish-request-intake-check", check.payload,
    )
    expected = _local_intake(
        request_classified and not classification_evidence, block_reason,
        grill_me_required, grill_me_gate, evidence,
    )
    # Dictionary equality alone treats 0/1 as booleans.
    result = native if native == expected and native["grill_me_required"] is grill_me_required else expected
    gate_signals.extend(result["signals"])
    for gate_name in result["missed_gates"]:
        append_unique(missed_gates, gate_name)
    failures.extend(result["failures"])
    return result["grill_me_required"]


def grill_me_is_required(
    route: dict[str, Any],
    request_intake: dict[str, Any],
    request_classification: dict[str, Any],
) -> bool:
    command = str(route.get("command") or "")
    classification_evidence = request_intake.get("classification_evidence", "")
    return (
        _classification_requires_grill_me(request_classification)
        or (
            classification_evidence_requires_clarification(classification_evidence)
            and not classification_evidence_allows_command_work(
                command,
                classification_evidence,
            )
        )
        or grill_me_requested(_request_text(request_intake, request_classification))
    )


def check_read_only_execution(
    preflight: dict[str, Any],
    project: Path,
    failures: list[str],
    *,
    read_only: bool,
    intrinsically_read_only: bool = False,
    state_reader: Any = git_states_for_paths,
) -> None:
    """Hold a read-only run to the claim that bought it the VibeGuard skip.

    Declaring ``--read-only`` disables the safety audit for the whole
    lifecycle, and the declaration is made at start -- before any edit has
    happened. Without this check the flag is an unverified promise: an agent can
    declare a non-mutating run on any route, edit freely, and finish with no
    audit. Compare the worktree against the state start recorded and fail closed
    when it moved.
    """

    if not read_only:
        return
    recorded = preflight.get("read_only_execution_state")
    if not (
        isinstance(recorded, dict)
        and set(recorded) == {"project", "rules"}
        and all(_is_workspace_state(recorded[root]) for root in ("project", "rules"))
    ):
        failures.append(
            "read-only execution is missing its strong start-time workspace fingerprint "
            "for the project and rules roots; rerun start before finishing"
        )
        return
    rules_value = preflight.get("rules")
    if not isinstance(rules_value, str) or not rules_value.strip():
        failures.append(
            "read-only execution cannot be verified without the rules root recorded at start"
        )
        return
    try:
        current_project, current_rules = state_reader(project, Path(rules_value))
    except (OSError, RuntimeError, ValueError):
        failures.append(
            "read-only execution workspace state could not be verified; "
            "Git and directory inspection errors fail closed"
        )
        return
    checked = [("project", current_project), ("rules", current_rules)]
    same_root = False
    try:
        if Path(rules_value).resolve() == project.resolve():
            # One checkout serving as both roots produces one state, so keep
            # the report to a single drift rather than the same one twice.
            same_root = True
            checked = checked[:1]
    except OSError:
        pass
    command = str((preflight.get("route") or {}).get("command") or "")
    min_effect = ""
    if not intrinsically_read_only and command:
        from workflow_effect_policy import route_minimum_effect

        min_effect = route_minimum_effect(command)
    native = NativeProbe.request(
        "--completion-probe",
        "finish-readonly-and-vibeguard",
        {
            "kind": "read_only_execution",
            "recorded": recorded,
            "rules_present": True,
            "same_root": same_root,
            "current_project": current_project,
            "current_rules": current_rules,
            "intrinsically_read_only": intrinsically_read_only,
            "command": command,
            "route_min_effect": min_effect,
        },
    )
    changed = [root for root, current in checked
               if any(current[key] != recorded[root][key] for key in ("head", "worktree_fingerprint"))]
    messages = native.get("failures") if isinstance(native, dict) else None
    if (type(messages) is list and len(messages) == len(changed)
            and all(type(message) is str and message.startswith(
                f"read-only execution was declared but the {root} root changed after start; ")
                    for root, message in zip(changed, messages))):
        failures.extend(messages)
        return
    for root, current in checked:
        recorded_root = recorded[root]
        head_changed = current["head"] != recorded_root["head"]
        worktree_changed = (
            current["worktree_fingerprint"]
            != recorded_root["worktree_fingerprint"]
        )
        if head_changed or worktree_changed:
            attribution = (
                "a clean worktree cannot attribute the revision change to an external actor, so "
                if head_changed and not worktree_changed
                else "the recorded worktree state no longer matches, so "
            )
            recovery = (
                "the analysis route is intrinsically read-only; wait for concurrent writers "
                "to settle, then rerun start and finish with refreshed workspace fingerprints"
                if intrinsically_read_only
                else "read-only skips VibeGuard; rerun the lifecycle without --read-only"
            )
            if not intrinsically_read_only and command and min_effect == "read":
                recovery = (
                    f"route `{command}` is intrinsically read-only; preserve changes "
                    "and start an authorized writable route before further writes; "
                    "if concurrent work caused drift, refresh the read-only evidence"
                )
            failures.append(
                f"read-only execution was declared but the {root} root changed after start; "
                f"{attribution}{recovery}"
            )


def _is_workspace_state(state: Any) -> bool:
    return (
        isinstance(state, dict)
        and set(state) == {"head", "worktree_fingerprint", "worktree_signature"}
        and isinstance(state.get("head"), str)
        and bool(state["head"])
        and is_sha256(state.get("worktree_fingerprint"))
        and is_sha256(state.get("worktree_signature"))
    )


def check_preflight_vibeguard(
    preflight: dict[str, Any],
    failures: list[str],
    *,
    read_only: bool = False,
) -> None:
    command = preflight.get("vibeguard")
    if not isinstance(command, dict):
        command = {}
    overall = command.get("overall")
    present = isinstance(overall, dict) and bool(overall)
    skipped = bool(command.get("skipped"))
    code = command.get("returncode")
    succeeded = type(code) is int and code == 0
    unknown = present and overall.get("status") == "unknown"
    native = NativeProbe.request(
        "--completion-probe", "finish-readonly-and-vibeguard",
        {"kind": "preflight_summary", "read_only": read_only, "present": present,
         "skipped": skipped, "succeeded": succeeded, "unknown": unknown},
    )
    issues = (
        (not present, "preflight evidence is missing VibeGuard result"),
        (skipped and not read_only, "preflight VibeGuard was skipped without read-only execution mode"),
        (not succeeded, "preflight VibeGuard audit failed"),
        (unknown, "preflight VibeGuard overall status could not be parsed"),
    )
    expected = next((i for i, (failed, _) in enumerate(issues) if failed), None)
    index = native.get("issue") if isinstance(native, dict) else None
    if type(index) is not int or index != expected:
        index = expected
    if index is not None:
        failures.append(issues[index][1])


def grill_me_requested(text: str) -> bool:
    native = NativeProbe.request(
        "--completion-probe",
        "finish-grill-me-check",
        {"mode": "requested", "text": text},
    )
    expected = _local_grill_me_requested(text)
    if native is not None and set(native) == {"requested"} and native["requested"] is expected:
        return native["requested"]
    return expected


def _local_grill_me_requested(text: str) -> bool:
    lowered = text.lower()
    return any(flag in lowered for flag in LEGACY_GRILL_ME_FLAGS) or any(
        re.search(pattern, lowered) for pattern in GRILL_ME_REQUEST_PATTERNS
    )


def _classification_requires_grill_me(request_classification: dict[str, Any]) -> bool:
    return _truthy(request_classification.get("grill_me")) or _truthy(
        request_classification.get("question_drill")
    )


def _truthy(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def validate_grill_me_skill_evidence(evidence: str) -> list[str]:
    if not evidence:
        return []
    native = NativeProbe.request(
        "--completion-probe",
        "finish-grill-me-check",
        {"mode": "skill_evidence", "evidence": evidence},
    )
    expected = _local_skill_failures(evidence)
    if native is not None and native == {"failures": expected}:
        return native["failures"]
    return expected


def _local_skill_failures(evidence: str) -> list[str]:
    text = evidence.lower()
    if not text:
        return []
    names_skill = any(
        phrase in text
        for phrase in ("grill-me", "grill me", "grillme", "/grilling", "grilling", "\uadf8\ub9b4\ubbf8")
    )
    names_session = any(
        phrase in text
        for phrase in (
            "skill",
            "/grilling",
            "grilling",
            "session",
            "started",
            "ran",
            "used",
            "invocation",
            "invoked",
            "output",
            "result",
        )
    )
    names_outcome = any(
        phrase in text
        for phrase in (
            "completed",
            "asked",
            "answered",
            "blocker",
            "questions",
            "one question",
            "recommended answer",
            "feedback",
            "decisions",
            "resolved",
            "no blockers",
            "clarified",
        )
    )
    if names_skill and names_session and names_outcome:
        return []
    return [
        "Grill-Me evidence must name the Grill-Me protocol, skill, or /grilling session and its output; "
        "unstructured manual blocker questions alone are not enough"
    ]


def validate_recorded_grill_me_evidence(
    route: dict[str, Any],
    gate_evidence: dict[str, str],
) -> list[str]:
    """Reject malformed Grill-Me evidence before it enters the gate ledger.

    Missing evidence remains a finish-check concern because agents record gates
    incrementally. Once a Grill-Me gate is submitted for a route whose request
    classification requires the protocol, however, it must already satisfy the
    same evidence contract enforced at finish.
    """

    request_classification = route.get("request_classification") or {}
    if not _classification_requires_grill_me(request_classification):
        return []
    for gate in GRILL_ME_EVIDENCE_GATES:
        evidence = gate_evidence.get(gate, "")
        if evidence:
            return validate_grill_me_skill_evidence(evidence)
    return []


question_drill_requested = grill_me_requested
validate_grill_me_service_evidence = validate_grill_me_skill_evidence


def _request_text(request_intake: dict[str, Any], request_classification: dict[str, Any]) -> str:
    return " ".join(
        str(value)
        for value in (
            request_intake.get("request"),
            request_intake.get("classification_evidence"),
            request_classification.get("request"),
        )
        if value
    )
