"""Structural repair receipts.

Owner/import boundary: allowlisted check execution may use route, repair-ledger,
and atomic-state helpers, never prose parsers or canonical writers.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule_docs import required_doc_baseline_sha256
from agent_execution_capsule_state import atomic_write_json, read_json_object, sha256_file
from agent_gate_evidence import (
    GateEvidenceAccessError,
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
)
from agent_repair_ledger import (
    checkpoint_failure_signature,
    checkpoint_has_recorded_failure,
    failure_signature,
    record_failure_checkpoints,
    repair_checkpoint_path_for_preflight,
)
from agent_route_state import preflight_evidence_sha256, required_docs_for_route, route_fingerprint
from agent_repair_receipt_validation import validate_repair_receipt
from agent_verification_command import (
    Runner,
    VERIFICATION_KINDS,
    resolve_verification_target,
    run_verification_command,
    verification_command,
    verification_target_is_changed,
    verification_workdir,
)
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


SCHEMA_VERSION = 1


def _native_receipt_core(
    *, checkpoint_text: str, failure_sig: str, preflight_sha: str, route_fp: str,
    target_scope: str, target_relative: str, target_sha: str, verification_kind: str,
    test_selector: str, returncode: int, stderr: str, state_dir: Path,
) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "repair-verification-plan", {
        "kind": "receipt_core",
        "checkpoint": checkpoint_text,
        "failure_signature": failure_sig,
        "preflight_evidence_sha256": preflight_sha,
        "route_fingerprint": route_fp,
        "target_scope": target_scope,
        "target_relative": target_relative,
        "target_sha256": target_sha,
        "verification_kind": verification_kind,
        "test_selector": test_selector,
        "returncode": returncode,
        "stderr": stderr,
        "state_dir": str(state_dir),
    })
    if (isinstance(reply, dict)
            and set(reply) == {"core", "receipt_id", "status", "destination_default", "diagnostic"}
            and isinstance(reply["core"], dict)
            and type(reply["receipt_id"]) is str and len(reply["receipt_id"]) == 24
            and reply["status"] in ("SUCCESS", "FAIL")
            and type(reply["destination_default"]) is str and reply["destination_default"]
            and (reply["diagnostic"] is None or type(reply["diagnostic"]) is str)):
        return reply
    return None


def create_repair_receipt(
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
    preflight: dict[str, Any],
    target: str,
    checkpoint: str,
    verification_kind: str,
    test_selector: str = "",
    output_path: Path | None = None,
    runner: Runner | None = None,
) -> dict[str, Any]:
    route = preflight.get("route") or {}
    checkpoint_text = checkpoint.strip()
    if verification_kind not in VERIFICATION_KINDS:
        return {"created": False, "reason": "unsupported_verification_kind"}
    if not checkpoint_text:
        return {"created": False, "reason": "checkpoint_not_failed"}
    if not checkpoint_has_recorded_failure(
        route=route, evidence_path=evidence_path, checkpoint=checkpoint_text
    ):
        _record_structural_preflight_failure(
            preflight=preflight,
            evidence_path=evidence_path,
            checkpoint=checkpoint_text,
        )
    if not checkpoint_has_recorded_failure(
        route=route, evidence_path=evidence_path, checkpoint=checkpoint_text
    ):
        return {"created": False, "reason": "checkpoint_not_failed"}
    resolved = resolve_verification_target(project, rules, target)
    if resolved is None or not resolved[0].is_file():
        return {"created": False, "reason": "target_not_found"}
    target_path, target_scope, target_relative, target_root = resolved
    if not verification_target_is_changed(
        target_root,
        target_path,
        preflight=preflight,
        target_relative=target_relative,
    ):
        return {"created": False, "reason": "target_not_changed"}
    command = verification_command(
        project=project,
        rules=rules,
        target=target_path,
        verification_kind=verification_kind,
        test_selector=test_selector,
    )
    if not command:
        return {"created": False, "reason": "invalid_verification_contract"}

    execute = runner or run_verification_command
    result = execute(
        command,
        verification_workdir(
            verification_kind=verification_kind,
            target_root=target_root,
            rules=rules,
        ),
    )
    returncode = int(result.get("returncode", 1))
    state_dir = project_state_dir_target(project)
    failure_sig = checkpoint_failure_signature(
        route=route,
        evidence_path=evidence_path,
        checkpoint=checkpoint_text,
    )
    preflight_sha = preflight_evidence_sha256(evidence_path)
    route_fp = route_fingerprint(route)
    target_sha = sha256_file(target_path)
    stderr_text = str(result.get("stderr") or "")
    native_core = _native_receipt_core(
        checkpoint_text=checkpoint_text,
        failure_sig=failure_sig,
        preflight_sha=preflight_sha,
        route_fp=route_fp,
        target_scope=target_scope,
        target_relative=target_relative,
        target_sha=target_sha,
        verification_kind=verification_kind,
        test_selector=test_selector,
        returncode=returncode,
        stderr=stderr_text,
        state_dir=state_dir,
    )
    if native_core is not None:
        core = native_core["core"]
        receipt_id = native_core["receipt_id"]
        status = native_core["status"]
        destination = output_path or Path(native_core["destination_default"])
        failure_diagnostic = native_core["diagnostic"]
    else:
        status = "SUCCESS" if returncode == 0 else "FAIL"
        core = {
            "schema_version": SCHEMA_VERSION,
            "checkpoint": checkpoint_text,
            "failure_signature": failure_sig,
            "preflight_evidence_sha256": preflight_sha,
            "route_fingerprint": route_fp,
            "target_scope": target_scope,
            "target_relative": target_relative,
            "target_sha256": target_sha,
            "verification_kind": verification_kind,
            "test_selector": test_selector if verification_kind == "unittest" else "",
            "returncode": returncode,
            "status": status,
        }
        receipt_id = hashlib.sha256(
            json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:24]
        destination = output_path or state_dir / "repair-verification" / f"{receipt_id}.json"
        failure_diagnostic = None
    payload = {
        **core,
        "receipt_id": receipt_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        destination = destination.resolve()
        destination.relative_to(state_dir.resolve())
        atomic_write_json(destination, payload)
    except (OSError, ValueError):
        return {"created": False, "reason": "receipt_write_failed"}
    response = {
        "created": True,
        "receipt_path": str(destination),
        "receipt_id": receipt_id,
        "status": status,
        "returncode": returncode,
    }
    if returncode == 0:
        doc_receipt = _record_repaired_required_doc_receipt(
            rules=rules,
            evidence_path=evidence_path,
            preflight=preflight,
            route=route,
            target_path=target_path,
            target_scope=target_scope,
            target_relative=target_relative,
            target_root=target_root,
            verified_sha256=core["target_sha256"],
            checkpoint=checkpoint_text,
            verification_kind=verification_kind,
            receipt_id=receipt_id,
            receipt_path=destination,
        )
        if doc_receipt is not None:
            response["documentation_receipt"] = doc_receipt
    elif failure_diagnostic is not None:
        response["diagnostic"] = failure_diagnostic
    else:
        response["diagnostic"] = f"verification command failed with exit {returncode}"
        if (
            verification_kind == "unittest"
            and f"ModuleNotFoundError: No module named '{test_selector}'"
            in stderr_text
        ):
            response["diagnostic"] += (
                "; unittest could not import the selected module. Use an importable "
                "dotted selector from the target root (for example tests.test_example); "
                "no alternate tests were run."
            )
    return response


def _record_repaired_required_doc_receipt(
    *,
    rules: Path,
    evidence_path: Path,
    preflight: dict[str, Any],
    route: dict[str, Any],
    target_path: Path,
    target_scope: str,
    target_relative: str,
    target_root: Path,
    verified_sha256: str,
    checkpoint: str,
    verification_kind: str,
    receipt_id: str,
    receipt_path: Path,
) -> dict[str, Any] | None:
    """Bind a documentation drift receipt when repair-verify checks one exact rules-root required doc."""
    try:
        root_matches = target_root.resolve() == rules.resolve()
    except OSError:
        return None
    req_docs = list(required_docs_for_route(route))
    has_baseline = required_doc_baseline_sha256(evidence_path, preflight, target_relative) is not None
    current_sha = sha256_file(target_path) if (target_scope == "rules" and root_matches and target_relative in set(req_docs) and has_baseline) else ""
    doc_fields = None
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "repair-verification-plan", {
            "kind": "doc_receipt_plan",
            "target_scope": target_scope,
            "target_root_matches_rules": root_matches,
            "target_relative": target_relative,
            "required_docs": req_docs,
            "has_baseline_sha256": has_baseline,
            "current_sha256": current_sha,
            "verified_sha256": verified_sha256,
            "checkpoint": checkpoint,
            "verification_kind": verification_kind,
            "receipt_id": receipt_id,
            "receipt_path": str(receipt_path),
        })
        if isinstance(reply, dict):
            if reply == {"action": "none"}:
                return None
            if reply.get("action") == "reject" and isinstance(reply.get("receipt"), dict):
                return reply["receipt"]
            if (reply.get("action") == "record" and isinstance(reply.get("fields"), dict)
                    and all(type(k) is str and type(v) is str for k, v in reply["fields"].items())):
                doc_fields = reply["fields"]
    if doc_fields is None:
        if target_scope != "rules" or not root_matches or target_relative not in set(req_docs) or not has_baseline:
            return None
        if current_sha != verified_sha256:
            return {
                "recorded": False,
                "target": target_relative,
                "reason": "target_changed_after_verification",
            }
        doc_fields = {
            "decision": "updated",
            "target": target_relative,
            "reason": (
                f"verified rules-root required-doc repair at checkpoint "
                f"{checkpoint} ({verification_kind}, receipt {receipt_id})"
            ),
            "resume_checkpoint": checkpoint,
            "repair_evidence": str(receipt_path),
        }
    try:
        entry = record_gate_evidence(
            evidence_path=evidence_path,
            preflight=preflight,
            gate="documentation",
            status="SUCCESS",
            source="repair-verify",
            fields=doc_fields,
        )
    except (GateEvidenceAccessError, OSError, ValueError) as exc:
        return {
            "recorded": False,
            "target": target_relative,
            "reason": str(exc),
        }
    fields = entry.get("fields") or {}
    if fields.get("final_sha256") != verified_sha256:
        return {
            "recorded": False,
            "target": target_relative,
            "reason": "recorded_receipt_hash_mismatch",
        }
    return {
        "recorded": True,
        "target": target_relative,
        "baseline_sha256": str(fields.get("baseline_sha256") or ""),
        "final_sha256": str(fields.get("final_sha256") or ""),
        "final_size_bytes": str(fields.get("final_size_bytes") or ""),
    }


def _record_structural_preflight_failure(
    *,
    preflight: dict[str, Any],
    evidence_path: Path,
    checkpoint: str,
) -> None:
    if checkpoint != "preflight":
        _record_failed_gate_checkpoint(preflight, evidence_path, checkpoint)
        return

    failed_checks: list[str] | None = None
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "repair-verification-plan", {
            "kind": "failure_checkpoint_plan",
            "checkpoint": "preflight",
            "preflight": {
                name: {"returncode": int((preflight.get(name) or {}).get("returncode", 0))}
                for name in ("route_command", "git_status", "vibeguard")
            },
        })
        if isinstance(reply, dict):
            if reply == {"action": "skip"}:
                return
            if (reply.get("action") == "record_preflight"
                    and isinstance(reply.get("failed_checks"), list)
                    and all(type(c) is str for c in reply["failed_checks"])):
                failed_checks = reply["failed_checks"]
    if failed_checks is None:
        failed_checks = [
            name
            for name in ("route_command", "git_status", "vibeguard")
            if int((preflight.get(name) or {}).get("returncode", 0)) != 0
        ]
    if not failed_checks:
        return

    signature = failure_signature(failed_checks)
    record_failure_checkpoints(
        evidence_path=evidence_path,
        preflight=preflight,
        checkpoints=[checkpoint],
        signature=signature,
        checkpoint_signatures={checkpoint: signature},
    )


def _record_failed_gate_checkpoint(
    preflight: dict[str, Any], evidence_path: Path, checkpoint: str
) -> None:
    """External test runners record FAIL through gate, without failing a hook."""
    route = preflight.get("route") or {}
    _, diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=evidence_path)
    prior = read_json_object(repair_checkpoint_path_for_preflight(evidence_path)) or {}
    current_sha = preflight_evidence_sha256(evidence_path)
    sig_input: str | None = None
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "repair-verification-plan", {
            "kind": "failure_checkpoint_plan",
            "checkpoint": checkpoint,
            "has_warnings": bool(diagnostics["warnings"]),
            "failed_gates": {
                k: {"source": str(v.get("source") or ""), "evidence": str(v.get("evidence") or "")}
                for k, v in (diagnostics.get("failed_gates") or {}).items()
                if type(k) is str and isinstance(v, dict)
            },
            "prior_has_attempts": bool(prior.get("repair_attempts")),
            "prior_preflight_sha256": str(prior.get("preflight_evidence_sha256") or ""),
            "current_preflight_sha256": current_sha,
        })
        if isinstance(reply, dict):
            if reply == {"action": "skip"}:
                return
            if reply.get("action") == "record_gate" and type(reply.get("signature_input")) is str:
                sig_input = reply["signature_input"]
    if sig_input is None:
        gate = "review hook" if checkpoint == "review" else checkpoint
        failed = diagnostics["failed_gates"].get(gate)
        if diagnostics["warnings"] or not failed:
            return
        # A resumed preflight may have a fresh gate ledger but stale repair binding.
        # Never import it as a fresh failure when doing so would reset a used retry.
        if prior.get("repair_attempts") and prior.get("preflight_evidence_sha256") != current_sha:
            return
        sig_input = f"{checkpoint}:{failed['source']}:{failed['evidence']}"
    signature = failure_signature([sig_input])
    signatures = {
        name: checkpoint_failure_signature(route=route, evidence_path=evidence_path, checkpoint=name)
        for name in prior.get("failed_checkpoints", [])
        if checkpoint_has_recorded_failure(route=route, evidence_path=evidence_path, checkpoint=name)
    }
    signatures[checkpoint] = signature
    record_failure_checkpoints(
        evidence_path=evidence_path, preflight=preflight,
        checkpoints=list(signatures), signature=signature,
        checkpoint_signatures=signatures,
    )
