"""Fail-closed validation for structural failure-repair receipts."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import sha256_file
from agent_repair_ledger import checkpoint_failure_signature
from agent_route_state import preflight_evidence_sha256, route_fingerprint
from agent_verification_command import (
    UNITTEST_SELECTOR_RE,
    VERIFICATION_KINDS,
    resolve_verification_target,
    run_verification_command,
    verification_command,
    verification_workdir,
)
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


SCHEMA_VERSION = 1
RECEIPT_ID_RE = re.compile(r"^[a-f0-9]{24}$")


def validate_repair_receipt(
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
    preflight: dict[str, Any],
    target: str,
    checkpoint: str,
    receipt_path: Path,
) -> list[str]:
    route = preflight.get("route") or {}
    resolved_target = resolve_verification_target(project, rules, target)
    native = _native_validate_repair_receipt(
        project=project,
        evidence_path=evidence_path,
        route=route,
        checkpoint=checkpoint,
        receipt_path=receipt_path,
        resolved_target=resolved_target,
    )
    if native is not None:
        ok, failures, verification_kind, test_selector = native
        if not ok:
            return failures
        if resolved_target is None or not resolved_target[0].is_file():
            return ["--repair-target must name an existing file under project or rules root"]
        target_path, _, _, target_root = resolved_target
        return _execute_receipt_verification(
            project=project,
            rules=rules,
            target_path=target_path,
            target_root=target_root,
            verification_kind=verification_kind,
            test_selector=test_selector,
        )

    try:
        resolved_receipt = receipt_path.resolve()
        resolved_receipt.relative_to(project_state_dir_target(project).resolve())
        payload = json.loads(resolved_receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return ["--repair-evidence must name a project-local structural repair receipt"]
    if not isinstance(payload, dict):
        return ["--repair-evidence repair receipt must be a JSON object"]

    failures: list[str] = []
    if resolved_target is None or not resolved_target[0].is_file():
        return ["--repair-target must name an existing file under project or rules root"]
    target_path, target_scope, target_relative, target_root = resolved_target
    # Creation already attests that the target changed. A later commit of
    # identical bytes must not invalidate that evidence; the hash and live
    # verification below still reject changed or failing repair inputs.
    expected = {
        "schema_version": SCHEMA_VERSION,
        "checkpoint": checkpoint.strip(),
        "failure_signature": checkpoint_failure_signature(
            route=route, evidence_path=evidence_path, checkpoint=checkpoint.strip()
        ),
        "preflight_evidence_sha256": preflight_evidence_sha256(evidence_path),
        "route_fingerprint": route_fingerprint(route),
        "target_scope": target_scope,
        "target_relative": target_relative,
        "target_sha256": sha256_file(target_path),
        "returncode": 0,
        "status": "SUCCESS",
    }
    for field, value in expected.items():
        if payload.get(field) != value:
            failures.append(f"repair receipt field {field!r} does not match current repair state")
    verification_kind = str(payload.get("verification_kind") or "")
    test_selector = str(payload.get("test_selector") or "")
    if verification_kind not in VERIFICATION_KINDS:
        failures.append("repair receipt verification_kind is not allowlisted")
    if verification_kind == "py_compile" and target_path.suffix != ".py":
        failures.append("py_compile repair receipt requires a Python repair target")
    if verification_kind == "unittest" and not UNITTEST_SELECTOR_RE.fullmatch(test_selector):
        failures.append("unittest repair receipt has an invalid selector")
    if verification_kind != "unittest" and test_selector:
        failures.append("repair receipt test_selector is only allowed for unittest")
    if not _receipt_identity_is_valid(payload):
        failures.append("repair receipt identity is invalid or has been modified")
    if failures:
        return failures
    return _execute_receipt_verification(
        project=project,
        rules=rules,
        target_path=target_path,
        target_root=target_root,
        verification_kind=verification_kind,
        test_selector=test_selector,
    )


def _native_validate_repair_receipt(
    *,
    project: Path,
    evidence_path: Path,
    route: dict[str, Any],
    checkpoint: str,
    receipt_path: Path,
    resolved_target: tuple[Path, str, str, Path] | None,
) -> tuple[bool, list[str], str, str] | None:
    if not NativeProbe.available():
        return None
    checkpoint_text = checkpoint.strip()
    payload: dict[str, Any] = {
        "state_dir": str(project_state_dir_target(project)),
        "receipt_path": str(receipt_path),
        "checkpoint": checkpoint_text,
        "failure_signature": checkpoint_failure_signature(
            route=route, evidence_path=evidence_path, checkpoint=checkpoint_text
        ),
        "preflight_evidence_sha256": preflight_evidence_sha256(evidence_path),
        "route_fingerprint": route_fingerprint(route),
    }
    if resolved_target is not None and resolved_target[0].is_file():
        target_path, target_scope, target_relative, _ = resolved_target
        payload["target_path"] = str(target_path)
        payload["target_scope"] = target_scope
        payload["target_relative"] = target_relative
    reply = NativeProbe.request("--completion-probe", "repair-receipt-validate", payload)
    if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
        return None
    if reply["ok"] is False:
        failures = reply.get("failures")
        if (
            isinstance(failures, list)
            and failures
            and all(isinstance(item, str) for item in failures)
        ):
            return False, list(failures), "", ""
        return None
    verification_kind = reply.get("verification_kind")
    test_selector = reply.get("test_selector")
    if (
        isinstance(verification_kind, str)
        and verification_kind in VERIFICATION_KINDS
        and isinstance(test_selector, str)
    ):
        return True, [], verification_kind, test_selector
    return None


def _execute_receipt_verification(
    *,
    project: Path,
    rules: Path,
    target_path: Path,
    target_root: Path,
    verification_kind: str,
    test_selector: str,
) -> list[str]:
    command = verification_command(
        project=project,
        rules=rules,
        target=target_path,
        verification_kind=verification_kind,
        test_selector=test_selector,
    )
    if not command:
        return ["repair receipt cannot reconstruct its allowlisted verification command"]
    result = run_verification_command(
        command,
        verification_workdir(
            verification_kind=verification_kind,
            target_root=target_root,
            rules=rules,
        ),
    )
    return [] if result.get("returncode") == 0 else [
        "repair receipt verification no longer succeeds when re-executed"
    ]


def _receipt_identity_is_valid(payload: dict[str, Any]) -> bool:
    fields = (
        "schema_version", "checkpoint", "failure_signature",
        "preflight_evidence_sha256", "route_fingerprint", "target_scope",
        "target_relative", "target_sha256", "verification_kind",
        "test_selector", "returncode", "status",
    )
    core = {field: payload.get(field) for field in fields}
    expected = hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    receipt_id = str(payload.get("receipt_id") or "")
    return bool(RECEIPT_ID_RE.fullmatch(receipt_id)) and receipt_id == expected
