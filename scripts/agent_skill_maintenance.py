"""Objective verification boundary for staged canonical skill maintenance."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_execution_capsule_state import sha256_file
from agent_skill_draft import draft_binding
from agent_skill_delivery import delivery_binding
from agent_state_lock import state_lock
from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe
from agent_verification_command import (
    run_verification_command,
    resolve_verification_target,
    verification_command,
    verification_target_is_changed,
)
from agent_skill_state import (
    CANDIDATE_ID_RE,
    _native_validate_candidate_record,
    candidate_lock_path as _candidate_lock_path,
    completed_path as _completed_path,
    now as _now,
    read_json as _read_json,
    skill_name_segment as _skill_name_segment,
    staged_path as _staged_path,
    transition_record as _transition_record,
    valid_candidate_record as _valid_candidate_record,
    valid_maintenance_receipt as _valid_maintenance_receipt,
)


__all__ = ["complete_verified_skill_maintenance"]


def _native_maintenance_policy(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "hook-skill-maintenance-policy", payload)
    return reply if type(reply) is dict else None


def _validate_maintenance_input(candidate_id: str, outcome: str) -> str:
    expected = (
        "invalid_candidate_id" if not CANDIDATE_ID_RE.fullmatch(candidate_id)
        else "" if outcome in {"rejected", "applied"}
        else "invalid_maintenance_outcome"
    )
    reply = _native_maintenance_policy({"kind": "validate_maintenance_input", "candidate_id": candidate_id, "outcome": outcome})
    if reply is not None:
        if not expected and reply == {"ok": True, "mode": outcome}:
            return ""
        if expected and reply == {"ok": False, "reason": expected}:
            return reply["reason"]
    return expected


def _classify_verification_result(verification_kind: str, result: dict[str, Any], sha_matches: bool) -> dict[str, Any] | None:
    returncode = int(result.get("returncode", 1))
    stdout, stderr = str(result.get("stdout") or ""), str(result.get("stderr") or "")
    expected: dict[str, Any] | None = (
        {
            "updated": False, "reason": "maintenance_verification_failed",
            "verification": {"kind": verification_kind, "returncode": returncode, "stdout": stdout[:2000], "stderr": stderr[:2000]},
        } if returncode != 0 else (
            {"updated": False, "reason": "maintenance_target_changed_during_verification"} if not sha_matches else None
        )
    )
    reply = _native_maintenance_policy({
        "kind": "verification_result", "verification_kind": verification_kind,
        "returncode": returncode, "stdout": stdout, "stderr": stderr, "target_sha_matches": sha_matches,
    })
    if reply is not None:
        if expected is None and reply == {"ok": True}:
            return None
        if expected is not None and reply == {"ok": False, "result": expected}:
            return reply["result"]
    return expected


def complete_verified_skill_maintenance(
    root: Path,
    *,
    project: Path,
    rules: Path,
    candidate_id: str,
    outcome: str,
    verification_kind: str = "",
    target: str = "",
    test_selector: str = "",
    preflight: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reject directly, or apply only after a changed target passes a fixed check."""

    input_error = _validate_maintenance_input(candidate_id, outcome)
    if input_error:
        return {"updated": False, "reason": input_error}
    if outcome == "rejected":
        return _reject_staged_maintenance(root, candidate_id)

    staged, staged_error = _load_staged_candidate(root, candidate_id)
    if staged_error:
        return {"updated": False, "reason": staged_error}
    promotion_target = str(staged.get("promotion_target") or "")
    resolved = resolve_verification_target(project, rules, target)
    if resolved is None:
        return {"updated": False, "reason": "maintenance_target_not_found"}
    target_path, target_scope, target_relative, target_root = resolved
    if not _target_scope_is_allowed(
        project=project,
        rules=rules,
        target_path=target_path,
        target_scope=target_scope,
        target_relative=target_relative,
        promotion_target=promotion_target,
    ):
        return {"updated": False, "reason": "maintenance_target_mismatch"}
    # A runtime tree is not always a git checkout. Without the preflight and the
    # relative path, the change check has no non-git fallback to reach and every
    # `applied` in such a tree fails as `maintenance_target_not_changed`, which
    # made the whole observe-to-applied loop unreachable there.
    if not verification_target_is_changed(
        target_root,
        target_path,
        preflight=preflight,
        target_relative=target_relative,
    ):
        return {"updated": False, "reason": "maintenance_target_not_changed"}
    command = verification_command(
        project=project,
        rules=rules,
        target=target_path,
        verification_kind=verification_kind,
        test_selector=test_selector,
    )
    if not command:
        return {"updated": False, "reason": "invalid_verification_contract"}
    target_sha256 = _target_sha256(target_path)
    if not target_sha256:
        return {"updated": False, "reason": "maintenance_target_not_found"}
    result = run_verification_command(
        command,
        target_root,
    )
    returncode = int(result.get("returncode", 1))
    ver_failure = _classify_verification_result(
        verification_kind, result, _target_sha256(target_path) == target_sha256,
    )
    if ver_failure is not None:
        return ver_failure
    receipt = {
        "candidate_id": candidate_id,
        "promotion_target": promotion_target,
        "target_scope": target_scope,
        "target_relative": target_relative,
        "target_sha256": target_sha256,
        "verification_kind": verification_kind,
        "returncode": returncode,
        "status": "SUCCESS",
    }
    if not _valid_maintenance_receipt(receipt, candidate_id, verification_kind):
        return {"updated": False, "reason": "internal_maintenance_receipt_invalid"}
    delivery = delivery_binding(target_root, target_relative, target_sha256)
    staged_path = root / _staged_path(candidate_id)
    with state_lock(root / _candidate_lock_path(candidate_id)):
        staged, staged_error = _load_staged_candidate(root, candidate_id)
        if staged_error:
            return {"updated": False, "reason": staged_error}
        if (
            staged.get("promotion_target") != promotion_target
            or not _target_matches_promotion(target_relative, promotion_target)
        ):
            return {"updated": False, "reason": "maintenance_target_mismatch"}
        if _target_sha256(target_path) != target_sha256:
            return {"updated": False, "reason": "maintenance_target_changed_after_verification"}
        payload = {
            **staged,
            "status": "applied",
            "maintenance_outcome": "applied",
            "delivery": delivery,
            "completed_at": _now(),
            "verification_kind": verification_kind,
            "next_action": "none",
        }
        try:
            _transition_record(staged_path, root / _completed_path(candidate_id), payload)
        except (OSError, ValueError) as error:
            return {"updated": False, "reason": "write_failed", "error": error.__class__.__name__}
    return {
        "updated": True,
        "candidate_id": candidate_id,
        "status": "applied",
        "verification_kind": verification_kind,
        "target_relative": target_relative,
        "target_scope": target_scope,
        "target_root": str(target_root),
    }


def _load_staged_candidate(root: Path, candidate_id: str) -> tuple[dict[str, Any], str]:
    staged_path = root / _staged_path(candidate_id)
    staged_exists = staged_path.exists()
    completed_exists = (root / _completed_path(candidate_id)).exists()
    staged = _read_json(staged_path) if staged_exists else {}
    valid_staged = staged_exists and _native_validate_candidate_record(staged, candidate_id, expected_status="staged_patch")
    current_binding = draft_binding(root, candidate_id) if valid_staged else {}
    reviewed_binding = (
        {"draft_id": str(staged.get("draft_id") or ""), "draft_sha256": str(staged.get("draft_sha256") or "")}
        if valid_staged else {}
    )
    expected_err = (
        ("staged_candidate_invalid" if not valid_staged else ("skill_draft_stale" if not current_binding or current_binding != reviewed_binding else ""))
        if staged_exists else ("candidate_not_staged" if completed_exists else "candidate_not_found")
    )
    reply = _native_maintenance_policy({
        "kind": "validate_staged_binding", "staged_exists": staged_exists,
        "completed_exists": completed_exists, "valid_staged": valid_staged,
        "current_binding": current_binding, "reviewed_binding": reviewed_binding,
    })
    if reply is not None:
        if not expected_err and reply == {"ok": True}:
            return staged, ""
        if expected_err and reply == {"ok": False, "reason": expected_err}:
            return {}, reply["reason"]
    return (staged, "") if not expected_err else ({}, expected_err)


def _reject_staged_maintenance(root: Path, candidate_id: str) -> dict[str, Any]:
    staged_path = root / _staged_path(candidate_id)
    with state_lock(root / _candidate_lock_path(candidate_id)):
        staged, staged_error = _load_staged_candidate(root, candidate_id)
        if staged_error:
            return {"updated": False, "reason": staged_error}
        payload = {
            **staged,
            "status": "rejected",
            "maintenance_outcome": "rejected",
            "completed_at": _now(),
            "verification_kind": "not_applicable",
            "next_action": "none",
        }
        try:
            _transition_record(staged_path, root / _completed_path(candidate_id), payload)
        except (OSError, ValueError) as error:
            return {"updated": False, "reason": "write_failed", "error": error.__class__.__name__}
    return {
        "updated": True,
        "candidate_id": candidate_id,
        "status": "rejected",
        "verification_kind": "not_applicable",
    }


def _target_matches_promotion(target_relative: str, promotion_target: str) -> bool:
    return bool(promotion_target) and _skill_name_segment(target_relative) == promotion_target


def _target_scope_is_allowed(
    *,
    project: Path,
    rules: Path,
    target_path: Path,
    target_scope: str,
    target_relative: str,
    promotion_target: str,
) -> bool:
    matches = _target_matches_promotion(target_relative, promotion_target)
    canonical_wt = matches and target_scope == "project" and _canonical_rules_worktree(project, rules, target_path, target_relative)
    reply = _native_maintenance_policy({
        "kind": "target_scope_rules", "target_scope": target_scope,
        "target_relative": target_relative, "promotion_target": promotion_target,
        "canonical_rules_worktree": canonical_wt,
    })
    if not matches:
        return False
    if target_scope == "rules" or canonical_wt:
        return True
    if target_scope != "project":
        return False
    parts = Path(target_relative).parts
    allowed_prefixes = ((".agents", "shared", "llm-skills"), (".agents", "local", "skills"))
    prefix = next((c for c in allowed_prefixes if parts[: len(c)] == c), None)
    expected_bundle = list(parts[: len(prefix) + 1]) if prefix is not None and len(parts) > len(prefix) else None
    if reply is not None and reply.get("matches_promotion") is True and reply.get("allowed") is False and reply.get("project_bundle_prefix") == expected_bundle:
        bundle_parts = reply["project_bundle_prefix"]
    else:
        bundle_parts = expected_bundle
    if not bundle_parts:
        return False
    bundle = project.resolve().joinpath(*bundle_parts)
    try:
        target_path.resolve().relative_to(bundle.resolve())
    except ValueError:
        return False
    return (bundle / "SKILL.md").is_file()


def _canonical_rules_worktree(
    project: Path, rules: Path, target: Path, relative: str,
) -> bool:
    """Trust only canonical bundles in a linked worktree of the rules repo."""
    parts = Path(relative).parts
    if len(parts) >= 3 and parts[0] in {"common", "workflows", "docs"} and parts[1] == "skills":
        bundle = Path(*parts[:3])
    elif len(parts) >= 4 and parts[0] == "platforms" and parts[2] == "skills":
        bundle = Path(*parts[:4])
    else:
        return False
    try:
        project, rules = project.resolve(), rules.resolve()
        if target.resolve().relative_to(project).as_posix() != relative:
            return False
        if not (project / ".git").is_file() or (project / ".git").is_symlink():
            return False
        for root in (project, rules):
            skill = (root / bundle / "SKILL.md").resolve()
            skill.relative_to(root)
            if not skill.is_file():
                return False
        identities = []
        for root in (project, rules):
            result = run_git(
                ["git", "-C", str(root), "rev-parse", "--show-toplevel", "--git-common-dir"],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                return False
            top, common = result.stdout.strip().splitlines()
            if Path(top).resolve() != root:
                return False
            identities.append((root / common).resolve())
        return identities[0] == identities[1]
    except (OSError, RuntimeError, ValueError):
        return False


def _target_sha256(target_path: Path) -> str:
    try:
        return sha256_file(target_path) if target_path.is_file() else ""
    except OSError:
        return ""
