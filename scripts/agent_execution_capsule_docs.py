"""Required-document snapshot helpers for execution capsules."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_execution_capsule_state import (
    capsule_path_for_evidence,
    contained_doc_path,
    doc_hash_record,
    exact_capsule_policy,
    execution_capsule_binding_fingerprint,
    is_sha256,
    native_capsule_probe,
    preflight_snapshot_binding_fingerprint,
    read_json_object,
)
from agent_route_state import (
    preflight_evidence_sha256,
    required_docs_for_route,
    route_fingerprint,
)
from agent_repair_ledger import checkpoint_has_recorded_failure
from agent_repair_receipt_validation import validate_repair_receipt
from support.native_doc_transcript import hash_docs


REQUIRED_DOC_RECEIPT_VERSION = "1"


def current_required_docs(
    rules: Path,
    route: dict[str, Any],
) -> list[dict[str, Any]] | None:
    records: list[dict[str, Any]] = []
    try:
        expected = required_docs_for_route(route)
        native = hash_docs(rules, expected)
        if native is not None:
            return native
        for relative in expected:
            records.append(doc_hash_record(relative, contained_doc_path(rules, relative)))
    except (OSError, ValueError):
        return None
    return records


def bind_required_doc_update_receipt(
    *,
    evidence_path: Path,
    gate: str,
    status: str,
    fields: dict[str, str],
) -> dict[str, str]:
    """Bind a documented required-doc decision to its pre- and post-edit bytes.

    The gate writer, rather than the caller, owns these hashes.  That keeps the
    pre-edit snapshot immutable while allowing finish to recognize one exact
    documented final artifact without turning the documentation decision into
    a blanket hash-check bypass.

    ``unchanged`` earns a receipt for the same reason ``updated`` does. The
    shared rules root is read by every project and worktree at once, so a
    concurrent session can rewrite a required document while this run is still
    working. That run did not touch the document and cannot honestly claim it
    did, yet the only recovery used to be ``decision=updated`` -- so the honest
    answer was the one the gate refused, and finish became unsatisfiable
    through no fault of the run. ``unchanged`` says the true thing instead: the
    run did not change the document, re-read it at the bytes recorded here, and
    found the work still conforms. The evidence validator already makes that
    decision name the document and say why it still covers the change, and the
    hashes below still come from the writer, so this records a claim rather
    than skipping the comparison.
    """

    if (
        gate != "documentation"
        or status != "SUCCESS"
        or fields.get("decision", "").strip().lower() not in {"updated", "unchanged"}
    ):
        return fields

    preflight = read_json_object(evidence_path)
    if not preflight or preflight.get("invalid_json"):
        raise ValueError("required-doc update receipt requires valid preflight evidence")
    route = preflight.get("route") or {}
    target = fields.get("target", "").strip()
    if target not in set(required_docs_for_route(route)):
        return fields
    # The repair proof answers "why is this run editing a document its route
    # does not own", so it is owed by an edit and only by an edit. A run that
    # reports `unchanged` is not editing anything: it is saying a concurrent
    # session changed the document, that it re-read the result, and that the
    # work still conforms. Demanding a repair receipt there asked the run to
    # produce proof of a failure it never had -- and the finish message that
    # sends it here says in the same breath not to run repair-verify, so the
    # honest run on a route without a documentation gate had no exit at all.
    if fields.get("decision", "").strip().lower() == "updated" and "documentation" not in {
        str(item) for item in (route.get("gates") or [])
    }:
        _validate_off_route_required_doc_repair(
            evidence_path=evidence_path,
            preflight=preflight,
            route=route,
            target=target,
            fields=fields,
        )

    baseline = _required_doc_baseline(evidence_path, preflight, target)
    if baseline is None:
        raise ValueError(
            f"required-doc update receipt has no trusted pre-edit baseline: {target}"
        )
    rules_value = preflight.get("rules")
    if not isinstance(rules_value, str) or not rules_value.strip():
        raise ValueError("required-doc update receipt requires a rules root")
    try:
        rules = Path(rules_value).expanduser().resolve()
        final = doc_hash_record(target, contained_doc_path(rules, target))
    except (OSError, RuntimeError, ValueError) as error:
        raise ValueError(
            f"required-doc update receipt cannot hash final artifact: {target}"
        ) from error

    bound = dict(fields)
    bound.update(
        {
            "artifact_receipt_version": REQUIRED_DOC_RECEIPT_VERSION,
            "baseline_sha256": str(baseline["sha256"]),
            "final_sha256": str(final["sha256"]),
            "final_size_bytes": str(final["size_bytes"]),
        }
    )
    return bound


def _validate_off_route_required_doc_repair(
    *,
    evidence_path: Path,
    preflight: dict[str, Any],
    route: dict[str, Any],
    target: str,
    fields: dict[str, str],
) -> None:
    """Require structural repair or verified skill-maintenance proof before an off-route receipt is minted."""

    maintenance_candidate = fields.get("maintenance_candidate_id", "").strip()
    if maintenance_candidate:
        from agent_global_lessons import state_home
        from agent_skill_state import completed_path, read_json, skill_name_segment, valid_candidate_record

        completed = read_json(state_home() / completed_path(maintenance_candidate))
        if (
            valid_candidate_record(completed, maintenance_candidate, expected_status="applied")
            and completed.get("maintenance_outcome") == "applied"
            and str(completed.get("promotion_target") or "") == skill_name_segment(target)
        ):
            return
        raise ValueError("off-route required-doc skill maintenance proof is invalid")

    checkpoint = fields.get("resume_checkpoint", "").strip()
    repair_evidence = fields.get("repair_evidence", "").strip()
    if not checkpoint or not repair_evidence:
        raise ValueError(
            "off-route required-doc update receipt requires resume_checkpoint "
            "and repair_evidence from repair-verify"
        )
    if not checkpoint_has_recorded_failure(
        route=route,
        evidence_path=evidence_path,
        checkpoint=checkpoint,
    ):
        raise ValueError(
            "off-route required-doc update receipt requires an actual failed checkpoint"
        )
    project_value = preflight.get("project")
    rules_value = preflight.get("rules")
    if not isinstance(project_value, str) or not isinstance(rules_value, str):
        raise ValueError(
            "off-route required-doc update receipt requires project and rules roots"
        )
    project = Path(project_value).expanduser().resolve()
    rules = Path(rules_value).expanduser().resolve()
    receipt_path = Path(repair_evidence).expanduser()
    if not receipt_path.is_absolute():
        receipt_path = project / receipt_path
    failures = validate_repair_receipt(
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        preflight=preflight,
        target=str(contained_doc_path(rules, target)),
        checkpoint=checkpoint,
        receipt_path=receipt_path,
    )
    if failures:
        raise ValueError(
            "off-route required-doc update receipt repair evidence is invalid: "
            + "; ".join(failures)
        )


def evaluate_required_doc_receipt_policy(
    *, gate: str, status: str, decision: str, target: str, preflight_valid: bool,
    route_required_docs: list[str], route_gates: list[str],
    maintenance_candidate_id: str = "", maintenance_proof_valid: bool = False,
    resume_checkpoint: str = "", repair_evidence: str = "",
    checkpoint_has_failure: bool = False, has_project_and_rules: bool = True,
    repair_failures: list[str] | None = None, baseline_sha256: str | None = None,
    rules_non_empty: bool = True,
) -> dict[str, Any]:
    """Fail-closed required-doc receipt admission and off-route repair gating."""
    norm_dec = decision.strip().lower()
    norm_target = target.strip()
    repairs = list(repair_failures or [])
    if gate != "documentation" or status != "SUCCESS" or norm_dec not in {"updated", "unchanged"}:
        fb = {"action": "passthrough", "requires_off_route_proof": False, "error": None}
    elif not preflight_valid:
        fb = {"action": "reject", "requires_off_route_proof": False,
              "error": "required-doc update receipt requires valid preflight evidence"}
    elif norm_target not in set(route_required_docs):
        fb = {"action": "passthrough", "requires_off_route_proof": False, "error": None}
    else:
        off_route = norm_dec == "updated" and "documentation" not in set(route_gates)
        error: str | None = None
        if off_route:
            if maintenance_candidate_id.strip():
                if not maintenance_proof_valid:
                    error = "off-route required-doc skill maintenance proof is invalid"
            elif not resume_checkpoint.strip() or not repair_evidence.strip():
                error = ("off-route required-doc update receipt requires resume_checkpoint "
                         "and repair_evidence from repair-verify")
            elif not checkpoint_has_failure:
                error = "off-route required-doc update receipt requires an actual failed checkpoint"
            elif not has_project_and_rules:
                error = "off-route required-doc update receipt requires project and rules roots"
            elif repairs:
                error = "off-route required-doc update receipt repair evidence is invalid: " + "; ".join(repairs)
        if error is None and not is_sha256(baseline_sha256):
            error = f"required-doc update receipt has no trusted pre-edit baseline: {norm_target}"
        if error is None and not rules_non_empty:
            error = "required-doc update receipt requires a rules root"
        fb = {"action": "bind" if error is None else "reject",
              "requires_off_route_proof": off_route, "error": error}
    return exact_capsule_policy("capsule-doc-receipt-policy", {
        "mode": "admit_bind", "gate": gate, "status": status, "decision": decision, "target": target,
        "preflight_valid": bool(preflight_valid), "route_required_docs": list(route_required_docs),
        "route_gates": list(route_gates), "maintenance_candidate_id": maintenance_candidate_id,
        "maintenance_proof_valid": bool(maintenance_proof_valid),
        "resume_checkpoint": resume_checkpoint, "repair_evidence": repair_evidence,
        "checkpoint_has_failure": bool(checkpoint_has_failure),
        "has_project_and_rules": bool(has_project_and_rules), "repair_failures": repairs,
        "baseline_sha256": baseline_sha256, "rules_non_empty": bool(rules_non_empty),
    }, fb)


def validated_required_doc_update_receipt(
    fields: dict[str, str],
) -> dict[str, str] | None:
    """Return a normalized trusted-receipt shape or fail closed."""

    baseline = fields.get("baseline_sha256")
    final = fields.get("final_sha256")
    final_size = fields.get("final_size_bytes")
    if (
        fields.get("artifact_receipt_version") != REQUIRED_DOC_RECEIPT_VERSION
        or not is_sha256(baseline)
        or not is_sha256(final)
        or not isinstance(final_size, str)
        or not final_size.isdigit()
    ):
        fb: dict[str, Any] = {"valid": False, "receipt": None}
    else:
        fb = {
            "valid": True,
            "receipt": {
                "artifact_receipt_version": REQUIRED_DOC_RECEIPT_VERSION,
                "baseline_sha256": baseline,
                "final_sha256": final,
                "final_size_bytes": final_size,
            },
        }
    verdict = exact_capsule_policy("capsule-doc-receipt-policy", {
        "mode": "validate_receipt", "fields": fields,
    }, fb)
    return verdict["receipt"] if verdict["valid"] else None


def required_doc_failures(
    recorded: list[dict[str, Any]],
    rules: Path,
    route: dict[str, Any],
    documented_updates: dict[str, dict[str, str]] | None = None,
) -> list[str]:
    expected = required_docs_for_route(route)
    if [str(item.get("path")) for item in recorded] != expected:
        return ["execution capsule required-doc manifest does not match"]
    if not recorded:
        return []
    update_receipts = documented_updates or {}
    if type(rules) is type(Path()) and all(type(item.get("path")) is str for item in recorded):
        native = native_capsule_probe("capsule-doc-drift", {
            "rules": str(rules), "recorded": recorded, "updates": update_receipts,
        })
        if native is not None:
            observed = native.get("failures")
            if type(observed) is list and all(type(item) is str for item in observed):
                return observed
    failures: list[str] = []
    observed_rows: list[dict[str, Any]] = []
    validated_receipts: dict[str, dict[str, str]] = {}
    for item in recorded:
        relative = str(item["path"])
        try:
            current = doc_hash_record(relative, contained_doc_path(rules, relative))
        except (OSError, ValueError):
            observed_rows.append({"path": relative, "available": False, "size_bytes": 0, "sha256": ""})
            failures.append(f"execution capsule required doc is unavailable: {relative}")
            continue
        observed_rows.append({
            "path": relative, "available": True,
            "size_bytes": current["size_bytes"], "sha256": current["sha256"],
        })
        receipt = validated_required_doc_update_receipt(
            update_receipts.get(relative, {})
        )
        if receipt is not None:
            validated_receipts[relative] = receipt
            if receipt["baseline_sha256"] != item["sha256"]:
                failures.append(
                    "execution capsule required doc documentation baseline does not match: "
                    f"{relative}"
                )
            else:
                if (
                    current["size_bytes"] != int(receipt["final_size_bytes"])
                    or current["sha256"] != receipt["final_sha256"]
                ):
                    failures.append(
                        "execution capsule required doc changed after documentation evidence: "
                        f"{relative}"
                    )
                continue
        if current["size_bytes"] != item["size_bytes"]:
            failures.append(f"execution capsule required doc size changed: {relative}")
        if current["sha256"] != item["sha256"]:
            failures.append(f"execution capsule required doc hash changed: {relative}")
    return exact_capsule_policy("capsule-workspace-doc-policy", {
        "mode": "doc_drift_classify", "submode": "evaluate_docs",
        "expected_paths": expected, "recorded": recorded,
        "observed": observed_rows, "receipts": validated_receipts,
    }, {"failures": failures})["failures"]


def required_doc_baseline_sha256(
    evidence_path: Path,
    preflight: dict[str, Any],
    target: str,
) -> str | None:
    """Return the snapshot hash a required-doc drift failure compared against.

    It reads the same preflight snapshot or execution capsule record that the
    receipt validator binds `baseline_sha256` to, never Git, and returns None
    when that record is unavailable.
    """

    try:
        baseline = _required_doc_baseline(evidence_path, preflight, target)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return str(baseline["sha256"]) if baseline is not None else None


def _required_doc_baseline(
    evidence_path: Path,
    preflight: dict[str, Any],
    target: str,
) -> dict[str, Any] | None:
    route = preflight.get("route") or {}
    expected_route_fingerprint = route_fingerprint(route)
    snapshot = preflight.get("execution_snapshot")
    snap_valid = isinstance(snapshot, dict) and bool(preflight_snapshot_binding_fingerprint(snapshot))
    snap_route = bool(snap_valid and snapshot.get("route_fingerprint") == expected_route_fingerprint)
    snap_baseline = _doc_record_for_target(snapshot.get("required_docs"), target) if snap_route else None

    cap_valid = cap_route = cap_sha = False
    cap_baseline = None
    if snap_baseline is None:
        capsule = read_json_object(capsule_path_for_evidence(evidence_path))
        preflight_record = capsule.get("preflight_evidence")
        cap_valid = bool(execution_capsule_binding_fingerprint(capsule))
        cap_route = bool(cap_valid and capsule.get("route_fingerprint") == expected_route_fingerprint)
        cap_sha = bool(
            cap_route and isinstance(preflight_record, dict)
            and preflight_record.get("sha256") == preflight_evidence_sha256(evidence_path)
        )
        cap_baseline = _doc_record_for_target(capsule.get("required_docs"), target) if cap_sha else None

    expected_src = "snapshot" if snap_baseline is not None else ("capsule" if cap_baseline is not None else "none")
    chosen = exact_capsule_policy("capsule-workspace-doc-policy", {
        "mode": "doc_drift_classify", "submode": "baseline_source",
        "snapshot_valid": snap_valid, "snapshot_route_matches": snap_route,
        "snapshot_has_target": snap_baseline is not None,
        "capsule_valid": cap_valid, "capsule_route_matches": cap_route,
        "capsule_preflight_sha_matches": cap_sha, "capsule_has_target": cap_baseline is not None,
    }, {"source": expected_src})["source"]
    return snap_baseline if chosen == "snapshot" else (cap_baseline if chosen == "capsule" else None)


def _doc_record_for_target(records: Any, target: str) -> dict[str, Any] | None:
    found = None
    if isinstance(records, list):
        for item in records:
            if (
                isinstance(item, dict)
                and item.get("path") == target
                and type(item.get("size_bytes")) is int
                and item["size_bytes"] >= 0
                and is_sha256(item.get("sha256"))
            ):
                found = item
                break
    fb = {"found": found is not None, "record": found}
    verdict = exact_capsule_policy("capsule-refresh-policy", {
        "mode": "select_doc_record", "target": target, "records": records,
    }, fb)
    return verdict["record"] if verdict["found"] else None
