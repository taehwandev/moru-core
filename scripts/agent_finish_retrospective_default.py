"""Preserve the retrospective default only for legacy, unversioned runs.

Owner: the finish-time default for the retrospective gate. Allowed imports: gate
evidence, route state and the skill catalog. Forbidden: Git, provider calls and
any other gate. Callers/tests: agent-hook finish,
tests/test_agent_finish_retrospective_default.py.

New routes require an explicit causal assessment even on success. Silence is
not evidence that agreement, execution and verification were aligned. Legacy
bindings retain their frozen manifest; do not fabricate new causal evidence.
"""

from __future__ import annotations

import json
from pathlib import Path

from support.native_probe_transport import NativeProbe

from agent_gate_evidence import (
    GateEvidenceAccessError,
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
)
from agent_route_state import required_docs_for_route
from agent_skill_catalog import skill_ids_from_doc_paths

RETROSPECTIVE_GATE = "retrospective check"
# Every route's retrospective is governed by this skill, so it is always loaded.
ALWAYS_LOADED_SKILL = "retrospective_learning"


def retrospective_left_to_finish(evidence: dict, diagnostics: dict) -> bool:
    """True only when the ledger holds no retrospective record of any status.

    A failed, malformed or incomplete agent record stays authoritative: finish
    reports it instead of replacing it with the default.
    """

    return RETROSPECTIVE_GATE not in evidence and not any(
        RETROSPECTIVE_GATE in (diagnostics.get(key) or {})
        for key in ("failed_gates", "invalid_statuses", "missing_fields")
    )


def _native_derive_plan(route: dict, evidence: dict, diagnostics: dict) -> dict | None:
    if not NativeProbe.available():
        return None
    req_docs = required_docs_for_route(route) or []
    if any(type(doc) is not str for doc in req_docs):
        return None
    reply = NativeProbe.request("--completion-probe", "finish-retrospective-default-plan", {
        "kind": "derive_plan",
        "route": route,
        "evidence_gates": [k for k in evidence if type(k) is str],
        "failed_gates": [k for k in (diagnostics.get("failed_gates") or {}) if type(k) is str],
        "invalid_statuses": [k for k in (diagnostics.get("invalid_statuses") or {}) if type(k) is str],
        "missing_fields": [k for k in (diagnostics.get("missing_fields") or {}) if type(k) is str],
        "required_docs": req_docs,
    })
    if not isinstance(reply, dict):
        return None
    if reply == {"action": "skip"}:
        return reply
    if (set(reply) == {"action", "gate", "evidence", "fields", "message"}
            and reply["action"] == "record" and reply["gate"] == RETROSPECTIVE_GATE
            and isinstance(reply["evidence"], str) and reply["evidence"]
            and isinstance(reply["message"], str) and reply["message"]
            and isinstance(reply["fields"], dict)
            and set(reply["fields"]) == {"skills_checked", "outcome", "observation"}
            and all(isinstance(v, str) and v for v in reply["fields"].values())):
        return reply
    return None


def derive_retrospective_default(evidence_path: Path) -> str:
    """Record the default retrospective when the route needs one and none exists."""

    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        route = preflight.get("route") or {}
        if "retrospective_contract" in route:
            return ""
        if RETROSPECTIVE_GATE not in (route.get("gates") or []):
            return ""
        evidence, diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=evidence_path)
        plan = _native_derive_plan(route, evidence, diagnostics)
        if plan is not None:
            if plan["action"] == "skip":
                return ""
            record_gate_evidence(
                evidence_path=evidence_path,
                preflight=preflight,
                gate=plan["gate"],
                evidence=plan["evidence"],
                fields=plan["fields"],
                source="finish",
            )
            return plan["message"]
        if not retrospective_left_to_finish(evidence, diagnostics):
            return ""
        loaded = sorted(skill_ids_from_doc_paths(required_docs_for_route(route) or []))
        skills = ", ".join(loaded or [ALWAYS_LOADED_SKILL])
        record_gate_evidence(
            evidence_path=evidence_path,
            preflight=preflight,
            gate=RETROSPECTIVE_GATE,
            evidence=(
                f"skills checked: {skills}; outcome: no_reusable_gap; observation: not_needed; "
                "derived at finish because the agent recorded no retrospective"
            ),
            fields={
                "skills_checked": skills,
                "outcome": "no_reusable_gap",
                "observation": "not_needed",
            },
            source="finish",
        )
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, GateEvidenceAccessError):
        return ""
    return "retrospective check: derived at finish (no reusable gap recorded by the agent)"


def friction_summary(evidence: Path) -> str:
    """Read only the prior, instrumented calls in this run; absent telemetry is unknown."""
    path = evidence.with_name("timings.jsonl")
    result = NativeProbe.request("--completion-probe", "finish-friction-report", {"path": str(path)})
    if (result is not None and set(result) == {"failures"}
            and type(result["failures"]) is int and 0 <= result["failures"] <= 1024 * 1024):
        return f"Run friction before this call: recorded hook failures={result['failures']}"
    try:
        with path.open(encoding="utf-8") as rows:
            failures = sum(json.loads(line)["status"] == "FAIL" for line in rows)
    except (OSError, ValueError, KeyError, TypeError):
        return "Run friction before this call: hook failure count unavailable"
    return f"Run friction before this call: recorded hook failures={failures}"


def record_finish_retrospective(args, fields_json: str) -> list[str]:
    """Use the usual route, field, memory and observation contracts for a late record."""
    from agent_hook_gate_records import (
        _auto_bridge_retrospective_if_needed, _normalize_gate_record,
        preflight_evidence_path, record_hook_gate_batch,
    )
    route = json.loads(preflight_evidence_path(args).read_text())["route"]
    gates = route.get("gates", [])
    fields = None
    if NativeProbe.available() and isinstance(gates, list) and all(type(g) is str for g in gates) and type(fields_json) is str:
        reply = NativeProbe.request("--completion-probe", "finish-retrospective-default-plan", {
            "kind": "validate_record", "route_gates": gates, "fields_json": fields_json,
        })
        if isinstance(reply, dict) and reply.get("ok") is False and isinstance(reply.get("error"), str):
            raise ValueError(reply["error"])
        if isinstance(reply, dict) and set(reply) == {"ok", "fields"} and reply["ok"] is True and isinstance(reply["fields"], dict) and reply["fields"]:
            fields = reply["fields"]
    if fields is None:
        if RETROSPECTIVE_GATE not in gates:
            raise ValueError("this route has no retrospective check")
        fields = json.loads(fields_json)
        if not isinstance(fields, dict) or not fields:
            raise ValueError('--retrospective-record expects a JSON object of retrospective gate fields')
    record = _normalize_gate_record({"gate": RETROSPECTIVE_GATE, "fields": fields})
    entries = record_hook_gate_batch(args, [record])
    return ["retrospective check: recorded at finish", *_auto_bridge_retrospective_if_needed(args, entries)]
