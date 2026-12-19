"""Fail-closed validation for structural failure-repair receipts."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import re
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import sha256_file
from agent_repair_ledger import recorded_failure_snapshot
from agent_route_state import route_fingerprint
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
    try:
        resolved_receipt = receipt_path.resolve()
        resolved_receipt.relative_to(project_state_dir_target(project).resolve())
        if not resolved_receipt.is_file():
            raise ValueError("not a receipt file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(resolved_receipt, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("not a receipt file")
            raw = stream.read(1048577)
        if len(raw) > 1048576:
            raise ValueError("oversized receipt")
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RuntimeError):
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
    preflight_sha, signatures = recorded_failure_snapshot(route, evidence_path)
    expected = {
        "schema_version": SCHEMA_VERSION,
        "checkpoint": checkpoint.strip(),
        "failure_signature": signatures.get(checkpoint.strip(), ""),
        "preflight_evidence_sha256": preflight_sha,
        "route_fingerprint": route_fingerprint(route),
        "target_scope": target_scope,
        "target_relative": target_relative,
        "target_sha256": sha256_file(target_path),
        "returncode": 0,
        "status": "SUCCESS",
    }
    native = _native_validate_repair_receipt({
        **expected, "state_dir": str(project_state_dir_target(project)),
        "receipt_path": str(resolved_receipt), "target_path": str(target_path),
        "receipt_sha256": hashlib.sha256(raw).hexdigest(),
    })
    if native is not None and not native[0]:
        return native[1]
    if checkpoint.strip() not in signatures:
        failures.append("repair receipt checkpoint has no current recorded failure")
    for field, value in expected.items():
        if type(payload.get(field)) is not type(value) or payload.get(field) != value:
            failures.append(f"repair receipt field {field!r} does not match current repair state")
    verification_kind = str(payload.get("verification_kind") or "")
    test_selector = str(payload.get("test_selector") or "")
    if native is not None and native[2:] != (verification_kind, test_selector):
        failures.append("repair receipt command does not match the local receipt")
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
    replay = _execute_receipt_verification(
        project=project,
        rules=rules,
        target_path=target_path,
        target_root=target_root,
        verification_kind=verification_kind,
        test_selector=test_selector,
    )
    if replay:
        return replay
    try:
        after_sha, after_signatures = recorded_failure_snapshot(route, evidence_path)
        if (after_sha == preflight_sha and after_signatures.get(checkpoint.strip()) == expected["failure_signature"]
                and target_path.is_file() and target_path.resolve() == target_path
                and sha256_file(target_path) == expected["target_sha256"]):
            return []
    except (OSError, RuntimeError):
        pass
    return ["repair receipt inputs changed during re-execution"]


def _native_validate_repair_receipt(
    payload: dict[str, Any],
) -> tuple[bool, list[str], str, str] | None:
    if not NativeProbe.available():
        return None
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
