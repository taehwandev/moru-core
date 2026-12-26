"""Best-effort adapters for successful-task skill learning."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from agent_global_lessons import state_home
from agent_gate_evidence import latest_successful_gate_fields, record_gate_evidence
from agent_skill_catalog import (
    canonical_skill_ids,
    normalize_feedback_signal,
    normalize_skill_id,
    parse_skill_ids,
)
from agent_skill_draft import normalize_proposal, record_draft
from agent_skill_learning import (
    curate_observations,
    record_observation,
    review_candidate,
)
from agent_skill_maintenance import complete_verified_skill_maintenance
from agent_skill_retention import prune_skill_learning_state
from agent_skill_state import CURRENT_TASK_REVIEW_THRESHOLD, DEFAULT_REVIEW_THRESHOLD
from support.native_probe_transport import NativeProbe


def _native_skill_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if type(reply) is dict else None


def _validate_feedback_input(
    *, outcome: str, normalized_skill: str, skill_is_canonical: bool,
    normalized_signal: str, retrospective: dict[str, str], gap_type: str, proposal: str,
) -> tuple[dict[str, Any] | None, list[str], str, str]:
    checked_list = parse_skill_ids(retrospective.get("skills_checked", ""))
    norm_outcome = outcome.strip().lower()
    err_res: dict[str, Any] | None = None
    err_details: list[str] = []
    if norm_outcome == "no_change":
        err_res, err_details = {"created": False, "reason": "retrospective_gate_required"}, [
            "skill-feedback no_change does not satisfy the required retrospective check",
            "record the retrospective check gate with skills_checked, outcome, and "
            "observation before finish; no skill observation was created",
        ]
    elif norm_outcome != "observed":
        err_res, err_details = {"created": False, "reason": "invalid_observation_outcome"}, [
            "skill observation skipped: invalid outcome; task completion is unchanged"
        ]
    elif not normalized_skill or not skill_is_canonical:
        err_res, err_details = {"created": False, "reason": "unknown_canonical_skill"}, [
            "skill observation skipped: unknown canonical skill; task completion is unchanged"
        ]
    elif not normalized_signal:
        err_res, err_details = {"created": False, "reason": "unknown_feedback_signal"}, [
            "skill observation skipped: signal is not schema-owned; task completion is unchanged"
        ]
    elif (
        retrospective.get("outcome", "").strip().lower() != "reusable_gap"
        or retrospective.get("observation", "").strip().lower() != "recorded"
        or normalized_skill not in set(checked_list)
    ):
        err_res, err_details = {"created": False, "reason": "skill_not_checked_in_retrospective"}, [
            "skill observation skipped: skill was not bound to the current retrospective; "
            "task completion is unchanged"
        ]
    norm_prop = "" if err_res is not None else normalize_proposal(proposal)
    eff_gap = ""
    if err_res is None:
        eff_gap = gap_type.strip() or (f"gap_{hashlib.sha256(norm_prop.encode('utf-8')).hexdigest()[:12]}" if norm_prop else "")
    reply = _native_skill_policy("hook-skill-feedback-policy", {
        "kind": "validate_feedback_input", "outcome": outcome,
        "normalized_skill": normalized_skill, "skill_is_canonical": skill_is_canonical,
        "normalized_signal": normalized_signal,
        "retrospective": {
            "outcome": str(retrospective.get("outcome", "")),
            "observation": str(retrospective.get("observation", "")),
            "checked_skills": checked_list,
        },
        "gap_type": gap_type, "proposal": proposal,
    })
    if reply is not None:
        if err_res is not None and reply == {"ok": False, "result": err_res, "details": err_details}:
            return reply["result"], reply["details"], "", ""
        if err_res is None and reply == {"ok": True, "normalized_proposal": norm_prop, "effective_gap": eff_gap}:
            return None, [], reply["normalized_proposal"], reply["effective_gap"]
    return err_res, err_details, norm_prop, eff_gap


def record_skill_feedback(
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
    outcome: str,
    skill_id: str,
    signal: str,
    gap_type: str = "",
    proposal: str = "",
    change_type: str = "",
    promotion_target: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """Record an observation and immediately prepare same-closeout maintenance.

    The hook still does not write prose or mutate canonical skill guidance. It
    queues the current occurrence immediately so the observing run can author,
    verify, and record the bounded maintenance before finish.
    """

    normalized_skill = normalize_skill_id(skill_id)
    skill_is_canonical = bool(normalized_skill) and normalized_skill in canonical_skill_ids(project, rules)
    normalized_signal = normalize_feedback_signal(signal)
    retrospective = _retrospective_fields(evidence_path)
    err_res, err_details, normalized_proposal, effective_gap = _validate_feedback_input(
        outcome=outcome, normalized_skill=normalized_skill, skill_is_canonical=skill_is_canonical,
        normalized_signal=normalized_signal, retrospective=retrospective, gap_type=gap_type, proposal=proposal,
    )
    if err_res is not None:
        return err_res, err_details
    result = record_observation(
        state_home(),
        occurrence_id=_occurrence_id(evidence_path),
        skill_id=normalized_skill,
        signal=normalized_signal,
        gap_type=effective_gap,
    )
    if result.get("idempotent"):
        details = [
            "successful-task skill observation replay was deduplicated",
            "task completion is unchanged",
        ]
    elif not result.get("created"):
        reason = str(result.get("reason") or "not_recorded")
        return result, [f"skill observation skipped: {reason}; task completion is unchanged"]
    else:
        details = [
            "successful-task skill observation recorded",
            f"observation status: {result.get('status', 'observed')}",
        ]

    candidate = str(result.get("candidate_id") or "")
    curation, curation_details = record_skill_curation(
        min_occurrences=CURRENT_TASK_REVIEW_THRESHOLD,
        focus_candidate_id=candidate,
    )
    result["curation"] = curation
    details.extend(curation_details)
    if normalized_proposal:
        _auto_stage_skill_feedback(
            project=project, rules=rules, evidence_path=evidence_path,
            skill_id=normalized_skill, signal=normalized_signal, candidate_id=candidate,
            gap_type=effective_gap, proposal=proposal, change_type=change_type,
            promotion_target=promotion_target, result=result, details=details,
        )
    elif candidate and candidate in set(curation.get("queued") or []):
        details.append(
            f"current skill candidate requires bounded review before finish: {candidate}"
        )
    return result, details


def _auto_stage_skill_feedback(
    *, project: Path, rules: Path, evidence_path: Path, skill_id: str, signal: str,
    candidate_id: str, gap_type: str, proposal: str, change_type: str,
    promotion_target: str, result: dict[str, Any], details: list[str],
) -> None:
    """Record draft and stage patch in one step when --draft-proposal is supplied."""
    draft, draft_details = record_skill_draft(
        project=project, rules=rules, evidence_path=evidence_path,
        skill_id=skill_id, signal=signal, proposal=proposal,
    )
    result["draft"] = draft
    details.extend(draft_details)
    if not (draft.get("created") or draft.get("idempotent")) or not candidate_id:
        return
    normalized_target = (
        normalize_skill_id(promotion_target) or promotion_target.strip()
        if promotion_target.strip()
        else skill_id
    )
    review, review_details = record_skill_review(
        project=project, rules=rules, candidate_id=candidate_id, decision="stage_patch",
        gap_type=gap_type, change_type=change_type.strip() or "clarify_rule",
        promotion_target=normalized_target,
    )
    result["review"] = review
    details.extend(review_details)


def record_skill_draft(
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
    skill_id: str,
    signal: str,
    proposal: str,
) -> tuple[dict[str, Any], list[str]]:
    """Store the observing run's patch proposal for a candidate.

    Kept separate from `record_skill_feedback` so the observation hook still
    only records facts. The draft is the run's reasoning, and it carries no
    authority to change canonical guidance.
    """

    try:
        result = record_draft(
            state_home(),
            project=project,
            rules=rules,
            skill_id=skill_id,
            signal=signal,
            proposal=proposal,
            occurrence_id=_occurrence_id(evidence_path),
        )
    except (OSError, ValueError) as error:
        result = {
            "created": False,
            "reason": "draft_failed",
            "error": error.__class__.__name__,
        }
    if result.get("idempotent"):
        return result, ["skill patch draft was unchanged; task completion is unchanged"]
    if not result.get("created"):
        reason = str(result.get("reason") or "not_recorded")
        return result, [f"skill patch draft skipped: {reason}; task completion is unchanged"]
    return result, [
        "skill patch draft recorded for same-closeout review"
        if not result.get("revised")
        else "skill patch draft revised for same-closeout review",
        "canonical skill guidance is edited only by the verified maintenance step",
    ]


def record_skill_curation(
    *, min_occurrences: int = DEFAULT_REVIEW_THRESHOLD,
    focus_candidate_id: str = "",
) -> tuple[dict[str, Any], list[str]]:
    try:
        result = curate_observations(
            state_home(), min_occurrences=min_occurrences
        )
        result["retention"] = prune_skill_learning_state(state_home())
    except (OSError, ValueError) as error:
        return {"updated": False, "reason": "curation_failed", "error": error.__class__.__name__}, [
            "skill curation skipped; completed tasks and runtime maintenance are unchanged"
        ]
    details = [
        f"skill observations scanned: {result['scanned']}",
        f"new review items queued: {result['ready_count']}",
        (
            "legacy observations mapped by exact compatibility table: "
            f"{result['legacy_mapped_count']}"
        ),
        (
            "unmapped legacy observations retained for diagnosis: "
            f"{result['legacy_unmapped_count']}"
        ),
    ]
    details.extend(_declined_curation_details(
        result.get("not_queued") or [], focus_candidate_id=focus_candidate_id
    ))
    return result, details


# Why a group was declined, and what the caller can do about it. Without these
# lines a declined group reads exactly like no observation at all.
DECLINED_CURATION_REMEDIES = {
    "closed_review_no_new_gap": (
        "a review already closed this skill and signal, and this recurrence "
        "named no new gap; pass --feedback-gap to reopen it"
    ),
    "already_awaiting_review": (
        "this skill and signal is already queued or staged; review that item "
        "instead of queueing a second one"
    ),
    "unreadable_completed_record": (
        "the completed record for this skill and signal cannot be read, so "
        "reopening it is unsafe; repair that record before observing again"
    ),
    "ambiguous_completed_aliases": (
        "more than one completed record maps to this skill and signal, so "
        "which to reopen is ambiguous"
    ),
}


def _declined_curation_details(
    not_queued: list[dict[str, Any]], *, focus_candidate_id: str = ""
) -> list[str]:
    if not not_queued:
        return []
    details = [f"observations not queued for review: {len(not_queued)}"]
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in not_queued:
        groups.setdefault(str(item.get("reason") or ""), []).append(item)
    for reason, items in groups.items():
        count = len(items)
        if reason in {"closed_review_no_new_gap", "already_awaiting_review"}:
            items = [next(
                (item for item in items if item.get("candidate_id") == focus_candidate_id),
                items[0],
            )]
        remedy = DECLINED_CURATION_REMEDIES.get(reason, "no remedy is recorded for this reason")
        for item in items:
            grouped = f" ({count} candidates total)" if count > 1 and len(items) == 1 else ""
            details.append(f"    {item.get('candidate_id')}: {reason} -- {remedy}{grouped}")
    reply = _native_skill_policy("hook-skill-feedback-policy", {
        "kind": "declined_curation_details", "not_queued": not_queued, "focus_candidate_id": focus_candidate_id,
    })
    if reply is not None and reply == {"details": details}:
        return reply["details"]
    return details



def _is_canonical_skill(project: Path, rules: Path, skill_id: str) -> bool:
    from agent_skill_catalog import canonical_skill_ids

    normalized = normalize_skill_id(skill_id)
    return bool(normalized) and normalized in canonical_skill_ids(project, rules)


def record_skill_review(
    *, project: Path, rules: Path, candidate_id: str, decision: str,
    gap_type: str, change_type: str, promotion_target: str,
) -> tuple[dict[str, Any], list[str]]:
    """Stage a reviewed patch only against a canonical skill id."""
    if decision == "stage_patch" and not _is_canonical_skill(
        project, rules, promotion_target
    ):
        return {"updated": False, "reason": "unknown_promotion_target"}, [
            "bounded skill review skipped: unknown_promotion_target; the promotion "
            "target must be a canonical skill id, and completed tasks are unchanged"
        ]
    try:
        result = review_candidate(
            state_home(), candidate_id=candidate_id, decision=decision,
            gap_type=gap_type, change_type=change_type, promotion_target=promotion_target,
            min_occurrences=CURRENT_TASK_REVIEW_THRESHOLD,
        )
    except (OSError, ValueError) as error:
        result = {"updated": False, "reason": "review_failed", "error": error.__class__.__name__}
    if not result.get("updated"):
        reason = str(result.get("reason") or "not_updated")
        return result, [f"bounded skill review skipped: {reason}; completed tasks are unchanged"]
    return result, [
        f"bounded skill review recorded: {result['status']}",
        "canonical skill guidance is edited only by the verified maintenance step",
    ]


def record_skill_maintenance(
    *, project: Path, rules: Path, candidate_id: str, outcome: str,
    verification_kind: str, target: str, test_selector: str,
    evidence_path: Path | None = None,
) -> tuple[dict[str, Any], list[str]]:
    try:
        result = complete_verified_skill_maintenance(
            state_home(),
            project=project,
            rules=rules,
            candidate_id=candidate_id,
            outcome=outcome,
            verification_kind=verification_kind,
            target=target,
            test_selector=test_selector,
            preflight=_preflight_payload(evidence_path),
        )
    except (OSError, ValueError) as error:
        result = {"updated": False, "reason": "maintenance_failed", "error": error.__class__.__name__}
    if not result.get("updated"):
        reason = str(result.get("reason") or "not_updated")
        return result, [f"skill maintenance status skipped: {reason}"]
    details = [f"skill maintenance completed: {result['status']}"]
    if result.get("status") == "applied" and evidence_path is not None:
        note = _reseal_review_after_skill_maintenance(
            project=project, rules=rules, evidence_path=Path(evidence_path),
            candidate_id=candidate_id,
            target_relative=str(result.get("target_relative") or target.strip()),
            target_scope=str(result.get("target_scope") or ""),
            target_root=Path(str(result.get("target_root") or project)),
        )
        if note:
            details.append(note)
    return result, details


def _no_unrelated_worktree_drift(
    project_resolved: Path, rules_resolved: Path, target_root: Path,
    target_relative: str, record: dict[str, Any],
) -> bool:
    from agent_execution_capsule_state import git_states_for_paths
    from agent_worktree_fingerprint import worktree_fingerprint_excluding_path

    cur_proj, cur_rules = git_states_for_paths(project_resolved, rules_resolved)
    rec_proj = record.get("project_git") if isinstance(record.get("project_git"), dict) else {}
    rec_rules = record.get("rules_git") if isinstance(record.get("rules_git"), dict) else {}
    if cur_proj.get("head") != rec_proj.get("head") or cur_rules.get("head") != rec_rules.get("head"):
        return False
    if target_root == project_resolved:
        proj_ok = worktree_fingerprint_excluding_path(project_resolved, target_relative) == rec_proj.get("worktree_fingerprint")
        return proj_ok and (project_resolved == rules_resolved or cur_rules == rec_rules)
    if target_root == rules_resolved:
        rules_ok = worktree_fingerprint_excluding_path(rules_resolved, target_relative) == rec_rules.get("worktree_fingerprint")
        return rules_ok and cur_proj == rec_proj
    return cur_proj == rec_proj and cur_rules == rec_rules


def _reseal_eligibility(
    record: dict[str, Any], target_scope: str, target_relative: str, no_unrelated_drift: bool
) -> tuple[bool, str]:
    status = str(record.get("status") or "")
    version = record.get("schema_version")
    scope = str(record.get("review_scope") or "")
    paths = [str(p) for p in (record.get("review_paths") or [])]
    if not record or status != "SUCCESS" or version not in {2, 3}:
        expected = (False, "")
    elif scope.startswith("pathspec:") and target_scope == "project" and target_relative not in paths:
        expected = (False, "review reseal skipped: target outside review_paths; rerun review hook")
    elif not no_unrelated_drift:
        expected = (False, "review reseal skipped: unrelated worktree changes detected since review; rerun review hook")
    else:
        expected = (True, "")
    if type(version) is int:
        reply = _native_skill_policy("hook-skill-maintenance-policy", {
            "kind": "reseal_eligibility", "record_status": status, "schema_version": version,
            "review_scope": scope, "review_paths": paths, "target_scope": target_scope,
            "target_relative": target_relative, "no_unrelated_drift": no_unrelated_drift,
        })
        if reply is not None and reply == {"eligible": expected[0], "note": expected[1]}:
            return reply["eligible"], reply["note"]
    return expected


def _reseal_review_after_skill_maintenance(
    *, project: Path, rules: Path, evidence_path: Path, candidate_id: str,
    target_relative: str, target_scope: str, target_root: Path,
) -> str:
    """Re-seal review attestation only when no other file drifted since review."""
    from agent_context_store import (
        context_snapshot_failures_are_required_doc_drift, context_snapshot_path,
        refresh_context_snapshot, validate_context_snapshot,
    )
    from agent_evidence_inputs import EvidenceInputs
    from agent_execution_capsule_state import atomic_write_json, git_states_for_paths, read_json_object
    from agent_finish_final_checks import review_validation_path
    from agent_review_attestation import ReviewAttestation, _attestation_id
    from agent_review_rules_inputs import review_rules_digests
    from agent_review_scope_inputs import scoped_review_digest
    from agent_route_state import required_docs_for_route
    from support.git_read_scope import invalidate_worktree_reads

    invalidate_worktree_reads()
    preflight = _preflight_payload(evidence_path)
    if not isinstance(preflight, dict):
        return ""
    route = preflight.get("route") if isinstance(preflight.get("route"), dict) else {}
    required_docs = set(required_docs_for_route(route))
    route_gates = {str(g) for g in (route.get("gates") or [])}
    try:
        if target_relative in required_docs and context_snapshot_path(project).is_file():
            snap_failures = validate_context_snapshot(project, rules, route, preflight.get("request_intake"))
            if context_snapshot_failures_are_required_doc_drift(snap_failures) and all(
                item.endswith(f": {target_relative}") for item in snap_failures
            ):
                refresh_context_snapshot(project, rules, route, preflight.get("request_intake"))
        if target_relative in required_docs and bool({"documentation", "source docs"} & route_gates):
            record_gate_evidence(
                evidence_path=evidence_path.resolve(), preflight=preflight, gate="documentation",
                evidence="required skill document updated by verified skill maintenance",
                fields={
                    "decision": "updated", "target": target_relative,
                    "reason": "verified skill maintenance", "maintenance_candidate_id": candidate_id,
                },
                status="SUCCESS", source="skill-maintenance",
            )
        attestation_path = ReviewAttestation.path(evidence_path.resolve())
        record = read_json_object(attestation_path) if attestation_path.is_file() else {}
        project_resolved, rules_resolved = project.resolve(), rules.resolve()
        no_drift = (
            bool(record) and record.get("status") == "SUCCESS" and record.get("schema_version") in {2, 3}
            and not (str(record.get("review_scope") or "").startswith("pathspec:") and target_scope == "project" and target_relative not in (record.get("review_paths") or []))
            and _no_unrelated_worktree_drift(project_resolved, rules_resolved, target_root.resolve(), target_relative, record)
        )
        eligible, skip_note = _reseal_eligibility(record, target_scope, target_relative, no_drift)
        if not eligible:
            return skip_note
        record["project_git"], record["rules_git"] = git_states_for_paths(project_resolved, rules_resolved)
        record.pop("review_checks", None)
        rules_inputs, protected = review_rules_digests(project_resolved, rules_resolved, required_docs)
        record.pop("protected_rules_inputs", None)
        if protected:
            record["protected_rules_inputs"] = protected
        if rules_inputs:
            record["rules_inputs"] = rules_inputs
        elif project_resolved == rules_resolved and "rules_inputs" in record:
            record["rules_inputs"] = EvidenceInputs.capture(rules_resolved, [])
        else:
            record.pop("rules_inputs", None)
        if "project_inputs" in record and record.get("review_paths"):
            record["project_inputs"] = scoped_review_digest(
                project_resolved, [str(p) for p in record["review_paths"]], include_index=True
            )
        record["attestation_id"] = _attestation_id(record)
        review_validation_path(project_resolved).unlink(missing_ok=True)
        checks = record.get("checks") if isinstance(record.get("checks"), dict) else {}
        record_gate_evidence(
            evidence_path=evidence_path.resolve(), preflight=preflight, gate="review hook",
            evidence="review hook attestation refreshed after verified skill maintenance",
            fields={
                **ReviewAttestation.ledger_fields(record),
                "workflow_validate": str(checks.get("workflow_validate", 0)),
                "vibeguard": str(checks.get("vibeguard") or ""),
            },
            status="SUCCESS", source="review",
        )
        atomic_write_json(attestation_path, record)
        return "review attestation refreshed for verified skill maintenance"
    except (OSError, RuntimeError, TypeError, ValueError):
        return "review reseal failed; rerun review hook if finish reports stale review"


def _preflight_payload(evidence_path: Path | None) -> dict[str, Any] | None:
    if evidence_path is None:
        return None
    try:
        payload = json.loads(Path(evidence_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _occurrence_id(evidence_path: Path) -> str:
    payload = _preflight_payload(evidence_path)
    return str(payload.get("agent_run_id") or "") if payload else ""


def _retrospective_fields(evidence_path: Path) -> dict[str, str]:
    payload = _preflight_payload(evidence_path)
    route = payload.get("route") if payload else None
    if not isinstance(route, dict):
        return {}
    return latest_successful_gate_fields(
        route=route, evidence_path=evidence_path, gate="retrospective check",
    )


def _changed_canonical_skill_targets(
    project: Path,
    rules: Path,
    checked: set[str],
    preflight: dict[str, Any] | None = None,
) -> list[tuple[str, str, str]]:
    from agent_skill_state import skill_name_segment
    from support.bounded_git import run_git

    project_resolved = project.resolve()
    rules_resolved = rules.resolve()
    roots = [project_resolved]
    if rules_resolved != project_resolved and not (project_resolved / ".git").is_file():
        roots.append(rules_resolved)

    matches: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for root in roots:
        try:
            top_res = run_git(
                ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                check=False,
            )
            res = run_git(
                ["git", "-C", str(root), "status", "--porcelain", "-z", "--untracked-files=all"],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            continue
        if top_res.returncode != 0 or res.returncode != 0:
            continue
        top = Path(top_res.stdout.strip()).resolve()
        tokens = res.stdout.split("\0")
        idx = 0
        while idx < len(tokens):
            entry = tokens[idx]
            idx += 1
            if len(entry) < 4:
                continue
            status_xy = entry[:2]
            rel = entry[3:]
            if status_xy[0] in {"R", "C"} and idx < len(tokens):
                idx += 1  # skip source path in -z porcelain format
            if not rel.endswith(".md"):
                continue
            full_path = (top / rel).resolve()
            skill = skill_name_segment(rel)
            if skill in checked and str(full_path) not in seen and full_path.is_file():
                seen.add(str(full_path))
                matches.append((skill, rel, str(full_path)))
        if matches:
            return matches

    for item in (preflight or {}).get("execution_snapshot", {}).get("required_docs") or ():
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path") or "").strip()
        base_sha = str(item.get("sha256") or "").strip()
        skill = skill_name_segment(rel)
        if not rel.endswith(".md") or not base_sha or skill not in checked:
            continue
        for root in roots:
            candidate = (root / rel).resolve()
            if not candidate.is_file() or str(candidate) in seen:
                continue
            cur_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
            if cur_sha != base_sha:
                seen.add(str(candidate))
                matches.append((skill, rel, str(candidate)))
    return matches


def auto_bridge_causal_reusable_gap(
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
) -> list[str]:
    """Bridge causal_v1 reusable_gap gate records into skill-learning state."""
    from agent_skill_followup import skill_followup_failures
    from agent_skill_state import observation_dir, opaque_key, read_json

    retrospective = _retrospective_fields(evidence_path)
    if (
        retrospective.get("outcome", "").strip().lower() != "reusable_gap"
        or retrospective.get("observation", "").strip().lower() != "recorded"
        or not retrospective.get("learning_decision", "").strip()
    ):
        return []
    preflight = _preflight_payload(evidence_path) or {}
    occurrence_key = opaque_key(_occurrence_id(evidence_path))
    if not occurrence_key:
        return []
    obs_root = state_home() / observation_dir()
    existing_obs = next(
        (
            read_json(path)
            for path in (obs_root.glob("*.json") if obs_root.is_dir() else ())
            if read_json(path).get("occurrence_key") == occurrence_key
        ),
        None,
    )
    if existing_obs is not None and not skill_followup_failures(
        state_root=state_home(),
        preflight=preflight,
        gate_evidence_ledger={"entry_fields": {"retrospective check": retrospective}},
    ):
        return []

    allowed = canonical_skill_ids(project, rules)
    checked = [
        normalize_skill_id(item)
        for item in parse_skill_ids(retrospective.get("skills_checked", ""))
        if normalize_skill_id(item) in allowed
    ]
    if not checked:
        return []

    existing_skill = str((existing_obs or {}).get("skill_id") or "")
    if existing_skill in checked:
        checked = [existing_skill]
    changed_targets = _changed_canonical_skill_targets(project, rules, set(checked), preflight)
    target_skill, _target_rel, target_abs = (
        changed_targets[0] if changed_targets else (checked[0], "", "")
    )
    proposal = "; ".join(
        part
        for part in (
            retrospective.get("causal_assessment", "").strip(),
            retrospective.get("learning_decision", "").strip(),
        )
        if part
    )
    fb_result, fb_details = record_skill_feedback(
        project=project,
        rules=rules,
        evidence_path=evidence_path,
        outcome="observed",
        skill_id=target_skill,
        signal="missing_rule",
        proposal=proposal,
        change_type="clarify_rule",
        promotion_target=target_skill,
    )
    candidate = str(fb_result.get("candidate_id") or "")
    if not candidate:
        return fb_details
    if target_abs:
        maint_result, maint_details = record_skill_maintenance(
            project=project,
            rules=rules,
            candidate_id=candidate,
            outcome="applied",
            verification_kind="workflow_validate",
            target=target_abs,
            test_selector="",
            evidence_path=evidence_path,
        )
        if maint_result.get("updated"):
            return [*fb_details, *maint_details]
    return [
        *fb_details,
        f"next skill step: edit canonical skill '{target_skill}' and run "
        f"skill-maintenance --candidate-id {candidate} --maintenance-outcome applied "
        "--verification-kind workflow_validate --maintenance-target <changed-skill-doc>",
    ]
