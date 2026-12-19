"""Dispatch verification policy over canonical observed execution receipts.

Owner: DispatchVerification; allowed imports: stdlib, ExecutionReceipts and
read-only verification command formatting and bounded native transport;
forbidden: test/provider execution, writes or receipt claims from worker prose.
Callers/tests: dispatch completion/launch; test_workflow_dispatch_verification.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from agent_next_verification import build_verify_command
from agent_verification_receipts import ExecutionReceipts
from support.native_probe_transport import NativeProbe
from support.stable_launcher import stable_launcher_path

PROCESS_COMPLETION = "process_completion"
CALLER_REPORT = "caller_report"
OBSERVED_VERIFICATION = "observed_verification"


def classify_worker_checks(packet):
    if not isinstance(packet, Mapping) or not isinstance(packet.get("checks"), list) or not packet["checks"]:
        return "missing"
    checks = packet["checks"]
    if all(type(item) is dict for item in checks):
        fields = [{key: item.get(key) for key in ("provenance", "cmd")} for item in checks]
        if all(value is None or type(value) is str for row in fields for value in row.values()):
            native = NativeProbe.request("--completion-probe", "dispatch-verification-classify", {"checks": fields})
            if native is not None and set(native) == {"classification"} and native["classification"] in (
                PROCESS_COMPLETION, CALLER_REPORT
            ):
                return native["classification"]
    return (PROCESS_COMPLETION if all(isinstance(item, Mapping)
        and item.get("provenance") == PROCESS_COMPLETION
        and item.get("cmd") == "worker process exit" for item in checks)
        else CALLER_REPORT)


def requires_verification(prepared, *, allow_findings=False, required_verification=None, authoring_policy=""):
    if required_verification is True:
        return True, {"selectors": [], "test_directory": "tests"}
    if isinstance(required_verification, Mapping):
        native = _native_verification_spec(required_verification)
        if native is not None:
            return native
        return _reference_spec(required_verification)
    if required_verification is False:
        return False, {}
    if required_verification is not None:
        return True, {'invalid': True}
    if isinstance(prepared, Mapping):
        if prepared.get("required_verification") is not None:
            return requires_verification(None, allow_findings=allow_findings,
                required_verification=prepared["required_verification"], authoring_policy=authoring_policy)
        # Parent route gates belong to the lead, including with capsule reuse.
        # Legacy worker completion never certifies those gates. Only an explicit
        # per-worker declaration opts into execution-backed completion checks.
    return False, {}


def _reference_spec(required_verification):
    selectors = required_verification.get("selectors", [])
    directory = required_verification.get('test_directory', 'tests')
    if (type(required_verification.get('required', True)) is not bool
            or set(required_verification) - {'required', 'selectors', 'test_directory'}
            or not isinstance(selectors, list) or len(selectors) > 64
            or not all(isinstance(s, str) and s and len(s) <= 240
                       and all(part.isidentifier() for part in s.split('.')) for s in selectors)
            or not isinstance(directory, str) or not directory or Path(directory).is_absolute()
            or '..' in Path(directory).parts):
        return True, {'invalid': True}
    return required_verification.get("required", True) is True, {
        "selectors": selectors, "test_directory": str(required_verification.get("test_directory") or "tests")}


def _prepared_declaration(declaration):
    # JSON encodes tuples as arrays. Keep Python-only mappings and selectors
    # under the reference contract instead of changing their validation.
    if type(declaration) is not dict or any(type(key) is not str for key in declaration):
        return None
    selectors = declaration.get("selectors", [])
    if type(selectors) is not list or any(type(selector) is not str for selector in selectors):
        return None
    if type(declaration.get("test_directory", "")) is not str:
        return None
    if type(declaration.get("required", True)) is not bool:
        return None
    return {"declaration": declaration}


def _native_verification_spec(declaration):
    payload = _prepared_declaration(declaration)
    if payload is None:
        return None
    result = NativeProbe.request("--completion-probe", "dispatch-verification-spec", payload)
    return _bound_spec(declaration, result)


def _bound_spec(declaration, result):
    if not isinstance(result, dict) or set(result) != {"required", "spec"} or type(result["required"]) is not bool:
        return None
    spec = result["spec"]
    if result["required"] is True and spec == {"invalid": True} and spec["invalid"] is True:
        return True, spec
    required, expected = _reference_spec(declaration)
    if spec == expected and result["required"] is required:
        return result["required"], spec
    return None


def _planning_context(prepared, working_dir):
    prepared_obj = None
    if isinstance(prepared, Mapping):
        prepared_obj = {
            k: str(prepared[k]) if isinstance(prepared.get(k), Path) else prepared.get(k)
            for k in ("rules", "worker_owned_verification", "worker_preflight_evidence", "preflight_evidence")
            if k in prepared
        }
    return {"prepared": prepared_obj, "working_dir": str(working_dir) if working_dir else ""}


def _combined_plan(packet, declaration, prepared, working_dir):
    if not NativeProbe.available() or type(packet) is not dict:
        return None
    if declaration is None and isinstance(prepared, Mapping):
        declaration = prepared.get("required_verification")
    payload = _prepared_declaration(declaration)
    checks = packet.get("checks")
    if (payload is None or set(declaration) - {"required", "selectors", "test_directory"}
            or type(checks) is not list or not checks or any(type(row) is not dict for row in checks)):
        return None
    fields = [{key: item.get(key) for key in ("provenance", "cmd")} for item in checks]
    if any(value is not None and type(value) is not str for row in fields for value in row.values()):
        return None
    reply = NativeProbe.request("--completion-probe", "dispatch-verification-plan", {
        **payload, "checks": fields, **_planning_context(prepared, working_dir),
    })
    if type(reply) is not dict or set(reply) != {"classification", "required", "spec", "plan"}:
        return None
    classification = reply["classification"]
    bound = _bound_spec(declaration, {key: reply[key] for key in ("required", "spec")})
    if classification not in (PROCESS_COMPLETION, CALLER_REPORT) or bound is None:
        return None
    return classification, *bound, reply["plan"]


def _native_assessment_plan(classification, required, spec, prepared, working_dir):
    if not NativeProbe.available():
        return None
    return NativeProbe.request("--completion-probe", "dispatch-verification-plan", {
        "classification": classification, "required": required, "spec": spec,
        **_planning_context(prepared, working_dir),
    })


def _native_assessment_verdict(classification, candidates):
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "dispatch-verification-verdict", {
        "classification": classification,
        "candidates": candidates,
    })
    if not isinstance(reply, dict) or not isinstance(reply.get("verdict"), dict):
        return None
    retry_path = reply.get("retry_evidence_path")
    if retry_path is not None and not isinstance(retry_path, str):
        return None
    return reply["verdict"], retry_path


def assess_completion_verification(packet, *, prepared=None, required_verification=None,
                                  allow_findings=False, working_dir=None, authoring_policy=""):
    batch = _combined_plan(packet, required_verification, prepared, working_dir)
    if batch is None:
        classification = classify_worker_checks(packet)
        required, spec = requires_verification(prepared, allow_findings=allow_findings,
            required_verification=required_verification, authoring_policy=authoring_policy)
        planned = _native_assessment_plan(classification, required, spec, prepared, working_dir)
    else:
        classification, required, spec, planned = batch
    # An early reply cannot substitute for observed verification.
    result = {"verification_required": required, "satisfied": not required,
              "classification": classification, "reason": "verification_not_required"}
    if not required:
        return result
    if spec.get('invalid'):
        return {**result, 'reason': 'invalid_required_verification'}
    if not isinstance(prepared, Mapping) or not prepared.get("rules") or not working_dir:
        return {**result, "reason": "missing_handoff_evidence_context"}
    reader = ExecutionReceipts(working_dir, prepared["rules"])
    evidence_keys = ("worker_preflight_evidence",) if prepared.get("worker_owned_verification") is True else (
        "worker_preflight_evidence", "preflight_evidence")
    expected_paths = [str(prepared[key]) for key in evidence_keys if prepared.get(key)]
    evidence_paths = planned["evidence_paths"] if planned == {"evidence_paths": expected_paths} else expected_paths
    candidates = []
    for raw_evidence in evidence_paths:
        # Keep the lexical path; resolving first would conceal a symlink.
        evidence = Path(raw_evidence)
        observed = reader.inspect_selection(evidence, selectors=spec["selectors"],
                                            test_directory=spec["test_directory"])
        candidates.append({"evidence_path": raw_evidence, "observed": observed})
        if observed["ok"]:
            break
    native = _native_assessment_verdict(classification, candidates)
    expected, retry = _observed_verdict(result, candidates)
    if (native is not None and native[0] == expected and native[1] == retry
            and native[0]["satisfied"] is expected["satisfied"]
            and native[0]["verification_required"] is True):
        verdict = dict(native[0])
    else:
        verdict = expected
    if retry:
        verdict["retry_command"] = build_verify_command(
            str(stable_launcher_path()), Path(working_dir), prepared["rules"],
            Path(retry), verdict["missing_selectors"], test_directory=spec["test_directory"])
    return verdict


def _observed_verdict(result, candidates):
    """Bind the native decision to inspected receipts before using a retry path."""
    best = retry = None
    for row in candidates:
        observed = row["observed"]
        if observed["ok"]:
            execution_ids = observed.get("execution_ids") or [observed["id"]]
            reference = {"execution_id": execution_ids[0]} if len(execution_ids) == 1 else {}
            return {**result, "satisfied": True, "classification": OBSERVED_VERIFICATION,
                    "reason": observed["reason"], "execution_ids": execution_ids, **reference}, None
        missing = observed.get("missing_selectors", [])
        if best is None or len(missing) < len(best["missing_selectors"]):
            best = {"reason": observed["reason"], "missing_selectors": missing}
            retry = None
            if missing and observed["reason"] not in {"foreign_verification_path", "foreign_preflight_binding",
                                                      "noncanonical_verification_path", "mismatched_test_directory"}:
                retry = row["evidence_path"]
    return {**result, **(best or {"reason": "missing_canonical_preflight"})}, retry
