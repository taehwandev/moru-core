"""Completion checks for explicitly recorded work, independent of route gates.

Owner: bound semantic work checkpoint; allowed imports: existing local state readers.
Forbidden: prompt parsing, execution, provider calls and inferred authorization.
Callers/tests: finish check, Stop continuation; test_agent_work_completion.
Verification: a passed subset cannot close recorded outstanding delivery work.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from agent_continuation_checkpoint import binding_record
from agent_continuation_store import continuation_path, read_continuation_packet
from agent_execution_capsule_state import read_json_object
from workflow_effect_policy import route_minimum_effect


def bound_work_packet(project: Path, evidence: Path, *, native_read: bool = False) -> dict | None:
    """Read a valid packet for these exact admitted inputs, never older work."""
    preflight = read_json_object(evidence)
    if Path(str(preflight.get("project") or "")).resolve() != project.resolve():
        return None
    version = (preflight.get("route") or {}).get("lifecycle_version")
    if type(version) is not int or version != 2:
        return None
    path = continuation_path(project, evidence.parent.name)
    result = (read_continuation_packet(project, path, native_read=True) if native_read
              else read_continuation_packet(project, path))
    packet = result.get("packet") or {}
    if (result.get("status") != "ok" or packet.get("run_id") != evidence.parent.name
            or packet.get("binding") != binding_record(evidence, preflight)):
        return None
    return packet


def work_completion_failures(project: Path, evidence: Path) -> list[str]:
    """A finish receipt must not erase declared unfinished work or blockers."""
    preflight = read_json_object(evidence)
    route = preflight.get("route") or {}
    version = route.get("lifecycle_version")
    if type(version) is not int or version != 2 or route_minimum_effect(route.get("command", "")) == "read":
        return []
    from agent_live_verification import LiveVerification
    failures = LiveVerification.failures(preflight, evidence)
    path = continuation_path(project, evidence.parent.name)
    if not path.exists() and not path.is_symlink():
        return failures  # Explicit obligations also hold without a semantic checkpoint.
    try:
        packet = bound_work_packet(project, evidence)
    except (OSError, ValueError, RuntimeError):
        packet = None
    if packet is None:
        return ["work completion checkpoint is unreadable or stale; reconcile it before finish"]
    work = packet.get("work") or {}
    # Commit/PR finish attests readiness to publish, before publication runs.
    # Retain delivery context without replaying implementation gates here.
    delivery = route.get("command") != "commit"
    if delivery and scope_unreconciled(preflight, packet):
        from support.stable_launcher import stable_launcher_path
        objective_hint = _bounded_objective_candidate(preflight) or "Describe the verified outcome"
        command = shlex.join([str(stable_launcher_path()), "checkpoint", "--project", str(project),
                              "--evidence", str(evidence), "--checkpoint-kind", "decision",
                              "--work-json", json.dumps({"objective": objective_hint})])
        failures.append("requested scope has not been reconciled; supply the bounded outcome: " + command)
    # A declared publication the run's effect already admits is finish-deferred and
    # stays owed in the pending-publication record; any other item still blocks.
    from agent_pending_publication import split_remaining
    if split_remaining(preflight, work.get("remaining_work") or [], project)[0]:
        failures.append("requested work remains unfinished; continue the remaining authorized items now "
                        "(do not checkpoint and ask), or explicitly resolve every declared outcome before finish")
    if work.get("blockers") or packet.get("phase") == "blocked":
        failures.append("requested work has unresolved blockers; report partial progress without a completion receipt")
    if packet.get("phase") == "reconcile_required" or (packet.get("checkpoint") or {}).get("mutation_pending"):
        failures.append("requested work has an unresolved operation; reconcile its actual outcome before finish")
    if delivery:
        from agent_completion_checks import coverage_failures
        from agent_exhaustive_scope import exhaustive_completion_failures
        failures.extend(coverage_failures(project, evidence, work, route))
        failures.extend(exhaustive_completion_failures(project, evidence))
    return failures


def scope_unreconciled(preflight: dict, packet: dict) -> bool:
    """Recognize the runtime's own placeholder, never classify user language."""
    route = preflight.get("route") or {}
    if route.get("command") in {"commit", "small-change", "writing", "editorial"}:
        return False
    envelope = (route.get("request_classification") or {}).get("intent_envelope") or {}
    if not envelope.get("schema_valid") or not envelope.get("envelope_present") or envelope.get("failures"):
        return False  # Historical/unadmitted records retain their existing contract.
    work = packet.get("work") or {}
    return (not work.get("acceptance_criteria")
            and work.get("objective") in (None, "", f"{route.get('command')} workflow"))

def _bounded_objective_candidate(preflight: dict) -> str | None:
    """Derive one bounded single-line objective from admitted start intake."""
    from agent_continuation_fields import MAX_TEXT, prose
    import unicodedata

    route = preflight.get("route") or {}
    envelope = (route.get("request_classification") or {}).get("intent_envelope") or {}
    argv = (preflight.get("route_command") or {}).get("command") or []
    candidate = envelope.get("target_summary")
    if not candidate and "--target-summary" in argv:
        idx = argv.index("--target-summary")
        if idx + 1 < len(argv):
            candidate = argv[idx + 1]
    if not candidate and "--intent-envelope" in argv:
        idx = argv.index("--intent-envelope")
        if idx + 1 < len(argv):
            try:
                parsed = json.loads(argv[idx + 1])
            except (TypeError, ValueError, json.JSONDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                candidate = parsed.get("target_summary")
    if not candidate:
        candidate = (preflight.get("request_intake") or {}).get("request")
    if not isinstance(candidate, str) or not candidate.strip():
        return None
    normalized = unicodedata.normalize("NFC", " ".join(candidate.split()))
    if len(normalized) > MAX_TEXT:
        normalized = normalized[: MAX_TEXT - 3].rstrip() + "..."
    errors: list[dict[str, str]] = []
    prose(normalized, "/work/objective", errors, MAX_TEXT)
    if errors:
        return None
    return normalized


def reconcile_reviewed_scope(project: Path, rules: Path, evidence: Path) -> bool:
    """Fill only an initial placeholder after verified route gates. Preserve all open work."""
    from agent_continuation_checkpoint import write_continuation_checkpoint
    from agent_gate_evidence import merge_gate_evidence_from_ledger
    from agent_review_attestation import REVIEW_HOOK_GATE, ReviewAttestation

    preflight = read_json_object(evidence)
    route = preflight.get("route") or {}
    packet = bound_work_packet(project, evidence)
    if not packet or not scope_unreconciled(preflight, packet):
        return False
    work = packet["work"]
    if (work.get("remaining_work") or work.get("blockers") or packet["phase"] in {"blocked", "reconcile_required"}
            or packet["checkpoint"].get("mutation_pending")
            or any(row.get("result") != "success" for row in work.get("verification", []))):
        return False
    route_gates = list(route.get("gates", []))
    gates, ledger = merge_gate_evidence_from_ledger(route=route, evidence_path=evidence)
    if REVIEW_HOOK_GATE in route_gates:
        if REVIEW_HOOK_GATE not in gates or ReviewAttestation.failures(
            project=project, rules=rules, evidence_path=evidence, route=route,
            ledger_fields=ledger["entry_fields"].get(REVIEW_HOOK_GATE, {}),
            ledger_source=ledger["sources"].get(REVIEW_HOOK_GATE, ""),
        ):
            return False
    else:
        non_retro_gates = [gate for gate in route_gates if gate != "retrospective check"]
        if not non_retro_gates or any(gate not in gates for gate in non_retro_gates):
            return False
    objective = _bounded_objective_candidate(preflight)
    if not objective:
        return False
    write_continuation_checkpoint(project=project, rules=rules, run_id=evidence.parent.name,
                                  kind="decision", binding_path=evidence, work={"objective": objective})
    return True
