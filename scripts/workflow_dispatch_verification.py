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


def _native_verification_spec(declaration):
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
    result = NativeProbe.request("--completion-probe", "dispatch-verification-spec", {"declaration": declaration})
    if result is None or set(result) != {"required", "spec"} or type(result["required"]) is not bool:
        return None
    spec = result["spec"]
    if result["required"] is True and spec == {"invalid": True} and spec["invalid"] is True:
        return True, spec
    expected = {"selectors": selectors, "test_directory": declaration.get("test_directory", "tests")}
    if spec == expected and result["required"] is declaration.get("required", True):
        return result["required"], spec
    return None


def assess_completion_verification(packet, *, prepared=None, required_verification=None,
                                  allow_findings=False, working_dir=None, authoring_policy=""):
    classification = classify_worker_checks(packet)
    required, spec = requires_verification(prepared, allow_findings=allow_findings,
        required_verification=required_verification, authoring_policy=authoring_policy)
    result = {"verification_required": required, "satisfied": not required,
              "classification": classification, "reason": "verification_not_required"}
    if not required:
        return result
    if spec.get('invalid'):
        return {**result, 'reason': 'invalid_required_verification'}
    if not isinstance(prepared, Mapping) or not prepared.get("rules") or not working_dir:
        return {**result, "reason": "missing_handoff_evidence_context"}
    reader = ExecutionReceipts(working_dir, prepared["rules"])
    best = None
    evidence_keys = ("worker_preflight_evidence",) if prepared.get("worker_owned_verification") is True else (
        "worker_preflight_evidence", "preflight_evidence")
    for key in evidence_keys:
        if not prepared.get(key):
            continue
        # Keep the lexical path; resolving first would conceal a symlink.
        evidence = Path(str(prepared[key]))
        observed = reader.inspect_selection(evidence, selectors=spec["selectors"],
                                            test_directory=spec["test_directory"])
        if observed["ok"]:
            execution_ids = observed.get("execution_ids") or [observed["id"]]
            reference = {"execution_id": execution_ids[0]} if len(execution_ids) == 1 else {}
            return {**result, "satisfied": True, "classification": OBSERVED_VERIFICATION,
                    "reason": observed["reason"], "execution_ids": execution_ids, **reference}
        missing = observed.get("missing_selectors", [])
        if best is None or len(missing) < len(best.get("missing_selectors", [])):
            best = {"reason": observed["reason"], "missing_selectors": missing}
            if missing and observed["reason"] not in {"foreign_verification_path", "foreign_preflight_binding",
                                                      "noncanonical_verification_path", "mismatched_test_directory"}:
                best["retry_command"] = build_verify_command(
                    str(stable_launcher_path()), Path(working_dir), prepared["rules"], evidence, missing,
                    test_directory=spec["test_directory"])
    return {**result, **(best or {"reason": "missing_canonical_preflight"})}
