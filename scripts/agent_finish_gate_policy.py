"""Evidence validation rules for finish-check route gates."""

from __future__ import annotations

from pathlib import Path

from agent_finish_gate_boundary_validators import (
    validate_agentic_run_state,
    validate_boundary_plan,
    validate_side_effect_audit,
)
from agent_finish_gate_collaboration_validators import (
    validate_multi_agent,
    validate_multi_agent_briefs,
    validate_multi_agent_integration_review,
    validate_multi_agent_roles,
    validate_multi_agent_write_scopes,
    validate_workspace_scope_checkpoint,
)
from agent_finish_gate_core_validators import (
    phrase_checks,
    validate_alignment_brief,
    validate_ambiguity,
)
from agent_finish_gate_doc_test_validators import (
    _native_test_fields, failing_verdict_failures, validate_documentation, validate_tests,
)
from agent_finish_gate_cycle_validators import (
    validate_cycle_contract,
)
from agent_finish_gate_learning_validators import (
    _verify_stored_memory_record,
    validate_retrospective_check,
)
from agent_skill_catalog import skill_catalog_for_docs, skill_ids_from_doc_paths
from agent_finish_gate_skip_policy import validate_required_gate_not_skipped
from agent_finish_gate_surface_validators import validate_work_surface_resolution
from agent_finish_gate_validators import (
    validate_documentation_impact_evidence,
    validate_documentation_source_to_artifact_evidence,
    validate_platform_selection_evidence,
    validate_prd_draft_evidence,
    validate_product_reentry_evidence,
    validate_review_readiness_evidence,
    validate_source_docs_evidence,
)
from agent_route_state import required_docs_for_route
from support.native_probe_transport import NativeProbe


AMBIGUITY_GATE = "ambiguity check"
ALIGNMENT_BRIEF_GATE = "alignment brief"
DOCUMENTATION_IMPACT_GATE = "documentation impact"
DOCUMENTATION_GATE = "documentation"
TEST_GATE = "tests"
CYCLE_CONTRACT_GATE = "cycle contract"
BOUNDARY_PLAN_GATE = "boundary plan"
MULTI_AGENT_GATE = "multi-agent split decision"
SIDE_EFFECT_AUDIT_GATE = "side-effect audit"
AGENTIC_RUN_STATE_GATE = "agentic run state"
SOURCE_DOCS_GATE = "source docs"
PRODUCT_REENTRY_GATE = "product route re-entry"
RETROSPECTIVE_CHECK_GATE = "retrospective check"
WORK_SURFACE_RESOLUTION_GATE = "work surface resolution"
PLATFORM_SELECTION_GATE = "platform selection"
REVIEW_READINESS_GATE = "review readiness"
PRD_DRAFT_GATE = "PRD draft"
MULTI_AGENT_ROLES_GATE = "roles"
MULTI_AGENT_WRITE_SCOPES_GATE = "write scopes"
MULTI_AGENT_BRIEFS_GATE = "agent briefs"
MULTI_AGENT_INTEGRATION_REVIEW_GATE = "integration review"
WORKSPACE_SCOPE_CHECKPOINT_GATES = (
    "workspace scope checkpoint",
    "scope expansion checkpoint",
    "cross-repo scope checkpoint",
)
SKIP_ALLOWED_GATES = {
    DOCUMENTATION_IMPACT_GATE,
    DOCUMENTATION_GATE,
    TEST_GATE,
    MULTI_AGENT_GATE,
    PLATFORM_SELECTION_GATE,
}
VALIDATED_GATES = {
    AMBIGUITY_GATE,
    ALIGNMENT_BRIEF_GATE,
    DOCUMENTATION_IMPACT_GATE,
    DOCUMENTATION_GATE,
    TEST_GATE,
    CYCLE_CONTRACT_GATE,
    BOUNDARY_PLAN_GATE,
    MULTI_AGENT_GATE,
    SIDE_EFFECT_AUDIT_GATE,
    AGENTIC_RUN_STATE_GATE,
    SOURCE_DOCS_GATE,
    PRODUCT_REENTRY_GATE,
    RETROSPECTIVE_CHECK_GATE,
    WORK_SURFACE_RESOLUTION_GATE,
    PLATFORM_SELECTION_GATE,
    REVIEW_READINESS_GATE,
    PRD_DRAFT_GATE,
    MULTI_AGENT_ROLES_GATE,
    MULTI_AGENT_WRITE_SCOPES_GATE,
    MULTI_AGENT_BRIEFS_GATE,
    MULTI_AGENT_INTEGRATION_REVIEW_GATE,
    *WORKSPACE_SCOPE_CHECKPOINT_GATES,
}


def validate_gate_evidence(
    gate_evidence: dict[str, str],
    required_gates: list[str],
    *,
    route: dict[str, object] | None = None,
    allowed_skill_ids: set[str] | None = None,
    project: Path | None = None,
    gate_fields: dict[str, dict[str, object]] | None = None,
    missing: list[str] | None = None,
) -> list[str]:
    return _validate(
        gate_evidence, required_gates, route=route, project=project, gate_fields=gate_fields,
        allowed_skill_ids=allowed_skill_ids, loaded=None, missing=missing,
    )


def validate_gate_records(
    evidence: dict[str, str], route: dict[str, object], project: Path, rules: Path,
) -> tuple[list[str], dict[str, list[str]], set[str]]:
    """Bind the verdict and its per-gate repair hints to one route inventory."""
    allowed = loaded = None
    if RETROSPECTIVE_CHECK_GATE in evidence:
        allowed, loaded = skill_catalog_for_docs(project, rules, required_docs_for_route(route))

    detailed = {check[0] for check in _evidence_checks(evidence, set(evidence))}
    independent = [gate for gate in evidence if gate in detailed or gate in {
        TEST_GATE, DOCUMENTATION_GATE,
        DOCUMENTATION_IMPACT_GATE, SOURCE_DOCS_GATE, PRODUCT_REENTRY_GATE, WORK_SURFACE_RESOLUTION_GATE,
        PRD_DRAFT_GATE, PLATFORM_SELECTION_GATE, REVIEW_READINESS_GATE,
    }]
    hints: dict[str, list[str]] = {}

    def check(records: dict[str, str]) -> list[str]:
        return _validate(
            records, list(records), route=route, project=project, gate_fields=None,
            allowed_skill_ids=allowed, loaded=loaded,
            repair_hints=hints if 1 < len(records) == len(independent) else None,
        )

    failures = check(evidence)
    if not failures:
        return [], {}, set()
    # Only the combined verdict decides acceptance. Older launchers need a second request.
    if len(independent) > 1 and not hints:
        _probe_policy_batch(evidence, independent, route=route, project=project, allowed_skill_ids=allowed,
                            loaded=loaded, test_fields=None, hints=hints)
    by_gate = {
        gate: failures if len(evidence) == 1 else hints[gate] if gate in hints else check({gate: value})
        for gate, value in evidence.items()
    }
    if loaded is None:
        loaded = skill_ids_from_doc_paths(required_docs_for_route(route))
    return failures, by_gate, loaded


def _probe_policy_batch(
    gate_evidence: dict[str, str], required_gates: list[str], *,
    route: dict[str, object] | None, project: Path | None,
    allowed_skill_ids: set[str] | None, loaded: set[str] | None,
    test_fields: dict[str, object] | None, hints: dict[str, list[str]] | None = None,
    missing: list[str] | None = None,
    on_failure: bool = False,
) -> tuple[list[str], list[str] | None, dict, list[str] | None, dict | None] | None:
    if not NativeProbe.available() or not required_gates:
        return None
    contract = (route or {}).get("retrospective_contract", "legacy")
    memory_contract = (route or {}).get("project_memory_contract", "legacy")
    if (type(contract) is not str or type(memory_contract) is not str
            or "'" in contract or "'" in memory_contract):
        return None
    req_list = list(dict.fromkeys(required_gates))
    if any(type(g) is not str for g in req_list):
        return None
    ev_map = {g: gate_evidence.get(g, "") for g in req_list}
    if any(type(v) is not str for v in ev_map.values()):
        return None
    required_docs = required_docs_for_route(route) if route is not None else None
    if loaded is None and RETROSPECTIVE_CHECK_GATE in req_list:
        loaded = skill_ids_from_doc_paths(required_docs_for_route(route)) if route is not None else set()
    phrases = phrase_checks(ev_map)
    checks_requested = _evidence_checks(ev_map, set(req_list))
    details = ([gate for gate in req_list if gate in (TEST_GATE, DOCUMENTATION_GATE)]
               + [check[0] for check in checks_requested]) if hints is not None else []
    hint_flag = "include_by_gate_on_failure" if on_failure else "include_by_gate"
    reply = NativeProbe.request("--completion-probe", "finish-gate-policy-batch", {
        **({"include_missing": True} if missing is not None else {}),
        **({"include_evidence": True} if checks_requested else {}),
        **({"detail_gates": details} if details else {}),
        **({hint_flag: True} if hints is not None else {}),
        **({"phrase_checks": phrases} if phrases else {}),
        "gate_evidence": ev_map,
        "required_gates": req_list,
        "skip_allowed_gates": sorted(SKIP_ALLOWED_GATES),
        "required_docs": required_docs,
        "allowed_skill_ids": sorted(allowed_skill_ids) if allowed_skill_ids is not None else None,
        "loaded_skill_ids": sorted(loaded) if loaded is not None else None,
        "retrospective_contract": contract,
        "project_memory_contract": memory_contract,
        "has_project": project is not None,
        **({"test_fields": _native_test_fields(test_fields)} if TEST_GATE in req_list else {}),
        **({"include_documentation": True} if DOCUMENTATION_GATE in req_list else {}),
    })
    omitted = None
    if missing is not None and type(reply) is dict and "missing" in reply:
        reply = reply.copy()
        omitted = reply.pop("missing")
    evidence_rows = None
    if type(reply) is dict and "evidence_rows" in reply:
        reply = reply.copy()
        evidence_rows = reply.pop("evidence_rows")
    individual = None
    if hints is not None and type(reply) is dict:
        reply = reply.copy()
        returned_details = reply.pop("detail_gates", []) if details or on_failure else []
        individual = reply.pop("by_gate", None)
        if (returned_details != details or type(individual) is not dict or set(individual) != set(req_list)
                or not all(type(row) is list and all(type(item) is str and item for item in row)
                           for row in individual.values())):
            if not on_failure:
                return None
            individual = None
    checks = {}
    if phrases and isinstance(reply, dict) and "phrase_checks" in reply:
        reply = reply.copy()
        checks = reply.pop("phrase_checks")
        if type(checks) is not dict or set(checks) != set(phrases):
            return None
    tests = None
    if TEST_GATE in req_list and isinstance(reply, dict) and "test_failures" in reply:
        reply = reply.copy()
        tests = reply.pop("test_failures")
        if type(tests) is not list or not all(type(item) is str and item for item in tests):
            return None
    keys = {"failures", "memory_store_check"}
    documentation = None
    if (DOCUMENTATION_GATE in req_list and isinstance(reply, dict)
            and set(reply) == keys | {"documentation_failures"}):
        documentation = reply["documentation_failures"]
        if type(documentation) is not list or not all(type(item) is str and item for item in documentation):
            return None
        keys.add("documentation_failures")
    if (not isinstance(reply, dict) or set(reply) != keys
            or not isinstance(reply["failures"], list)
            or not all(isinstance(item, str) and item for item in reply["failures"])):
        return None
    store_ref = reply["memory_store_check"]
    if store_ref is not None and type(store_ref) is not str:
        return None
    failures = list(reply["failures"])
    if store_ref is not None and project is not None:
        failures.extend(_verify_stored_memory_record(project, str((route or {}).get("command") or "all"), store_ref))
    if hints is not None and individual is not None and store_ref is None:
        hints.update(individual)
    if missing is not None and not (omitted == [] and all(ev_map.values())):
        expected = [gate for gate, text in ev_map.items() if not text]
        missing.extend(omitted if omitted == expected else expected)
    return failures, documentation, checks, tests, evidence_rows


def _validate(
    gate_evidence: dict[str, str], required_gates: list[str], *,
    route: dict[str, object] | None, project: Path | None,
    gate_fields: dict[str, dict[str, object]] | None,
    allowed_skill_ids: set[str] | None, loaded: set[str] | None,
    missing: list[str] | None = None,
    repair_hints: dict[str, list[str]] | None = None,
) -> list[str]:
    failures: list[str] = []
    required = set(required_gates)
    native_batch = _probe_policy_batch(
        gate_evidence, required_gates, route=route, project=project,
        allowed_skill_ids=allowed_skill_ids, loaded=loaded,
        test_fields=(gate_fields or {}).get(TEST_GATE), missing=missing,
        hints=repair_hints, on_failure=repair_hints is not None,
    )
    tests = None
    documentation = None
    checks = {}
    evidence_rows = None
    if native_batch is not None:
        policy_failures, documentation, checks, tests, evidence_rows = native_batch
        failures.extend(policy_failures)
    else:
        if missing is not None:
            missing.extend(g for g in dict.fromkeys(required_gates) if not gate_evidence.get(g))
        for gate in required:
            failures.extend(
                validate_required_gate_not_skipped(
                    gate,
                    gate_evidence.get(gate, ""),
                    SKIP_ALLOWED_GATES,
                )
            )
    if AMBIGUITY_GATE in required:
        failures.extend(validate_ambiguity(gate_evidence.get(AMBIGUITY_GATE, ""), receipt=checks.get(AMBIGUITY_GATE)))
    if ALIGNMENT_BRIEF_GATE in required:
        failures.extend(validate_alignment_brief(gate_evidence.get(ALIGNMENT_BRIEF_GATE, ""), receipt=checks.get(ALIGNMENT_BRIEF_GATE)))
    if native_batch is None:
        if DOCUMENTATION_IMPACT_GATE in required:
            failures.extend(
                validate_documentation_impact_evidence(
                    gate_evidence.get(DOCUMENTATION_IMPACT_GATE, "")
                )
            )
    if DOCUMENTATION_GATE in required:
        if documentation is None:
            documentation = validate_documentation(gate_evidence.get(DOCUMENTATION_GATE, ""))
        failures.extend(documentation)
    if native_batch is None:
        if SOURCE_DOCS_GATE in required:
            required_docs = required_docs_for_route(route) if route is not None else None
            failures.extend(
                validate_source_docs_evidence(
                    gate_evidence.get(SOURCE_DOCS_GATE, ""),
                    required_docs=required_docs,
                )
            )
        if PRODUCT_REENTRY_GATE in required:
            failures.extend(validate_product_reentry_evidence(gate_evidence.get(PRODUCT_REENTRY_GATE, "")))
        if RETROSPECTIVE_CHECK_GATE in required:
            if loaded is None:
                loaded = skill_ids_from_doc_paths(required_docs_for_route(route)) if route is not None else set()
            failures.extend(
                validate_retrospective_check(
                    gate_evidence.get(RETROSPECTIVE_CHECK_GATE, ""),
                    allowed_skill_ids=allowed_skill_ids,
                    loaded_skill_ids=loaded,
                    contract=(route or {}).get("retrospective_contract", "legacy"),
                    memory_contract=(route or {}).get("project_memory_contract", "legacy"),
                    project=project,
                    scope=str((route or {}).get("command") or "all"),
                )
            )
        if WORK_SURFACE_RESOLUTION_GATE in required:
            failures.extend(
                validate_work_surface_resolution(
                    gate_evidence.get(WORK_SURFACE_RESOLUTION_GATE, "")
                )
            )
        if SOURCE_DOCS_GATE in required and DOCUMENTATION_IMPACT_GATE in required:
            failures.extend(
                validate_documentation_source_to_artifact_evidence(
                    gate_evidence.get(SOURCE_DOCS_GATE, ""),
                    gate_evidence.get(DOCUMENTATION_IMPACT_GATE, ""),
                )
            )
        if PRD_DRAFT_GATE in required:
            failures.extend(validate_prd_draft_evidence(gate_evidence.get(PRD_DRAFT_GATE, "")))
        if PLATFORM_SELECTION_GATE in required:
            failures.extend(validate_platform_selection_evidence(gate_evidence.get(PLATFORM_SELECTION_GATE, "")))
        if REVIEW_READINESS_GATE in required:
            failures.extend(validate_review_readiness_evidence(gate_evidence.get(REVIEW_READINESS_GATE, "")))
    if TEST_GATE in required:
        test_evidence = gate_evidence.get(TEST_GATE, "")
        failures.extend(
            failing_verdict_failures(test_evidence) or (tests if tests is not None else validate_tests(
                test_evidence, fields=(gate_fields or {}).get(TEST_GATE),
            ))
        )
    failures.extend(_remaining_gate_failures(gate_evidence, required, evidence_rows))
    return failures


def _evidence_checks(evidence, required):
    validators = (
        (CYCLE_CONTRACT_GATE, "cycle_contract", validate_cycle_contract),
        (BOUNDARY_PLAN_GATE, "boundary_plan", validate_boundary_plan),
        (MULTI_AGENT_GATE, "multi_agent", validate_multi_agent),
        (SIDE_EFFECT_AUDIT_GATE, "side_effect_audit", validate_side_effect_audit),
        (AGENTIC_RUN_STATE_GATE, "agentic_run_state", validate_agentic_run_state),
        (MULTI_AGENT_ROLES_GATE, "multi_agent_roles", validate_multi_agent_roles),
        (MULTI_AGENT_WRITE_SCOPES_GATE, "multi_agent_write_scopes", validate_multi_agent_write_scopes),
        (MULTI_AGENT_BRIEFS_GATE, "multi_agent_briefs", validate_multi_agent_briefs),
        (MULTI_AGENT_INTEGRATION_REVIEW_GATE, "multi_agent_integration_review",
         validate_multi_agent_integration_review),
    )
    checks = [(gate, name, validate, evidence[gate]) for gate, name, validate in validators
              if gate in required and evidence.get(gate)]
    checks.extend((gate, "workspace_scope_checkpoint", validate_workspace_scope_checkpoint, evidence[gate])
                  for gate in WORKSPACE_SCOPE_CHECKPOINT_GATES if evidence.get(gate))
    return checks


def _remaining_gate_failures(evidence, required, combined=None):
    checks = _evidence_checks(evidence, required)
    if type(combined) is dict and combined.get("gates") == [check[0] for check in checks]:
        rows = combined.get("results")
        if _valid_evidence_rows(rows, checks):
            return [failure for row in rows for failure in row]
    if len(checks) > 1 and all(type(text) is str for _, _, _, text in checks):
        entries = [{"validator": name, "evidence": text} for _, name, _, text in checks]
        reply = NativeProbe.request("--completion-probe", "finish-gate-evidence", {"entries": entries})
        rows = reply.get("results") if type(reply) is dict and set(reply) == {"results"} else None
        if _valid_evidence_rows(rows, checks):
            return [failure for row in rows for failure in row]
    return [failure for _, _, validate, text in checks for failure in validate(text)]


def _valid_evidence_rows(rows, checks):
    return (type(rows) is list and len(rows) == len(checks)
            and all(type(row) is list and all(type(item) is str and item for item in row) for row in rows))
