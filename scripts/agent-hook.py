#!/usr/bin/env python3
"""Run the essential Moru Core hooks.

Hooks intentionally expose only two outcomes: SUCCESS or FAIL. Details explain
why, but callers should treat any non-zero exit as blocking.
"""

from __future__ import annotations


import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from agent_gate_evidence import (
    FIELD_REQUIREMENTS,
    gate_evidence_path_for_preflight,
    gate_field_enums,
    resync_gate_evidence_ledger,
)
from agent_execution_capsule_state import git_states_for_paths
from agent_continuation_fields import MAX_TEXT
from support.runtime_bridge import CODEX_PERMISSION_EVIDENCE_BRIDGE_PHRASE
from agent_finish_gate_validators import gate_wording_hints
from agent_gate_record_template import gate_value_hints
from agent_finish_context import context_nudge
from agent_hook_continuation import (
    checkpoint_after_hook,
    unbindable_run_directory_error,
    gate_checkpoint_name,
    record_lifecycle_checkpoint,
    start_checkpoint,
    work_checkpoint_advice,
)
from agent_hook_checkpoint import add_checkpoint_arguments, checkpoint_hook
from agent_hook_gate_records import (
    gate_batch_hook,
    gate_hook,
    gate_template_hook,
    preflight_evidence_path,
)
from agent_hook_resume import add_resume_arguments, resume_hook
from agent_hook_runtime import (
    REVIEW_CHANGED_PATH_LIMIT,
    directory_or_new_child,
    existing_directory,
    existing_path,
    finish_with_result,
    git_status,
    non_negative_int,
    parse_overall,
    print_status,
    repair_cycle,
    repair_context_failures,
    run_command,
    vibeguard_command,
    write_json,
)
from agent_inprocess import run_script_main
from agent_global_lessons import promote_lessons_for_repair
from agent_work_cards import settle_from_evidence as settle_work_card
from agent_work_cards import start_lines as work_card_start_lines
from agent_review_hook import required_review_evidence_flags, review_hook
from agent_review_reuse import ReviewReuse
from agent_required_doc_reuse import project_route_doc_reuse, required_doc_reuse
from agent_repair_ledger import (
    CONFLICT as REPAIR_REBIND_CONFLICT,
    REBOUND as REPAIR_REBOUND,
    capture_failure_checkpoint_binding,
    checkpoint_failure_signature,
    repair_checkpoint_path_for_preflight,
    rebind_failure_checkpoints_after_required_doc_refresh,
    release_repair_attempt,
)
from agent_skill_catalog import FEEDBACK_SIGNALS
from agent_task_affinity import task_affinity_denial
from agent_start_guidance import (
    REVIEW_RANGE_SCOPE,
    REVIEW_SCOPE_CHOICES,
    REVIEW_SCOPES_NEEDING_PATH,
    compact_action_brief,
    review_shape_line,
    start_brief,
)
from agent_review_structure import (
    REVIEW_ADDED_LINE_LIMIT,
    REVIEW_FUNCTION_LINE_LIMIT,
    REVIEW_SOURCE_FILE_LINE_LIMIT,
)
from agent_run_registry import (
    claim_run,
    registered_run,
    release_run_claim,
    register_run,
    resume_run_for_closeout,
    touch_run,
    transition_run,
)
from agent_route_state import request_fingerprint, request_intake_from_args
from agent_runtime_session import (
    cli_runtime_session_scope,
    is_run_local_continuation_evidence,
    rebind_recorded_runtime_session,
    recorded_session_id,
    runtime_session,
    same_checkout_failed_run_with_work,
    settle_superseded_session_runs,
)
from agent_transfer_cancel import (
    ABANDONED,
    abandon_run,
    cancel_no_change_run,
    cancel_transferred_run,
    cancellation_receipt_failure,
    cancellation_worktree_drift,
)
from workflow_decision_attribution import (
    add_decision_attribution_arguments,
    build_compact_envelope_and_approval,
    evaluate_decision_attribution,
    format_open_choice_grill_me_refusal,
)
from workflow_effect_policy import (
    APPROVAL_REQUIRED_FROM,
    canonical_route_command,
    route_minimum_effect,
)
from workflow_intent_envelope import (
    EFFECT_RANK,
    EFFECTS,
    MAX_TARGET_SUMMARY_CHARS,
    SAFE_SLUG_EXAMPLE,
    SAFE_SLUG_PATTERN,
    SCHEMA_VERSION as ENVELOPE_SCHEMA_VERSION,
    intent_slug_failure,
    normalize_intent_slug,
    read_approval_record,
    read_intent_envelope,
)
from agent_context_store import (
    context_snapshot_failures_are_required_doc_drift,
    context_snapshot_failures_are_replaceable,
    context_snapshot_path,
    refresh_and_validate_context_snapshot,
    validate_context_snapshot,
)
from support.global_state import ensure_local_only_state_dir, project_state_dir_target
from support.git_read_scope import git_read_scope
from support.native_probe_transport import NativeProbe
from support.stable_launcher import stable_launcher_path
from workflow_catalog import COMMANDS, CONCERNS, PLATFORM_CONCERNS
from support.stage_timing import append_recorded_stages, begin_hook, set_timing_sink, stage
ROOT = Path(__file__).resolve().parents[1]


def _preflight_arguments(args: argparse.Namespace) -> list[str]:
    # Keep values (especially request text and reservation tokens) local.
    values = {
        "--project": [str(args.project)],
        "--rules": [str(args.rules)],
        "--command": [args.command],
    }
    if args.request_classified:
        values["--request-classified"] = []
        values["--classification-evidence"] = [args.classification_evidence]
    if not args.request_classified or args.request:
        values["--request"] = [args.request]
    tail = {}
    for option, value in (
        ("--continuation-scope", getattr(args, "continuation_scope", "")),
        ("--intent-envelope", getattr(args, "intent_envelope", "")),
        ("--approval-record", getattr(args, "approval_record", "")),
        ("--runtime-session-id", getattr(args, "runtime_session_id", "")),
        ("--runtime", getattr(args, "runtime", "")),
        # Start validated this claim; preflight records it so a named discard can find it.
        ("--owner-message-evidence", getattr(args, "owner_message_evidence", "")),
    ):
        tail[option] = [value] if value else []
    tail["--platform"] = list(args.platform)
    tail["--concern"] = list(args.concern)
    tail["--surface-path"] = list(getattr(args, "surface_path", []))
    tail["--read-only"] = [True] if args.read_only else []
    tail["--evidence"] = [str(args.evidence)] if args.evidence else []
    token = args.worker_reservation_token
    tail["--worker-reservation-token"] = [token] if token else []

    counts = {name: len(items) for name, items in tail.items()}
    options = list(values) + [name for name, count in counts.items() for _ in range(count)]
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "hook-preflight-options", {
            "classified": bool(args.request_classified),
            "request_present": bool(args.request),
            "counts": counts,
        })
        if reply == {"options": options}:
            options = reply["options"]

    values.update(tail)
    streams = {name: iter(items) for name, items in values.items()}
    command = []
    for name in options:
        command.append(name)
        if name not in ("--request-classified", "--read-only"):
            command.append(next(streams[name]))
    return command


def start_hook(args: argparse.Namespace) -> int:
    from agent_work_continuity import WorkContinuity
    try:
        continuity = WorkContinuity(args)
    except (OSError, ValueError, KeyError, TypeError) as error:
        _learn_start_block("start_continuity_invalid")
        return finish_with_result("start", False, [str(error)], args.output, {},
                                  args.repair_cycle, invocation_error=True)
    request_intake = {
        "request": args.request,
        "continuation_scope": getattr(args, "continuation_scope", ""),
        "request_classified": bool(args.request_classified),
        "classification_evidence": args.classification_evidence,
    }
    if getattr(args, "owner_message_evidence", ""):
        try:
            from agent_checkout_owner_message import parse_owner_message

            request_intake["owner_message"] = parse_owner_message(args.owner_message_evidence)
        except ValueError as error:
            return finish_with_result("start", False, [str(error)], args.output, {},
                                      args.repair_cycle, invocation_error=True)
    if args.command == "commit" and not args.read_only:
        from agent_publication_admission import PublicationAdmission

        effect = str(getattr(args, "approved_effect", "") or "")
        if PublicationAdmission.already_finished_same_request(
            args.project, args.rules, request_intake, effect, runtime_session(),
        ):
            _learn_start_block("publication_already_finished")
            return finish_with_result(
                "start", False,
                ["This exact request already has a completed, unchanged publication receipt. "
                 "Do not start, review, or finish again. Continue the pending authorized "
                 "commit, push, or PR command from this worktree; check whether it already "
                 "succeeded before retrying an external write."],
                args.output, {}, args.repair_cycle, invocation_error=True,
            )
    writable_route = (
        not args.read_only
        and EFFECT_RANK[route_minimum_effect(args.command)] > EFFECT_RANK["read"]
    )
    affinity_denial = (
        task_affinity_denial(args.project, request_intake)
        if writable_route
        else None
    )
    if affinity_denial:
        _learn_start_block("task_affinity_conflict")
        return finish_with_result(
            "start",
            False,
            [affinity_denial],
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )
    if (
        writable_route
        and not str(getattr(args, "continue_from", "") or "").strip()
        and (not getattr(args, "evidence", None) or getattr(args, "generated_start_evidence", False))
    ):
        failed_id = same_checkout_failed_run_with_work(args.project)
        if failed_id:
            _learn_start_block("failed_run_supersede_refused")
            return finish_with_result(
                "start",
                False,
                [
                    f"failed run {failed_id} in this checkout still holds uncommitted work; "
                    "a fresh unlinked start cannot supersede a failed run carrying its diff",
                    "recover in the same run (fix the failing gate or checkpoint, rerun review "
                    "if stale, then rerun finish; post-start hooks resolve this failed run "
                    "automatically), or start an explicit continuation with "
                    f"--continue-from {failed_id} (preserving the failure record and "
                    "re-verifying affected gates)",
                    "clean, commit, or transfer the uncommitted diff before starting unrelated work here",
                ],
                args.output,
                {},
                args.repair_cycle,
                invocation_error=True,
            )
    return _start_admitted_action(args, continuity, request_intake)


def _start_admitted_action(args: argparse.Namespace, continuity: Any, request_intake: dict[str, Any]) -> int:
    # Establish the local-only state root before anything writes into it. The
    # continuation store proves local-only status by asking Git, so a checkout
    # that has never been ignored refuses every packet write -- and the Claude
    # pre-tool gate turned that refusal into a denial of every edit.
    ensure_local_only_state_dir(args.project)
    evidence_path = preflight_evidence_path(args)
    # A run that was interrupted stays `running` forever unless the separate
    # maintenance entrypoint is invoked, and nothing in the lifecycle invokes
    # it. Without the sweep inside this claim one abandoned run permanently
    # holds the shared evidence path: start refuses it and directs the agent to
    # an isolated --evidence path, while the Claude pre-tool gate only ever
    # reads the default one, so every edit is denied with no in-band way out.
    # Sweeping, deciding and registering happen in one registry transaction, so
    # two concurrent starts cannot both conclude the path is free.
    with stage("registry_claim"):
        claim = claim_run(args.project, evidence_path, {"command": args.command}, request_intake)
    if claim["conflict"]:
        _learn_start_block("run_claim_conflict")
        return finish_with_result(
            "start",
            False,
            [_claim_refusal_detail(claim)],
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )
    details: list[str] = list(getattr(args, "start_notes", []))
    if claim.get("recovered"):
        details.append(
            f"agent run registry: marked {len(claim['recovered'])} abandoned run(s) "
            "with dead owner process as failed"
        )
    success = False
    committed = False
    owns_directory = False
    refresh_snapshot: dict[Path, bytes | None] = {}
    try:
        if getattr(args, "generated_start_evidence", False) or (
            is_run_local_continuation_evidence(args.project, evidence_path) and not evidence_path.parent.exists()
        ):
            # Never remove a pre-existing directory. An explicit run path can
            # also name a fresh directory that only this transient claim owns.
            evidence_path.parent.mkdir(parents=True, exist_ok=False)
            owns_directory = True
        prior_repair_binding = {}
        if not owns_directory:
            prior_repair_binding = capture_failure_checkpoint_binding(evidence_path)
            refresh_snapshot = _capture_preflight_refresh_state(args, evidence_path, claim["run"])
        command = _preflight_arguments(args)
        with stage("preflight"):
            result = run_script_main(ROOT / "scripts" / "agent-preflight.py", command, args.project)
        success = result["returncode"] == 0
        details.append("preflight completed" if success else "preflight failed")
        if success and not args.read_only:
            details.append("Heavy builds/tests: python3 <MORU_ROOT>/scripts/agent_shell_run.py "
                           "run --heavy --name check -- COMMAND (shared build queue)")
        details.extend(_summary_lines(result))
        if success:
            try:
                retained = (json.loads(refresh_snapshot.get(evidence_path) or b"{}")
                            if claim["run"].get("refresh_previous_state") else {})
                details.extend(continuity.apply(evidence_path, retained_work=retained.get("work")))
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
                details.append(f"work continuation failed: {error}")
                success = False
        if success:
            details.extend(_hook_summary_from_preflight(preflight_evidence_path(args)))
            capsule_detail = _start_capsule_detail(args)
            if capsule_detail:
                details.append(capsule_detail)
            # Validate and refresh context before registering the run. If context
            # validation fails, start must not leave an orphaned running record.
            with stage("start_context"):
                success = _refresh_started_context(
                    args, details, prior_repair_binding=prior_repair_binding,
                ) and success
            if success:
                success = _bind_read_only_execution_state(args, details)
            if success:
                with stage("register"):
                    success = _register_started_run(args, details, claim["run"])
                committed = success
            if success:
                # The route and objective are known and nothing has been mutated
                # yet, which is the only moment an initial packet can describe.
                with stage("checkpoint"):
                    kind, work = start_checkpoint(args)
                    details.append(record_lifecycle_checkpoint(args, kind, work=work))
                reused_session = any(line.startswith("Guidance reuse:") for line in details)
                details.extend(work_checkpoint_advice(args, reused=reused_session))
                verbose = getattr(args, "verbose", False)
                # Opening the card is part of start even when references are hidden.
                cards = _start_reference_lines(args) if not reused_session or verbose else []
                if verbose:
                    details.extend(cards)
                    details.extend(_verbose_memory_lines(args.project))
                else:
                    details = start_brief(details, repeated=bool(claim["run"].get("refresh_previous_state")))
    finally:
        if not committed:
            details.extend(_rollback_start(args, claim["run"], refresh_snapshot, owns_directory))
    if not success:
        _learn_start_block("start_preflight_failed")
    return finish_with_result(
        "start",
        success,
        details,
        args.output,
        {"preflight": result},
        args.repair_cycle,
        invocation_error=_is_invocation_error(result) or (
            not success and result.get("returncode") == 0
        ),
    )


def _rollback_start(
    args: argparse.Namespace, run: dict[str, Any] | None,
    snapshot: dict[Path, bytes | None], owns_directory: bool,
) -> list[str]:
    errors = _restore_preflight_refresh_state(snapshot)
    if owns_directory:
        evidence = preflight_evidence_path(args)
        try:
            evidence.unlink(missing_ok=True)
            for ledger in (gate_evidence_path_for_preflight(evidence), repair_checkpoint_path_for_preflight(evidence)):
                ledger.unlink(missing_ok=True)
                ledger.with_name(f".{ledger.name}.lock").unlink(missing_ok=True)
            # Preserve any files another caller added while preflight ran.
            evidence.parent.rmdir()
        except OSError as error:
            errors.append(f"failed start directory cleanup: {error}")
    release_error = _release_claimed_run(args, run, restore_refresh=not errors)
    if release_error:
        errors.append(release_error)
    return errors


def _learn_start_block(reason_code: str) -> None:
    """Count a start refusal as a content-free lesson; never affects start."""
    try:
        from agent_block_lessons import record_block
        record_block("agent_hook_start", reason_code,
                     session_id=str(runtime_session().get("session_id") or ""))
    except Exception:  # noqa: BLE001 - learning is best-effort
        pass


def _verbose_memory_lines(project: Path) -> list[str]:
    try:
        from agent_shared_memory_bridge import recall_compact_memory
        lines = recall_compact_memory(project, limit=3)
    except (OSError, ValueError, RuntimeError):
        return []
    return ["Shared memory (reference only; no authority):", *(f"  {line}" for line in lines)] if lines else []


def _start_reference_lines(args: argparse.Namespace) -> list[str]:
    """Continue work without scanning or injecting the project-memory store."""
    return work_card_start_lines(
        args.project, preflight_evidence_path(args),
        summary=str(getattr(args, "target_summary", "") or ""), command=args.command,
    )


def _is_invocation_error(result: dict[str, Any]) -> bool:
    """True when preflight rejected the call itself rather than failing a gate.

    argparse exits 2 on a usage error, which happens before any gate runs, so
    nothing is written to the ledger. Treating that as a gate failure sends the
    caller into a repair cycle that can never complete, because repair-verify
    builds its receipt from a recorded failed checkpoint and there is none.
    """
    output = f"{result.get('stderr', '')}{result.get('stdout', '')}"
    if result.get("returncode") == 2:
        return "error: argument" in output or "invalid choice" in output
    if result.get("returncode") != 1 or "workflow route failed:" not in output:
        return False
    # Every workflow-route refusal happens before a route manifest or gate
    # ledger exists. That is an invocation to correct (or a router defect to
    # repair directly), not a failed checkpoint that repair-verify could bind
    # to. Trying to classify individual messages here leaves each new refusal
    # spelling able to create an impossible receipt deadlock.
    return True


def _isolated_run_preflight(path: Path, payload: dict[str, Any]) -> bool:
    try:
        project = Path(payload["project"]).resolve()
        resolved = path.resolve()
        run_id = resolved.parent.name
        return (
            resolved.name == "preflight.json"
            and resolved.parent.parent == project_state_dir_target(project) / "runs"
            and len(run_id) == 32
            and all(character in "0123456789abcdef" for character in run_id)
        )
    except (OSError, TypeError, KeyError):
        return False


def _release_reuse_lines(command: str) -> list[str]:
    if command not in {"release", "ship"}:
        return []
    lines: list[str] = []
    lines.append(
        "Release authority: continue explicitly approved same-target/version repairs and retries. "
        "A new SHA requires affected verification, not automatically another user confirmation. "
        "Stop for changed scope/risk, revoked or limited authority, or unapproved tag overwrite."
    )
    lines.append(
        "Release reuse: a follow-up request is not verification invalidation. "
        "Reuse observed passing tests, reviews and retained artifacts for matching "
        "covered inputs; compare source, build flags, version, toolchain and relevant "
        "environment, including embedded revision/signing/provenance metadata. "
        "Rebuild only for changed or unverified inputs, missing/changed artifacts, "
        "or an explicit rebuild request. Refresh mutable remote/target facts and "
        "applicable approval; verify this deployment's result and required live smoke. "
        "Prior local success cannot prove current CI signing, notarization or publication."
    )
    lines.append(
        "Deployment monitoring: once the exact deployment is identified, use one "
        "authoritative status source at bounded intervals. Pending is not failure. "
        "Read bounded relevant logs on failure, stalled progress or explicit request; "
        "do not dump complete build logs or re-review unchanged source while waiting."
    )
    return lines


def _publication_continuity_guidance() -> str:
    return (
        "Publication continuity: declare authority for the full authorized outcome at entry. "
        "After finish, continue its authorized commit/push/PR steps without another start, "
        "review or finish while scope and evidence stay valid (a program change is not a "
        "scope change); report completion once external results are confirmed. Request "
        "keywords and finish itself grant no authority."
    )


def _takeaway_lines(takeaways: list[str], shown: list[str]) -> list[str]:
    fresh = [text for text in takeaways if text not in shown]
    shown.extend(fresh)
    if not fresh:
        return []
    return [
        "Recorded takeaways from those readings (after a context compaction, continue "
        "from these instead of rereading; open a doc only for a question they leave "
        "unresolved):",
        *(f"  {text}" for text in fresh),
    ]


def _doc_takeaway_prompt_lines(route: dict) -> list[str]:
    gates = route.get("gates") or []
    if "review hook" not in gates or "source docs" in gates:
        return []
    return ["Doc takeaway: add review --doc-takeaway \"<rules you applied from this route's "
            "docs>\" so a later start that reuses them can replay it after compaction."]


def _project_route_doc_lines(path: Path, payload: dict, shown: list[str]) -> list[str]:
    # Documents outside the rules root: the project's own, then a bound
    # organization guide's, which ranks below the project.
    org_payload = (payload.get("route") or {}).get("organization")
    if org_payload:
        from org_layer import summary_lines as organization_summary_lines

        organization = organization_summary_lines(org_payload)
    else:
        organization = []
    if not payload.get("project_route_docs"):
        return organization
    reuse = {"reused": [], "unread": [str(item.get("path")) for item in payload["project_route_docs"]]}
    if _isolated_run_preflight(path, payload):
        reuse = project_route_doc_reuse(path)
    lines: list[str] = []
    if reuse["reused"]:
        lines.append(f"Project route docs ({len(reuse['reused'])} unchanged since a completed "
                     "same-session run; reuse retained readings):")
        lines.extend(f"  {doc}" for doc in reuse["reused"])
        lines.extend(_takeaway_lines(reuse.get("takeaways") or [], shown))
    if reuse["unread"]:
        lines.append(f"Project route docs ({len(reuse['unread'])} declared by the project for "
                     "this route; read these instead of following project pointer chains):")
        lines.extend(f"  {doc}" for doc in reuse["unread"])
    return [*lines, *organization]


def _publication_review_invocation_hint() -> str:
    return (
        "Review reuse does not waive invocation evidence. Preserve applicable "
        "--structure-review-evidence fields: owner: ...; allowed imports: ...; "
        "forbidden imports: ...; callers/tests: ...; verification: ... . "
        "Await the review command's exit status 0 before dependent gates or finish. "
        "Do not invoke finish after a rejected, failed or pending review."
    )


def _required_hooks_lines(required: object) -> list[str]:
    """The required hooks and the reason they are required, so skipping them is a decision and not an accident."""

    if not required:
        return []
    return [
        f"Required hooks: {required}",
        "Why these hooks: start binds scope, review checks final diff, finish validates current "
        "evidence; skipped checks leave work unverified.",
    ]


def _common_guidance_is_reused(reuse: dict) -> bool:
    """Separate proven common readings from still-unread task-specific cards."""
    common = {
        'common/skills/agent-operating-skill/SKILL.md',
        'workflows/skills/review-and-commit/SKILL.md',
    }
    return bool(reuse['reused']) and (
        not reuse['unread'] or common.issubset(reuse['reused'])
    )


def _hook_summary_from_preflight(path: Path) -> list[str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    route = payload.get("route") or {}
    hooks = route.get("hooks") or []
    required = [hook.get("hook") for hook in hooks if hook.get("required")]
    conditional = [hook.get("hook") for hook in hooks if not hook.get("required")]
    lines: list[str] = []
    reading_scope = route.get("reading_scope") or {}
    if reading_scope.get("mode") == "lookup" and reading_scope.get("guidance"):
        lines.append(str(reading_scope["guidance"]))
    if (payload.get("runtime_session") or {}).get("runtime") == "codex":
        lines.append(CODEX_PERMISSION_EVIDENCE_BRIDGE_PHRASE)
    scope_change_policy = route.get("scope_change_policy") or {}
    if scope_change_policy.get("mode") == "on_material_change":
        lines.append(
            "Scope-change lifecycle: No intermediate gate or checkpoint while start scope A "
            "is unchanged; if A expands to A+B, record one semantic checkpoint. Start a new "
            "route only for a changed project, authority, effect ceiling or external target."
        )
    docs = route.get("required_docs") or []
    shown_takeaways: list[str] = []
    guidance_reused = False
    if docs:
        reuse = {"reused": [], "unread": list(docs)}
        if _isolated_run_preflight(path, payload):
            candidate = required_doc_reuse(path)
            if candidate["reused"] or candidate["unread"]:
                reuse = candidate
        if reuse["reused"]:
            guidance_reused = _common_guidance_is_reused(reuse)
            lines.append(
                "Matching completed same-session evidence "
                f"({len(reuse['reused'])} unchanged required docs; reuse retained readings):"
            )
            lines.extend(f"  {doc}" for doc in reuse["reused"])
            lines.extend(_takeaway_lines(reuse.get("takeaways") or [], shown_takeaways))
        if reuse["unread"]:
            lines.append(f"Required knowledge ({len(reuse['unread'])} required docs; "
                         "no matching history proof, not proof of unread context):")
            lines.extend(f"  {doc}" for doc in reuse["unread"])
        lines.extend(_reading_boundary_lines(bool(reuse["unread"]), guidance_reused))
    lines.extend(_project_route_doc_lines(path, payload, shown_takeaways))
    lines.extend(_doc_takeaway_prompt_lines(route))
    if route.get("command") == "analysis":
        lines.append(
            "Analysis transition: finish this read-only run before starting a writing route "
            "when the task expands; a later finish does not close it. A failed gate still "
            "needs the bound failure-repair lifecycle, not a silent cancel."
        )
    if route.get("command") in {"commit", "git_commit"}:
        candidate = (
            ReviewReuse.publication_candidate(path)
            if _isolated_run_preflight(path, payload)
            else None
        )
        if candidate:
            lines.append(
                "Publication review reuse: exact prior attestation covers "
                f"{len(candidate['changed_paths'])} unchanged paths:"
            )
            lines.extend(f"  {changed}" for changed in candidate["changed_paths"])
            lines.append(
                "Do not search, reopen, or manually review these files again. "
                "Stage exactly these paths, then call review once; it will validate "
                "current staged scope and drift. Any mismatch falls back to full review."
            )
            lines.append(_publication_review_invocation_hint())
        else:
            lines.append(
                "Publication review reuse: unavailable for this current scope; "
                "do not search old attestations to manufacture coverage. Stage the intended "
                "unit and review it once in this run; retain separately valid test evidence."
            )
        lines.append(
            "Commit reuse: reuse unchanged rules and verification for the exact covered diff, "
            "with no separate inventory call; freshly check staged scope, review binding, "
            "branch/remote and PR state. Changed bytes or missing context need their read/check; "
            "prior approval does not authorize new external writes."
        )
        lines.extend(_publication_scope_lines(route))
        lines.append(
            "Push audit reuse: inspect the enabled pre-push hook once. If it runs the required "
            "strict audit and propagates failure before remote updates, rely on its actual push "
            "verdict instead of also running a standalone identical audit. Otherwise audit "
            "the exact publication inputs with --strict before push; never disable the hook."
        )
    lines.extend(_common_guidance_lines(route, path, payload, required, guidance_reused))
    if conditional and not guidance_reused:
        lines.append(f"Conditional hooks: {conditional}")
    gates = [gate for gate in (route.get("gates") or []) if isinstance(gate, str)]
    if "review" in required or "review hook" in gates:
        flags = required_review_evidence_flags(gates)
        lines.extend(_review_prerequisite_lines(gates))
        if guidance_reused:
            lines.append("Review: --review-outcome pass|findings " + " ".join(flags))
        else:
            lines.append(review_shape_line(flags))
        lines.extend(_closeout_reuse_lines(guidance_reused))
    elif "review" in conditional and not guidance_reused:
        lines.append(
            "Conditional review: review only if a diff is created or a commit is requested "
            "(fields: review --help); none for no-diff cleanup."
        )
    lines.extend(_closeout_gate_lines(gates, reused=guidance_reused))
    lines.extend(_gate_batch_guidance_lines(gates, guidance_reused))
    lines.extend(_structured_gate_field_lines(gates, route, reused=guidance_reused))
    if "review hook" in gates:
        raw_project = str(payload.get("project") or "").strip()
        if raw_project:
            from agent_review_structure_preview import structure_review_preview
            lines.extend(structure_review_preview(Path(raw_project)))
    if "retrospective check" in gates:
        from agent_block_lessons import retrospective_guidance_line
        lines.extend(filter(None, [retrospective_guidance_line(payload.get("global_lessons") or {})]))
    return lines


def _reading_boundary_lines(has_unread: bool, guidance_reused: bool) -> list[str]:
    """Emit static reading/checkpoint guidance only when not already reused in this session."""
    result: list[str] = []
    if has_unread or not guidance_reused:
        result.append(
            "Reading boundary: reuse full reads while unchanged and available; missing history proof does not require another read. "
            "References: unresolved in-scope question only, not a recursive reading queue. "
            "Bound output; recover truncation; rg --files for paths."
        )
    if not guidance_reused:
        result.append(
            f"Checkpoint input: objective max {MAX_TEXT} Unicode characters; "
            "checkpoint --work-template prints minimal JSON."
        )
    return result


def _common_guidance_lines(route, path, payload, required, reused):
    """Suppress already-read common prose, retaining current authority and gate data."""
    lines = _same_run_commit_lines(route, path, payload)
    continuation = _continuation_summary_lines(route.get('command', ''))
    lines.extend(line for line in continuation if not reused or not line.startswith('Work continuity:'))
    hooks = _required_hooks_lines(required)
    lines.extend(hooks[:1] if reused else hooks)
    if reused:
        lines.append('Guidance reuse: matching required-doc proof covers common guidance; current gates and authority still apply.')
    return lines


def _publication_scope_lines(route: dict[str, Any]) -> list[str]:
    """Commit-route publication guidance, naming the run's own publication ceiling.

    A git_write finish records a receipt that admits commit but never push or
    pull-request creation, and discovering that after finish costs a second
    full lifecycle for the same bytes. Saying so at start, only when it applies,
    is the cheapest point to correct the admitted effect.
    """

    lines = [
        "Publication scope: a failed check is not source-change authority; "
        "do not switch to implementation or waive a guard without matching scope. "
        "Continue an approved identical pending action without reconfirming "
        "unless scope, target, risk or required approval freshness changed. "
        "Do not retry an unchanged known failure."
    ]
    envelope = (route.get("request_classification") or {}).get("intent_envelope") or {}
    if envelope.get("effective_effect") == "git_write":
        lines.append(
            "Publication effect: this run admits git_write (commit, not push or PR creation). "
            "If the request authorizes those, rerun this start now with --approved-effect "
            "external_write; finish cannot add them later."
        )
    return lines


def _same_run_commit_lines(
    route: dict,
    path: Path | None = None,
    payload: dict[str, Any] | None = None,
) -> list[str]:
    loop_lines = _loop_efficiency_lines(path, payload)
    if route.get("command") in {"commit", "git_commit"} or "review hook" not in (route.get("gates") or []):
        return loop_lines
    envelope = (route.get("request_classification") or {}).get("intent_envelope") or {}
    if envelope.get("effective_effect") not in {"git_write", "external_write"}:
        return loop_lines
    return [
        "Same-run local commit: stage before final review with remote/visibility/safety readiness. "
        "Name files. Check staged diff. "
        "After finish verify same session, target, HEAD and staged bytes; then commit "
        "(no second commit start/review/finish). Changed scope/readiness needs commit route; "
        "push/PR need matching authority.",
        *loop_lines,
    ]


def _loop_efficiency_lines(
    path: Path | None,
    payload: dict[str, Any] | None,
) -> list[str]:
    if path is None or not isinstance(payload, dict) or not _isolated_run_preflight(path, payload):
        return []
    session_id = str((payload.get("runtime_session") or {}).get("session_id") or "").strip()
    if not session_id:
        return []
    runs_dir = path.parent.parent
    total_runs = 0
    commit_runs = 0
    try:
        candidates = sorted(
            (child / "preflight.json" for child in runs_dir.iterdir() if child.is_dir()),
            key=lambda item: item.stat().st_mtime if item.is_file() else 0.0,
            reverse=True,
        )[:60]
        for candidate in candidates:
            if not candidate.is_file():
                continue
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            if str((data.get("runtime_session") or {}).get("session_id") or "").strip() != session_id:
                continue
            total_runs += 1
            if str((data.get("route") or {}).get("command") or "") in {"commit", "git_commit"}:
                commit_runs += 1
    except (OSError, ValueError, TypeError, json.JSONDecodeError, AttributeError):
        return []
    if total_runs < 6 and commit_runs < 3:
        return []
    return [
        f"Loop efficiency notice: this session has opened {total_runs} Moru runs "
        f"({commit_runs} commit runs). In multi-slice or goal loops, when git_write is "
        "already authorized by the user, pass --approved-effect git_write on the writable "
        "implementation route and use Same-run local commit after finish instead of starting "
        "a separate commit route per slice; cap handoffs at <=4 per run (no persistent worker "
        "polling), and compact context or start a fresh session (--continue-from <run_id>) "
        "when context exceeds ~250K tokens."
    ]


def _continuation_summary_lines(command: str) -> list[str]:
    publication = [_publication_continuity_guidance()] if command in {"commit", "git_commit"} else []
    return compact_action_brief(command) + _release_reuse_lines(command) + publication + [
        "Work continuity: iteration is not a new intake; retain guidance, decisions and verification plan. "
        "Read only changed, newly applicable or lost context. Keep changed-unit tests and required "
        "pre-commit review/finish. A completed run is not writable: start --continue-from <previous run id>; "
        "--reuse-inputs needs matching scope/toolchain/artifacts/external inputs. Work identity does not "
        "grant authority or remote evidence; unrelated work omits continuation; paused goals require explicit resume."
    ]


def _review_prerequisite_lines(gates: list[str]) -> list[str]:
    if "review hook" not in gates:
        return []
    # Start records `request intake` itself. Naming it here sent agents to
    # record it again on every commit route, one redundant call each time.
    prerequisites = [
        gate for gate in gates[:gates.index("review hook")] if gate != "request intake"
    ]
    if not prerequisites:
        return []
    example = next((g for g in prerequisites if g != "commit readiness"), None)
    if any(FIELD_REQUIREMENTS.get(g) for g in prerequisites):
        example = None
    if len(gates) <= 4096 and all(type(g) is str for g in gates) and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "hook-review-prerequisites", {
            "gates": gates,
            "fielded": [bool(FIELD_REQUIREMENTS.get(g)) for g in gates],
        })
        if type(reply) is dict and reply == {"prerequisites": prerequisites, "example": example}:
            prerequisites, example = reply["prerequisites"], reply["example"]
    return [
        f"Before review, record successful evidence for: {prerequisites}. A passing "
        "command alone records nothing; review is not for discovering missing records.",
        *_plain_gate_record_lines(example),
    ]


def _closeout_reuse_lines(reused: bool = False) -> list[str]:
    """Keep final review monotonic instead of reopening implementation loops."""

    if reused:
        return []
    return [
        "Closeout reuse: unchanged HEAD, worktree bytes, target, and external freshness retain checks. "
        "Blocking fixes need reproducer, impact, current-diff causality, owner and falsifying check; "
        "else follow-up. Allow one repair; rerun only the affected check and incremental review. "
        "Use review's shape, its VibeGuard result and remaining gates; do not re-audit, use --help, "
        "dump the ledger or redesign. Status questions or complaints about repetition retain this "
        "action; continue only missing authorized work. No new audit/retrospective unless requested "
        "or required by a concrete failure."
    ]


# Gates that close a run out; on routes without a review hook these are the
# only ones the closeout reminder names.
_CLOSEOUT_GATES = ("retrospective check", "handoff", "cycle contract")
# Recorded by a hook or derived by finish, never by gate-batch.
_NON_RECORDED_CLOSEOUT_GATES = frozenset({"review hook", "commit readiness", "request intake"})


def _closeout_record_gates(gates: list[str]) -> list[str]:
    """Agent-recorded gates that the route lists after its review hook.

    `Before review` names only the gates ahead of the review hook, so a
    closeout gate such as `retrospective check` was otherwise visible only in
    the field listing and agents reached finish without it.
    """

    if "review hook" in gates:
        tail = gates[gates.index("review hook") + 1:]
    else:
        tail = [gate for gate in gates if gate in _CLOSEOUT_GATES]
    expected = [gate for gate in tail if gate not in _NON_RECORDED_CLOSEOUT_GATES]
    if gates and len(gates) <= 4096 and all(type(g) is str for g in gates) and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "hook-closeout-gates", {"gates": gates})
        if type(reply) is dict and reply == {"gates": expected}:
            return reply["gates"]
    return expected


def _closeout_gate_lines(gates: list[str], *, reused: bool = False) -> list[str]:
    """Advertise closeout gates that otherwise look like post-finish work."""

    lines = []
    if "commit readiness" in gates and "review hook" in gates:
        lines.append("Commit readiness: finish derives commit readiness from the current "
                     "review when reviewed bytes are unchanged; record no separate gate.")
    closeout = [gate for gate in _closeout_record_gates(gates) if gate != "retrospective check"]
    if "retrospective check" in gates:
        if reused:
            lines.append("Retrospective: record `retrospective check` via `finish --retrospective-record`.")
        else:
            lines.append("Retrospective: explicitly record `retrospective check` after review even on success (finish --retrospective-record). "
                         "Trace Q&A/requirements, plan, execution, checks and delivery. Explain first drift "
                         "and missed checks or why the chain held. Missing is not no gap.")
    if closeout:
        when = "after the review hook passes" if "review hook" in gates else "before finish"
        handoff = (
            " The user-facing handoff gate is separate: the worker handoff hook does not "
            "satisfy it." if "handoff" in closeout else ""
        )
        lines.append(
            f"Closeout gate reminder: {when}, record {closeout} with gate-batch, then "
            f"call finish once; finish is not for discovering them.{handoff}"
        )
    return lines


def _gate_batch_guidance_lines(gates: list[str], reused: bool = False) -> list[str]:
    """Keep strong checkpointing while avoiding one process per ready gate."""

    agent_owned = [
        gate for gate in gates
        if gate not in {"request intake", "review hook", "commit readiness"}
    ]
    if reused or len(agent_owned) < 2:
        return []
    return [
        "Performance: batch ready gates; the hook writes its checkpoint automatically, so do not add "
        "a manual checkpoint. The remaining-gates snapshot replaces a ledger query; separate phases "
        "and failed batches."
    ]


def _plain_gate_record_lines(example: str | None) -> list[str]:
    """Show the selected example only when no gate needs named fields."""
    if example is None:
        return []
    return [
        "gate-batch --gate-record shape: "
        f'[{{"gate":"{example}","status":"SUCCESS","fields":{{"evidence":"<observed evidence>"}}}}]; '
        "record the listed gates this way before review."
    ]


_TEST_EXAMPLE = (
    """Observed counts only (including skips), example: gate-batch --gate-record '{"gate":"tests","status":"SUCCESS","fields":"""
    """{"check":"swift test","executed":10,"passed":8,"failed":0,"skipped":2,"exit_code":0}}' (--gate-json FILE only)"""
)


def _reused_gate_field_lines(gates: list[str], required: list[tuple[str, tuple[str, ...]]], route: dict | None) -> list[str]:
    summary = "; ".join(f"{gate}: {', '.join(fields)}" for gate, fields in required)
    contract = "causal_v1"
    if "retrospective check" in gates:
        contract = (route or {}).get("retrospective_contract") or "causal_v1"
        summary += f"; {contract} requires learning_decision"
        if contract != "compact_v1":
            summary += ", alignment_evidence, causal_assessment, memory_decision, memory_reason"
    tests = "tests" in gates
    if len(required) <= 4096 and contract in ("compact_v1", "causal_v1") and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "hook-gate-field-summary", {
            "required": required, "contract": contract,
        })
        if (type(reply) is dict and reply.get("tests") is tests
                and reply == {"summary": summary, "tests": tests}):
            summary, tests = reply["summary"], reply["tests"]
    return [f"Gate fields (reused; gate-batch --template for full shape): {summary}"] + (
        [_TEST_EXAMPLE] if tests else [])


def _structured_gate_field_lines(
    gates: list[str], route: dict | None = None, *, reused: bool = False
) -> list[str]:
    """State which gates need named fields, and which fields.

    Recording a gate looked like writing a sentence, but several gates reject
    prose and demand an exact field set. That was only discoverable by failing
    finish, so `retrospective check` alone accounts for the largest recurring
    lesson class in the store. The route already knows the answer, so `start`
    states it.
    """

    required = [
        (gate, FIELD_REQUIREMENTS[gate])
        for gate in gates
        if FIELD_REQUIREMENTS.get(gate)
    ]
    if not required:
        return []
    if reused:
        return _reused_gate_field_lines(gates, required, route)
    lines = [
        "Gates requiring named fields (--field name=value). "
        'gate-batch --gate-record shape: [{"gate":"<active gate>",'
        '"status":"<SUCCESS or FAIL>","fields":{"<listed field>":"<observed evidence>"}}]. '
        "Fill it from the fields and enums below with observed results; do not rerun checks "
        "to fill a record. After a context compaction, gate-batch --template reprints the "
        "remaining gates as fill-in records; do not read Moru source for them.",
    ]
    from agent_gate_reuse import GateEvidenceReuse
    if any(GateEvidenceReuse.supports(gate) for gate in gates):
        lines[0] += (" Local evidence: input_paths: [] (all project files) for revision-independent "
                     "checks or a complete dependency list; omit for revision-sensitive/uncertain inputs. "
                     "Never copy old records as fresh evidence.")
    for gate, fields in required:
        lines.append(f"  {gate}: {_rendered_fields(gate, fields)}")
        if gate == "tests":
            lines.append(_TEST_EXAMPLE)
            lines.append(
                "    structured counts (optional alternative to or alongside result): "
                "executed, passed, failed, skipped, exit_code (passed>0, failed=0, exit_code=0 "
                "passes with some skipped; all skipped, failed>0, or exit_code!=0 fails)."
            )
        if gate == "retrospective check":
            lines.extend(f"    {hint}" for hint in gate_value_hints(gate, ["outcome", "observation"]))
        if gate in {"documentation", "documentation impact"}:
            lines.append("    unchanged: use inspected=<exact source read> and coverage=<why it still applies>; retained valid readings need no reread.")
        # Several of these gates then decide by substring match, so a truthful
        # sentence the matcher does not recognise is refused after the work is
        # done -- the largest recurring failure class in the lesson store. The
        # phrases are the contract; stating them here costs one line each and
        # saves the refusal that teaches them.
        lines.extend(f"    wording -- {hint}" for hint in gate_wording_hints(gate))
        if gate == "work surface resolution":
            lines.append("    evidence chain: include the literal -> separator from anchor to verified owner.")
        if gate == "retrospective check":
            from agent_route_state import required_docs_for_route
            from agent_skill_catalog import skill_ids_from_doc_paths
            loaded_slugs = sorted(skill_ids_from_doc_paths(required_docs_for_route(route) or [])) if route else []
            loaded_note = (
                f"(loaded for this run: {', '.join(loaded_slugs)})"
                if loaded_slugs
                else "such as agent_operating_skill"
            )
            if (route or {}).get('retrospective_contract') == 'compact_v1':
                lines.append(
                    '    compact_v1: add learning_decision naming the observed check/owner and result; '
                    'no_reusable_gap needs no separate memory decision. reusable_gap retains full '
                    'causal_v1 and memory evidence; explicit memory claims are always verified.'
                )
                lines.append(
                    f"    skills_checked: use canonical skill slugs {loaded_note}, "
                    "not file paths; include a skill actually loaded by this run."
                )
                continue
            lines.append(
                "    causal_v1 requires alignment_evidence (baseline, revisions/interventions, ticket/result/check refs), "
                "causal_assessment (why aligned or first drift/missed detection; correction versus evolution), "
                "learning_decision (repair artifact/check result or grounded no-change). Runtime judges context, not keywords, "
                "turn counts or test totals; reuse existing records and note unavailable evidence."
            )
            lines.append(
                "    decision_v1 requires memory_decision=stored|not_needed and memory_reason on this same gate. "
                "For stored, capture or reuse a verified project-memory record before recording this gate, "
                "then set memory_record=<id>:<digest>; gate and finish read it back in this project. "
                "Use not_needed with the observed reason when canonical rules already cover the lesson or no reusable fact exists; "
                "never invent a lesson. Discuss whether recalled advice applied in the existing causal assessment."
            )
            lines.append(
                f"    capture: {stable_launcher_path()} project-memory --project <TARGET_REPO> "
                "capture --source <checked-evidence> --review-on <YYYY-MM-DD>"
                "; verified lesson on stdin; retain id:digest for memory_record. Write authority "
                "required; applicability/source-path options: docs/project-memory.md."
            )
            lines.append(
                f"    skills_checked: use canonical skill slugs {loaded_note}, "
                "not file paths; include a skill actually loaded by this run."
            )
            lines.append(
                "    efficiency: no_waste|unmeasured|improvement_needed; include efficiency_evidence. "
                "For improvement_needed include efficiency_cause, efficiency_reduction, "
                "efficiency_verification and use reusable_gap with existing same-closeout maintenance. "
                "Reuse current evidence; do not add discovery or weaken required checks."
            )
    return lines


def _rendered_fields(gate: str, fields: tuple[str, ...]) -> str:
    """Name each field, and its accepted values when the set is closed."""

    enums = gate_field_enums(gate)
    return ", ".join(
        f"{field} ({'|'.join(enums[field])})" if field in enums else field
        for field in fields
    )


def _start_capsule_detail(args: argparse.Namespace) -> str:
    """Describe the lazy parent-to-worker capsule boundary."""

    _ = args
    return "execution capsule creation deferred until a worker handoff"


def _derive_finish_gates(args: argparse.Namespace) -> list[str]:
    """Gates finish records itself when their proof already exists."""

    from agent_commit_ready import derive_commit_readiness
    from agent_finish_retrospective_default import derive_retrospective_default

    evidence = preflight_evidence_path(args)
    return [line for line in (
        derive_commit_readiness(args.project, args.rules, evidence),
        derive_retrospective_default(evidence),
    ) if line]


def _finish_preconditions(args: argparse.Namespace) -> int | None:
    transferred_cancellation, cancellation_failure = _transferred_cancellation(args)
    if cancellation_failure is not None:
        return finish_with_result(
            "finish",
            False,
            [
                "bound source run carries transferred-cancellation evidence",
                cancellation_failure,
                "source finish gates were not evaluated and cancellation evidence was preserved",
            ],
            args.output,
            {"cancellation": transferred_cancellation or {}},
            args.repair_cycle,
            invocation_error=True,
        )
    if transferred_cancellation is not None:
        if transferred_cancellation.get("reason") == ABANDONED:
            return finish_with_result(
                "finish", False, ["this run was explicitly abandoned; no completion was recorded"],
                args.output, {"cancellation": transferred_cancellation}, args.repair_cycle,
                invocation_error=True,
            )
        return finish_with_result(
            "finish",
            True,
            [
                "bound source run is already settled as cancelled",
                "completed linked-worktree replacement owns the finished lifecycle",
                "source gate evidence remains immutable and was not re-evaluated",
            ],
            args.output,
            {"cancellation": transferred_cancellation},
            args.repair_cycle,
        )

    if (replaced := _replaced_run_finish(args)) is not None:
        return replaced
    from agent_work_completion import work_completion_failures

    evidence = preflight_evidence_path(args)
    pending = work_completion_failures(args.project, evidence)
    if len(pending) == 1 and pending[0].startswith("requested scope has not been reconciled"):
        from agent_work_completion import reconcile_reviewed_scope
        try:
            if reconcile_reviewed_scope(args.project, args.rules, evidence):
                pending = work_completion_failures(args.project, evidence)
        except (OSError, ValueError, RuntimeError, TypeError, IndexError):
            pass  # The explicit checkpoint command remains available.
    if pending:
        import shlex
        from agent_continuation_store import continuation_path
        from agent_execution_capsule_state import read_json_object
        from agent_pending_publication import PUSH_CLOSEOUT_GUIDANCE, admitted_effect

        packet = continuation_path(args.project, evidence.parent.name)
        if packet.is_file() and not any("--work-json" in line for line in pending):
            pending.append(shlex.join(["jq", "{phase, work, checkpoint}", str(packet)]))
        guidance = PUSH_CLOSEOUT_GUIDANCE if admitted_effect(read_json_object(evidence)) == "external_write" else ()
        print_status("finish", False, ["requested delivery is still pending", *pending, *guidance,
                                      "Keep this run active; resolve remaining work or report a blocked partial result."])
        return 3
    return None


def finish_hook(args: argparse.Namespace) -> int:
    if (pending := _finish_preconditions(args)) is not None:
        return pending
    command = [
        "--project",
        str(args.project),
        "--rules",
        str(args.rules),
    ]
    if args.evidence:
        command.extend(["--evidence", str(args.evidence)])
    if args.allow_vibeguard_review:
        command.extend(["--allow-vibeguard-review", args.allow_vibeguard_review])

    from agent_finish_retrospective_default import friction_summary, record_finish_retrospective
    derived = [friction_summary(preflight_evidence_path(args))]
    if getattr(args, "retrospective_record", None) is not None:
        try:
            derived.extend(record_finish_retrospective(args, args.retrospective_record))
        except (OSError, ValueError, RuntimeError) as error:
            return finish_with_result("finish", False, [*derived, str(error)], args.output, {},
                                      args.repair_cycle, invocation_error=True)
    derived.extend(_derive_finish_gates(args))
    with stage("finish_check"):
        result = run_script_main(ROOT / "scripts" / "agent-finish-check.py", command, args.project)
    success = result["returncode"] == 0
    details = ["finish check completed" if success else "finish check failed"]
    details.extend(derived)
    details.extend(_summary_lines(result))
    if success:
        from agent_publication_admission import PublicationAdmission

        publication_failure: list[str] = []
        captured = PublicationAdmission.record_finish(
            args.project, preflight_evidence_path(args), publication_failure,
        )
        details.append("publication inputs: captured" if captured else
                       "publication inputs: unavailable"
                       + (f" ({publication_failure[0]})" if publication_failure else "")
                       + "; this finish does not admit post-finish publication"
                       # Named here because the next step is usually a commit
                       # or merge, and without it that step was simply denied.
                       + ". With user authority for commit/merge/push: "
                       f"start --continue-from {preflight_evidence_path(args).parent.name} "
                       "--command commit --approved-effect git_write for a local commit, or "
                       "--approved-effect external_write for an authorized push. "
                       "Review the authorized publication unit and finish that run to record its receipt, "
                       "then run the admitted publication command")
        pending_lines, pending_failure = _pending_publication_lines(args, captured)
        if pending_failure:
            # Fail closed: a deferred publication with no stored receipt would
            # look complete. Leave the run active so finish can be retried.
            print_status("finish", False, ["deferred publication could not be recorded", pending_failure,
                                          "Keep this run active; resolve the reported staging/target or receipt-write failure and rerun finish."])
            return 3
        details.extend(pending_lines)
        # Complete the registry first. If the process dies between these two
        # writes, the run is already terminal and cannot be resumed from a
        # packet that still displays the pre-finish checkpoint.
        _transition_finished_run(args, True)
        from agent_shared_memory_bridge import promote_finish_takeaway
        if promoted_note := promote_finish_takeaway(args.project, preflight_evidence_path(args)):
            details.append(promoted_note)
        from agent_review_hook import reported_review_findings

        if reported_review_findings(preflight_evidence_path(args)):
            details.append(
                "review findings: this read-only review completed with findings; "
                "report them as its result (no repair cycle is owed)"
            )
        details.extend(_closed_run_lines(args.project))
        details.append(
            record_lifecycle_checkpoint(
                args,
                "lifecycle",
                phase="done",
                finalize_completed=True,
            )
        )
        if nudge := context_nudge(runtime_session(), preflight_evidence_path(args).parent.name):
            details.append(nudge)
    elif result["returncode"] == 3:
        # Pending closeout is owed work, not a failed run. Retiring it here
        # dropped the run out of ACTIVE_RUN_STATES, so runtime evidence no
        # longer resolved and the edit gate refused the very skill-document
        # writes the closeout asks for. Leaving the state alone was not enough:
        # the usual sequence is a finish that fails on a missing gate, the gate
        # being recorded, and the retry returning pending closeout, so the run
        # is already failed by then. Exit code 3 is only reachable once every
        # other check passed, so reviving the claim here cannot smuggle an
        # unfinished failure back into an active run.
        details.append(record_lifecycle_checkpoint(args, "lifecycle"))
        _resume_run_for_closeout(args)
    else:
        # A failed finish remains a resumable checkpoint, so record it while
        # the run is still active and only then move the registry to failed.
        details.append(record_lifecycle_checkpoint(args, "lifecycle"))
        _transition_finished_run(args, False)
    drift_kind = _finish_drift_kind(result)
    return finish_with_result(
        "finish",
        success,
        details,
        args.output,
        {"finish_check": result},
        args.repair_cycle,
        pending_closeout=result["returncode"] == 3,
        refreshable_failure=drift_kind == "refresh",
        drift_receipt=drift_kind if drift_kind.startswith("doc_receipt") else "",
    )


def _fast_forward_line(project: Path) -> str:
    """The exact fast-forward this finish admits, with the real main path and commit.

    The line used to read `git -C <main> merge --ff-only <HEAD>`; an agent typed
    `HEAD` literally, which names main's own HEAD, was refused, and handed the
    merge to the user. The commit is named once it exists (a clean worktree
    whose HEAD is not main's); otherwise the agent fills in the sha it commits.
    """

    import subprocess

    def git(*arguments: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(project), *arguments],
                check=False, capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    top = git("rev-parse", "--show-toplevel")
    main = Path(common).parent if common and Path(common).name == ".git" else None
    if main is None or not top or main.resolve() == Path(top).resolve():
        return ""
    head = git("rev-parse", "HEAD")
    main_head = subprocess.run(
        ["git", "-C", str(main), "rev-parse", "HEAD"], check=False, capture_output=True, text=True
    ).stdout.strip()
    committed = head and head != main_head and not git("status", "--porcelain")
    commit = head if committed else "<the commit sha>"
    return (
        "For authorized local-only integration of this settled task with no remaining "
        "delivery checkpoints or keep request, default to one-step integration and retirement: "
        "from the primary checkout use python3 <MORU_ROOT>/scripts/agent_retire_delivery.py "
        "<branch> <full-tip> --integrate-local under Branch Cleanup rules. "
        "Verify both entries are gone before opening a replacement. "
        f"If separate integration is needed, bringing this worktree's commit into the main checkout is admitted by this "
        f"finish while the worktree stays clean and unchanged: "
        f"`git -C {main} merge --ff-only {commit}`. Name the commit, never `HEAD`: "
        "in that command HEAD is main's own HEAD. Do not open a commit route for it."
        " If delivery checkpoints remain, merge and settle them before separate cleanup. "
        "Otherwise after authorized integration and settlement, unless asked to keep it, "
        "run python3 <MORU_ROOT>/scripts/agent_retire_delivery.py <branch> <full-tip> "
        "from the primary checkout. Use --local-only for settled local-only delivery. "
        "Preserve and report blocked pairs. Never push for cleanup or delete a remote without explicit authority."
    )


def _pending_publication_lines(args: argparse.Namespace, receipt_captured: bool) -> tuple[list[str], str]:
    """Persist finish-deferred publication; returns (lines, failure) and never swallows a failure."""
    from agent_pending_publication import pending_reason, record_pending, split_remaining
    from agent_work_completion import bound_work_packet

    try:
        evidence = preflight_evidence_path(args)
        preflight = json.loads(evidence.read_text(encoding="utf-8"))
        packet = bound_work_packet(args.project, evidence) or {}
        _blocking, deferred = split_remaining(preflight, (packet.get("work") or {}).get("remaining_work") or [], args.project)
        if not deferred:
            return [], ""
        if not receipt_captured:
            return [], "the publication receipt was not captured, so deferred publication cannot be admitted"
        failure = record_pending(args.project, evidence, deferred)
        return ([pending_reason(args.project, evidence)] if not failure else []), failure
    except (OSError, ValueError, TypeError, RuntimeError) as error:
        return [], f"pending publication could not be evaluated ({type(error).__name__})"


def _closed_run_lines(project: Path) -> list[str]:
    """What a successful finish leaves the agent to do, including the memory capture point.

    New routes settle memory in their existing retrospective gate before
    finish. This reminder adds neither a new gate nor post-completion work.
    """

    return [
        "This run is closed; finish attests verification, not pending actions. Continue "
        "authorized steps in the verified scope; report the initial request, any scope "
        "changes, and how each outcome was handled and verified without repeating "
        "review/finish. New effects, targets or changed evidence need admission. "
        + _fast_forward_line(project),
        "Project memory: retain the verified stored record or grounded not_needed decision; "
        "capture before that gate and finish. Historical runs keep their original contract.",
    ]


def _replaced_run_finish(args: argparse.Namespace) -> int | None:
    """Answer a finish on a run its own session replaced, else None.

    Gates were never recorded on such a run, so evaluating them only demanded a
    retrospective for work done elsewhere.
    """

    superseded = _superseded_run(args)
    if superseded is None:
        return None
    return finish_with_result(
        "finish",
        False,
        [
            f"bound run {superseded.get('run_id')} was cancelled when run "
            f"{superseded.get('superseded_by')} replaced it in this session",
            "a replaced run has nothing left to finish here; its gates were not evaluated",
            "finish the replacing run in its own checkout, or start a new run for new work here",
        ],
        args.output,
        {},
        args.repair_cycle,
        invocation_error=True,
    )


def _superseded_run(args: argparse.Namespace) -> dict[str, Any] | None:
    """The bound run when its own session replaced it, without a transfer receipt.

    Starting a run in a linked worktree cancels the session's run in the other
    checkout and records ``superseded_by``. Such a run never reaches finish:
    its work, if any, is owned by the replacement, and `cancel` -- not this
    path -- is what settles a transfer with a receipt.
    """

    try:
        evidence_path = preflight_evidence_path(args)
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        run_id = str(preflight.get("agent_run_id") or "").strip()
        run = registered_run(args.project, evidence_path, run_id=run_id) if run_id else None
    except (OSError, RuntimeError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if (
        not isinstance(run, dict)
        or run.get("state") != "cancelled"
        or not run.get("superseded_by")
        or isinstance(run.get("cancellation"), dict)
    ):
        return None
    return run


def _transferred_cancellation(
    args: argparse.Namespace,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return the validated terminal record for a transferred source run.

    Cancellation already proves the completed replacement before it atomically
    settles the source run. Replaying finish against that immutable run must not
    ask the source checkout to reproduce gates owned by the replacement.
    """

    try:
        evidence_path = preflight_evidence_path(args)
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        run_id = str(preflight.get("agent_run_id") or "").strip()
        run = registered_run(args.project, evidence_path, run_id=run_id)
    except (OSError, RuntimeError, TypeError, ValueError, json.JSONDecodeError):
        return None, None
    if not isinstance(run, dict):
        return None, None
    cancellation = run.get("cancellation")
    if not isinstance(cancellation, dict):
        return None, None
    receipt_failure = cancellation_receipt_failure(
        cancellation,
        source_run_id=run_id,
        request_fingerprint=str(run.get("request_fingerprint") or ""),
    )
    if receipt_failure is not None:
        return cancellation, receipt_failure
    if run.get("state") != "cancelled":
        return (
            cancellation,
            "transferred cancellation is not in the settled cancelled state",
        )
    drift = cancellation_worktree_drift(args.project, cancellation)
    if drift is not None:
        return cancellation, drift
    return cancellation, None


_REVIEW_DRIFT_FAILURES = frozenset(
    {
        "FAIL: review hook attestation project worktree binding is stale",
        "FAIL: review hook attestation rules worktree binding is stale",
        "FAIL: missing required gate evidence: review hook",
    }
)
_REQUIRED_DOC_DRIFT_LINES = (
    "FAIL: execution capsule required doc size changed: ",
    "FAIL: execution capsule required doc hash changed: ",
    "FAIL: execution capsule required doc changed after documentation evidence: ",
)
_REQUIRED_DOC_DRIFT_COMPANIONS = (
    "FAIL: required-doc drift recovery: ",
)


def _finish_drift_kind(result: dict[str, Any]) -> str:
    """Classify a finish failure made only of drift, or return "" for any other.

    `refresh` is stale review attestation or intrinsic analysis drift: a fresh
    start/review is the recovery. Required-doc drift is not: finish already
    names the documentation receipts that bind the verified final bytes to the
    snapshot baseline in this same run, so a fresh lifecycle would erase the
    failed checkpoint instead of binding to it. `doc_receipt_then_review` adds
    a same-run review rerun when the review attestation is also stale; a failed
    finish leaves the run `failed`, not settled, so the review hook still binds.
    Analysis drift keeps `refresh` even beside doc drift, because a read-only
    route cannot record an updated-document receipt and a fresh start rebinds.
    """

    if result.get("returncode") != 1:
        return ""
    output = f"{result.get('stdout', '')}\n{result.get('stderr', '')}"
    failure_lines = [
        line.strip()
        for line in output.splitlines()
        if line.strip().startswith("FAIL:")
    ]
    if not failure_lines or not all(
        line in _REVIEW_DRIFT_FAILURES
        or line.startswith(_REQUIRED_DOC_DRIFT_LINES + _REQUIRED_DOC_DRIFT_COMPANIONS)
        or _is_intrinsic_analysis_drift(line)
        for line in failure_lines
    ):
        return ""
    stale_review = any(
        line in _REVIEW_DRIFT_FAILURES and "binding is stale" in line
        for line in failure_lines
    )
    doc_drift = any(line.startswith(_REQUIRED_DOC_DRIFT_LINES) for line in failure_lines)
    if any(_is_intrinsic_analysis_drift(line) for line in failure_lines):
        return "refresh"
    if doc_drift:
        review_owed = any(line in _REVIEW_DRIFT_FAILURES for line in failure_lines)
        return "doc_receipt_then_review" if review_owed else "doc_receipt"
    return "refresh" if stale_review else ""


def _is_refreshable_finish_drift(result: dict[str, Any]) -> bool:
    """Recognize finish failures that only require a fresh start/review."""

    return _finish_drift_kind(result) == "refresh"


def _is_intrinsic_analysis_drift(line: str) -> bool:
    """Whether this failure is an analysis run an upstream write overtook.

    Two callers ask the same question of the same line -- whether any failure
    is this one, and whether every failure is refreshable -- and the three-part
    match was written out twice. A wording change to one copy and not the other
    would leave the wrapper offering a refresh it then refuses to apply.
    """

    return (
        line.startswith("FAIL: read-only execution was declared but the ")
        and " root changed after start; " in line
        and "the analysis route is intrinsically read-only; wait for concurrent writers "
        "to settle, then rerun start and finish with refreshed workspace fingerprints"
        in line
    )


def _claim_refusal_detail(claim: dict[str, Any]) -> str:
    """Explain a refusal the agent cannot otherwise see in the registry.

    A run held past the staleness window by a still-living process keeps the
    path until its grace ceiling, so without naming it the agent only sees a
    path that stays blocked for no visible reason.
    """

    detail = (
        "preflight evidence is already bound to another active request; "
        "use one isolated --evidence .moru/runs/<opaque>/preflight.json path "
        "for the full start/gate/review/finish lifecycle"
    )
    if claim.get("held"):
        detail += (
            "; the holding run reported no progress recently but its owning "
            "process is still alive, so it keeps the path until it finishes or "
            "its grace ceiling expires"
        )
    return detail


def _release_claimed_run(
    args: argparse.Namespace,
    run: dict[str, Any] | None,
    *,
    restore_refresh: bool = True,
) -> str:
    """Give back the evidence path when the start that claimed it never began.

    The claim is taken before preflight so two starts cannot both win the path.
    A start that then fails produced no run to protect, and leaving the claim
    standing would block the next attempt for a whole staleness window.
    """

    if not run:
        return ""
    try:
        released = release_run_claim(
            args.project,
            preflight_evidence_path(args),
            str(run.get("run_id") or ""),
            restore_refresh=restore_refresh,
        )
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        return f"agent run claim cleanup failed: {type(error).__name__}"
    return "" if released is not None else "agent run claim cleanup failed: claim not found"


def _capture_preflight_refresh_state(
    args: argparse.Namespace,
    evidence_path: Path,
    claimed: dict[str, Any],
) -> dict[Path, bytes | None]:
    paths = (
        evidence_path,
        gate_evidence_path_for_preflight(evidence_path),
        repair_checkpoint_path_for_preflight(evidence_path),
    )
    if claimed.get("refresh_previous_state"):
        paths += (context_snapshot_path(args.project),)
    snapshot: dict[Path, bytes | None] = {}
    for path in paths:
        try:
            snapshot[path] = path.read_bytes() if path.exists() else None
        except OSError as error:
            raise RuntimeError(
                f"cannot preserve preflight refresh state: {path.name}"
            ) from error
    return snapshot


def _restore_preflight_refresh_state(
    snapshot: dict[Path, bytes | None],
) -> list[str]:
    failures: list[str] = []
    for path, content in snapshot.items():
        try:
            if content is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write_bytes(path, content)
        except OSError:
            failures.append(f"preflight refresh rollback failed: {path.name}")
    return failures


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _register_started_run(
    args: argparse.Namespace,
    details: list[str],
    claimed: dict[str, Any] | None,
) -> bool:
    """Commit preflight identity, then atomically promote its transient claim."""

    try:
        evidence_path = preflight_evidence_path(args)
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
        claimed_run_id = str((claimed or {}).get("run_id") or "")
        if not claimed_run_id:
            raise ValueError("start claim has no opaque run id")
        # Persist every byte needed by later hooks before publishing this run as
        # active. A kill before the promotion leaves only a hook-owned transient
        # claim; a kill after it leaves complete runtime evidence.
        payload["agent_run_id"] = claimed_run_id
        resume_generation = int((claimed or {}).get("resume_generation") or 0)
        if resume_generation:
            payload["runtime_session"]["resume_generation"] = resume_generation
        write_json(evidence_path, payload)
        resync_gate_evidence_ledger(evidence_path, payload)
        run = register_run(
            args.project,
            evidence_path,
            payload.get("route") or {},
            payload.get("request_intake") or {},
            reuse_run_id=claimed_run_id,
        )
        if run.get("run_id") != claimed_run_id or run.get("state") != "running":
            raise ValueError("start claim was not promoted atomically")
        details.append("agent run registry: running")
        # Neither of these was printed anywhere, and a run now lives in a
        # directory named by an opaque id, so the only way to reach it was to
        # guess: one session spent eight of its thirteen hook calls on that,
        # recorded gates against a stray ledger it had named as `--evidence`,
        # and was told at `review` that the run id was not bound. The path is
        # stated once, and so is the fact that naming it is usually needless.
        details.append(f"run id: {claimed_run_id}")
        details.append(f"evidence: {evidence_path}")
        try:
            from agent_exhaustive_scope import maybe_bootstrap_exhaustive_manifest
            manifest_note = maybe_bootstrap_exhaustive_manifest(
                args.project, evidence_path, str(getattr(args, "request", "") or "")
            )
            if manifest_note:
                details.append(manifest_note)
        except (OSError, ValueError, RuntimeError):
            pass
        details.append(
            "later hooks in this runtime session find this run on their own; pass --evidence only for "
            "a worker's issued path or from another session, and then only this preflight.json"
        )
    except (OSError, ValueError, TypeError) as error:
        details.append(f"agent run registry: unavailable; start refused ({error})")
        return False
    # After promotion, never before: settling the earlier claims is only correct
    # once this run is the one that supersedes them. A failure here leaves extra
    # active claims, which costs this session its edit gate but not the start
    # itself, so it reports rather than refuses.
    # Only a new request supersedes paused runs and other checkouts' runs; a
    # continuation or a resumed claim keeps the same-project active-claim
    # settle. That settles an active predecessor action, which the new action
    # supersedes (its evidence was already read at admission and stays on
    # disk), but never a paused one, whose state lies outside that set.
    continued = str(getattr(args, "continue_from", "") or "")
    preserved: list[str] = []
    failed: list[str] = []
    try:
        superseded = settle_superseded_session_runs(
            args.project,
            keep_run_id=claimed_run_id,
            new_request=not continued and not resume_generation,
            preserved=preserved,
            failed=failed,
        )
    except (OSError, RuntimeError, ValueError, TypeError):
        details.append(
            "agent run registry: superseded-run settle failed; "
            "earlier runs in this session may still deny edits"
        )
        return True
    # Settling is not a refusal: this start succeeded. Counting it as a block
    # put 55 successful starts a week into the recurring-block report.
    if superseded:
        details.append(
            f"agent run registry: settled {len(superseded)} superseded run(s) "
            "from this runtime session"
        )
    for run_id in failed:
        details.append(
            f"agent run registry: superseded run {run_id} had failed; "
            "it was cancelled with its failure kept on its record"
        )
    for run_id in preserved:
        details.append(
            f"agent run registry: superseded run {run_id} left uncommitted work in its "
            "checkout; it was cancelled with its files untouched"
        )
    return True


def _bind_read_only_execution_state(
    args: argparse.Namespace,
    details: list[str],
) -> bool:
    """Bind a VibeGuard-skipping run to strong start-time workspace bytes."""

    evidence_path = preflight_evidence_path(args)
    try:
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
        if not (payload.get("execution_mode") or {}).get("read_only"):
            return True
        # Both roots matter. A read-only run against a separate rules checkout
        # can still edit that checkout, and fingerprinting the project twice
        # would let those edits through the finish check unseen.
        project_state, rules_state = git_states_for_paths(args.project, args.rules)
        payload["read_only_execution_state"] = {
            "project": project_state,
            "rules": rules_state,
        }
        write_json(evidence_path, payload)
        resync_gate_evidence_ledger(evidence_path, payload)
    except (OSError, RuntimeError, ValueError, TypeError, json.JSONDecodeError) as error:
        details.append(f"read-only execution state: capture failed ({error})")
        return False
    details.append("read-only execution state: bound")
    return True


def _refresh_run_heartbeat(args: argparse.Namespace) -> None:
    """Mark the run alive on every post-start lifecycle hook.

    Any hook reaching this point is an agent actively working the run, which is
    the proof of life the staleness sweep needs. Registry problems must never
    block the hook itself, so failures here stay silent.
    """

    try:
        _resume_run_for_closeout(args)
        touch_run(args.project, preflight_evidence_path(args))
    except (OSError, RuntimeError, ValueError, TypeError):
        return


def _resume_run_for_closeout(args: argparse.Namespace) -> None:
    """Return a pending-closeout run to an active state so it can finish its work.

    The closeout may stage or apply a skill-document change, and the edit gate
    only resolves session evidence for an active run. Pending closeout also
    tells the agent not to run repair-verify, so without this the run has no
    route back to an active state at all.

    The registry owns the decision: a general transition accepted any prior
    state, so replaying this on a run that had already completed resurrected it
    and put an extra active run back on the shared evidence path.
    """
    try:
        evidence_path = args.evidence or project_state_dir_target(args.project) / "preflight.json"
        current_session = runtime_session()
        if os.environ.get("MORU_SUB_RUN_EVIDENCE") == str(evidence_path.resolve()) and current_session:
            from agent_sub_run_rebind import adopt_sub_run_owner_for_session, rebind_sub_run_evidence
            from agent_runtime_session import _normalize_runtime_name

            runtime, session_id = current_session["runtime"], current_session["session_id"]
            if rebind_sub_run_evidence(
                args.project, runtime, session_id, normalize=_normalize_runtime_name,
            ) is None:
                adopt_sub_run_owner_for_session(
                    args.project, evidence_path, runtime, session_id, normalize=_normalize_runtime_name,
                )
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
        recorded_session = payload.get("runtime_session") or {}
        same_runtime_session = bool(
            current_session.get("runtime")
            and current_session.get("runtime") == recorded_session.get("runtime")
            and recorded_session_id(payload) == current_session.get("session_id")
        )
        resumed = resume_run_for_closeout(
            args.project,
            evidence_path,
            run_id=payload.get("agent_run_id"),
            same_runtime_session=same_runtime_session,
        )
        if resumed is not None:
            generation = int(resumed.get("resume_generation") or 0)
            recorded = int(recorded_session.get("resume_generation") or 0)
            if generation != recorded:
                if not rebind_recorded_runtime_session(
                    project=args.project,
                    evidence_path=evidence_path,
                    run_id=str(resumed["run_id"]),
                    resume_generation=generation,
                ):
                    raise RuntimeError("closeout resume lost its runtime session binding")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return


def _transition_finished_run(args: argparse.Namespace, success: bool) -> None:
    try:
        evidence_path = args.evidence or project_state_dir_target(args.project) / "preflight.json"
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
        transition_run(
            args.project,
            evidence_path,
            "completed" if success else "failed",
            run_id=payload.get("agent_run_id"),
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return
    if success:
        settle_work_card(args.project, evidence_path, "done")


def _refresh_started_context(
    args: argparse.Namespace,
    details: list[str],
    *,
    prior_repair_binding: dict[str, str] | None = None,
) -> bool:
    try:
        evidence_path = preflight_evidence_path(args)
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
        snapshot_path = context_snapshot_path(args.project)
        prior_failures: list[str] = []
        if snapshot_path.exists():
            prior_failures = validate_context_snapshot(
                args.project,
                args.rules,
                payload.get("route") or {},
                payload.get("request_intake") or {},
            )
            if prior_failures and not context_snapshot_failures_are_replaceable(
                prior_failures
            ):
                raise ValueError("context snapshot validation failed: " + "; ".join(prior_failures))
            if prior_failures:
                details.append("context snapshot: stale request replaced")
        _, post_failures = refresh_and_validate_context_snapshot(
            args.project,
            args.rules,
            payload.get("route") or {},
            payload.get("request_intake") or {},
        )
        if post_failures:
            raise ValueError("context snapshot validation failed after refresh: " + "; ".join(post_failures))
        rebind_status = rebind_failure_checkpoints_after_required_doc_refresh(
            evidence_path=evidence_path,
            preflight=payload,
            prior_binding=prior_repair_binding or {},
            required_doc_drift=context_snapshot_failures_are_required_doc_drift(
                prior_failures
            ),
        )
        if rebind_status == REPAIR_REBIND_CONFLICT:
            raise ValueError("repair checkpoint ledger changed during context refresh")
        if rebind_status == REPAIR_REBOUND:
            details.append("repair checkpoints: rebound after required-doc drift")
        details.append("context snapshot: refreshed")
        return True
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        details.append(f"context snapshot: validation failed ({error})")
        if not any((args.rules / marker).is_file() for marker in ("AGENTS.md", "workflow-doc-surfaces.json")):
            details.append(f"--rules {args.rules} is not a Moru Core root; use --rules {ROOT}")
        return False


def _summary_lines(result: dict[str, Any]) -> list[str]:
    # FAIL lines must never be dropped: hiding some failures makes fixed
    # reruns surface "new" complaints that were failing all along.
    info_lines: list[str] = []
    fail_lines: list[str] = []
    for stream in ("stdout", "stderr"):
        for line in result.get(stream, "").splitlines():
            stripped = line.strip()
            if stripped.startswith("FAIL:"):
                fail_lines.append(stripped)
            elif stripped.startswith((
                "Route:",
                "Required hooks:",
                "Conditional hooks:",
                "VibeGuard overall:",
                "Required gates:",
                "Failure retrospective required:",
                "Warning: shared rules changed",
                "Git diff check skipped:",
                "VibeGuard review note:",
                "Closeout retrospective:",
                "Retrospective lesson candidate:",
                "Retrospective lesson resolved:",
                "Global lessons:",
                "Recurring block:",
                "- routed doc candidates:",
                "- on-demand reference docs:",
            )):
                info_lines.append(stripped)
    if not fail_lines and result.get("returncode") not in (0, None):
        fail_lines = _fallback_failure_lines(result)
    # Room for up to three recurring-block lines beside the routed-doc lines.
    return info_lines[:11] + fail_lines


def _fallback_failure_lines(result: dict[str, Any]) -> list[str]:
    """Surface a raw error when the failure has no line in the FAIL: format.

    Argument-parsing errors, uncaught exceptions, and other non-`FAIL:`
    failures were silently dropped here, leaving callers with only
    "preflight failed" and no way to tell an invalid --command typo apart
    from an actual classification block.
    """

    for stream in ("stderr", "stdout"):
        lines = [line.strip() for line in result.get(stream, "").splitlines() if line.strip()]
        if lines:
            return [f"FAIL: {line}" for line in lines[-3:]]
    return [f"FAIL: process exited with code {result.get('returncode')}"]


def _add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "hook",
        choices=(
            "start",
            "cancel",
            "fingerprint",
            "handoff",
            "resume",
            "checkpoint",
            "gate",
            "gate-batch",
            "verify",
            "review",
            "finish",
            "skill-feedback",
            "skill-draft",
            "skill-curate",
            "skill-review",
            "skill-maintenance",
            "repair-verify",
        ),
    )
    parser.add_argument("--project", type=directory_or_new_child, default=Path.cwd())
    parser.add_argument(
        "--create-project",
        action="store_true",
        help=(
            "start only: create --project (a new child of an existing directory) and "
            "git-init it; needs a writable, non-read-only effect approved in this start"
        ),
    )
    parser.add_argument("--rules", type=existing_directory, default=ROOT)
    parser.add_argument(
        "--output",
        type=existing_path,
        help=(
            "hook result output for start, handoff, review, or finish; this is not "
            "the preflight evidence consumed by later lifecycle hooks"
        ),
    )
    parser.add_argument(
        "--evidence", "--evidence-file",
        type=existing_path,
        help="preflight evidence path; start writes it and finish reads it",
    )
    parser.add_argument(
        "--repair-cycle",
        type=repair_cycle,
        default=0,
        help="0 for normal execution, 1 only after a verified Moru Core repair",
    )
    parser.add_argument("--repair-target", default="")
    parser.add_argument("--repair-evidence", default="")
    parser.add_argument(
        "--resume-checkpoint", default="",
        type=lambda value: "review" if value.strip() == "review hook" else value.strip(),
        help="failed checkpoint name; 'review hook' is an alias for 'review'",
    )
    parser.add_argument(
        "--repair-verification-kind",
        choices=("py_compile", "unittest", "vibeguard", "workflow_validate"),
        default="workflow_validate",
    )
    parser.add_argument("--repair-test-selector", default="")
    parser.add_argument(
        "--repair-receipt-output",
        type=existing_path,
        help="optional project-local output path for repair-verify",
    )


def _add_start_arguments(parser: argparse.ArgumentParser) -> None:
    start = parser.add_argument_group("start hook")
    start.add_argument("--verbose", action="store_true", help="include start reference material and extended guidance")
    start.add_argument("--continue-from", default="", help="prior registered action of the same work; never inherits authority")
    start.add_argument("--reuse-inputs", default="", help="runtime attestation of unchanged verification scope, toolchain, artifacts and external inputs, independent of commit metadata")
    start.add_argument("--commit-ready", action="store_true", help="prepare exact staged, completed same-session review for commit; never commits")
    start.add_argument("--command", default="task", help="workflow route command for start")
    start.add_argument("--request", help="current user request")
    start.add_argument(
        "--intent-envelope",
        default="",
        help=(
            "runtime intent envelope as JSON or a path to it; when supplied it "
            "is the authority for intent, target and effect"
        ),
    )
    start.add_argument(
        "--approval-record",
        "--user-approval",
        dest="approval_record",
        default="",
        help=(
            "separate bound user approval record as JSON or a path; "
            "--user-approval is a compatibility alias; required when the "
            "effective route reaches git_write or above"
        ),
    )
    start.add_argument(
        "--intent",
        default="",
        help=(
            "safe intent slug for compact authority input, matching "
            f"{SAFE_SLUG_PATTERN} (for example {SAFE_SLUG_EXAMPLE}; hyphens are "
            "folded to underscores): a short reusable category name, never the "
            "request text. start binds it to the current request and runtime "
            "session without a separate fingerprint call"
        ),
    )
    start.add_argument(
        "--owner-message-evidence",
        default="",
        help="Cleanup only: JSON with the runtime session_id, message_id or timestamp, and exact quote",
    )
    start.add_argument(
        "--target-summary",
        default="",
        help="one bounded target line for compact authority input",
    )
    start.add_argument(
        "--requested-effect",
        choices=EFFECTS,
        default="",
        help="optional effect claim; defaults to the selected route's minimum effect",
    )
    start.add_argument(
        "--approved-effect",
        choices=EFFECTS,
        default="",
        help=(
            "effect ceiling explicitly authorized by the current request; required "
            "for compact git_write, external_write, and destructive starts"
        ),
    )
    start.add_argument(
        "--prohibited-effect",
        action="append",
        choices=EFFECTS,
        default=[],
        help="effect prohibited by the current request; repeat when needed",
    )
    add_decision_attribution_arguments(start)
    parser.add_argument(
        "--continuation-scope",
        default="",
        help=(
            "bounded prior scope for a terse follow-up; target context only, "
            "never current-request intent"
        ),
    )
    start.add_argument(
        "--request-classified",
        action="store_true",
        help=(
            "delegated-worker only: reuse request intake from a ready, valid, "
            "matching parent capsule; also pass the exact bound --request"
        ),
    )
    start.add_argument("--classification-evidence", default="")
    start.add_argument(
        "--read-only",
        action="store_true",
        help="declare a non-mutating analysis run and skip VibeGuard audits",
    )
    start.add_argument("--surface-path", action="append", default=[],
                       help="repository-verified owner path for guidance routing")
    start.add_argument("--platform", action="append", default=[])
    start.add_argument(
        "--concern",
        action="append",
        choices=sorted(set(CONCERNS) | {key[1] for key in PLATFORM_CONCERNS}),
        default=[],
    )
    start.add_argument(
        "--worker-reservation-token",
        default="",
        help="opaque token issued by the parent handoff for a fallback worker start",
    )


def _add_review_arguments(parser: argparse.ArgumentParser) -> None:
    review = parser.add_argument_group("review hook")
    review.add_argument(
        "--review-outcome",
        choices=("pass", "findings"),
        default="",
        help="structural review decision; findings keeps a writable review checkpoint failed and closes a read-only review with them",
    )
    review.add_argument(
        "--code-review-evidence",
        help="short evidence that the exact diff was reviewed against request and rules",
    )
    review.add_argument(
        "--docs-freshness-evidence",
        "--docs-review-evidence",
        help="short evidence that affected docs were updated or intentionally unchanged",
    )
    review.add_argument(
        "--structure-review-evidence",
        help=(
            "inline evidence text, not a filename; read any evidence file in the caller "
            "and pass its contents. Cover runtime file/function size, top-level owner count, and "
            "responsibility splits were reviewed; new runtime package boundaries must "
            "use explicit labels: owner: ..., allowed imports: ..., forbidden imports: ..., "
            "callers/tests: ..., verification: ..."
        ),
    )
    review.add_argument(
        "--doc-takeaway",
        default="",
        help=(
            "optional rules applied from this route's docs; a later same-session start "
            "that reuses those docs replays it so a compacted context need not reread them"
        ),
    )
    review.add_argument(
        "--boundary-plan-evidence",
        help="short evidence of the owned boundary/scope and nearest verification chosen before implementation",
    )
    review.add_argument(
        "--side-effect-audit-evidence",
        "--side-effect-review-evidence",
        help=(
            "inline evidence text that the final diff and side-effect surfaces were checked; "
            "pass it in the same review invocation when the route requires this audit"
        ),
    )
    review.add_argument(
        "--review-scope",
        choices=REVIEW_SCOPE_CHOICES,
        default="working-tree",
        help=(
            "declare whether review covers the whole working tree, explicit --review-path "
            "pathspecs, a destructive no-diff branch/worktree cleanup, allowlisted "
            "Git-ignored local agent config, or one exact --review-base..--review-head "
            "commit range"
        ),
    )
    review.add_argument(
        "--review-path",
        action="append",
        default=[],
        help="limit review hook changed-path, diff, and structure checks to this pathspec; repeat as needed",
    )
    review.add_argument(
        "--review-base",
        default="",
        help="base commit ref for --review-scope commit-range; resolved to an immutable commit SHA",
    )
    review.add_argument(
        "--review-head",
        default="",
        help="head commit ref for --review-scope commit-range; resolved to an immutable commit SHA",
    )
    review.add_argument(
        "--initial-import-base",
        default="",
        help=(
            "full upstream commit SHA for a wholly staged first import with no HEAD; "
            "check the imported delta without changing the full review and audit scope"
        ),
    )
    review.add_argument(
        "--max-changed-paths",
        type=non_negative_int,
        default=REVIEW_CHANGED_PATH_LIMIT,
        help="fail review when the changed path count is above this limit",
    )
    review.add_argument(
        "--max-source-file-lines",
        type=non_negative_int,
        default=REVIEW_SOURCE_FILE_LINE_LIMIT,
        help="fail review when a changed development source/style file is above this line count",
    )
    review.add_argument(
        "--max-function-lines",
        type=non_negative_int,
        default=REVIEW_FUNCTION_LINE_LIMIT,
        help="fail review when a changed function, class, component, or style block is above this line count",
    )
    review.add_argument(
        "--max-added-lines",
        type=non_negative_int,
        default=REVIEW_ADDED_LINE_LIMIT,
        help=(
            "fail review when a changed development source/style file adds more than this many lines; "
            "raise it only for a file that cannot be split, such as one distributed as a single "
            "standalone artifact, and state the reason in the structure review evidence"
        ),
    )


def _add_finish_arguments(parser: argparse.ArgumentParser) -> None:
    finish = parser.add_argument_group("finish hook")
    finish.add_argument("--allow-vibeguard-review")
    finish.add_argument("--retrospective-record", help="finish: submit or update retrospective gate fields as one JSON object")


def _add_cancel_arguments(parser: argparse.ArgumentParser) -> None:
    cancel = parser.add_argument_group("run cancellation")
    cancel.add_argument(
        "--replacement-evidence",
        type=existing_path,
        help=(
            "completed preflight from another checkout of this repository that "
            "replaced this clean source run"
        ),
    )
    cancel.add_argument(
        "--no-change-evidence",
        help=(
            "why this run correctly produced no diff; settles it as cancelled "
            "once the checkout is clean and its packet records no changed scope"
        ),
    )
    cancel.add_argument(
        "--abandon-reason",
        help="record why the exact run is being abandoned without completion; requires a clean checkout",
    )


def _add_skill_feedback_arguments(parser: argparse.ArgumentParser) -> None:
    feedback = parser.add_argument_group("successful-task skill feedback")
    feedback.add_argument(
        "--skill-feedback-outcome",
        choices=("no_change", "observed"),
        default="no_change",
    )
    feedback.add_argument("--skill-id", default="")
    feedback.add_argument(
        "--feedback-signal",
        choices=tuple(sorted(FEEDBACK_SIGNALS)),
        default="",
        help="schema-owned content-free recurrence signal",
    )
    feedback.add_argument(
        "--draft-proposal",
        default="",
        help="bounded rationale for the proposed skill change",
    )
    feedback.add_argument(
        "--draft-proposal-file",
        default="",
        help="path holding the bounded rationale; preferred over --draft-proposal",
    )
    feedback.add_argument("--feedback-candidate-id", default="")
    feedback.add_argument(
        "--skill-review-outcome",
        choices=("no_change", "stage_patch"),
        default="no_change",
    )
    feedback.add_argument(
        "--feedback-gap",
        default="",
        help=(
            "safe slug naming which gap this is; pass it to skill-feedback so a "
            "later closeout can still review the candidate, and to skill-review "
            "when staging a patch"
        ),
    )
    feedback.add_argument("--change-type", default="")
    feedback.add_argument("--promotion-target", default="")
    feedback.add_argument(
        "--skill-maintenance-outcome",
        choices=("applied", "rejected"),
        default="rejected",
    )
    feedback.add_argument("--verification-kind", default="")
    feedback.add_argument("--maintenance-target", default="")
    feedback.add_argument("--maintenance-test-selector", default="")


def _gate_file(value: str) -> Path:
    raw = value.lstrip()
    if raw.startswith(("{", "[")) and raw[1:].lstrip().startswith(('"', "{", "]", "}")):
        raise argparse.ArgumentTypeError("use --gate-record for inline JSON or --gate-json FILE")
    return existing_path(value)


def _add_gate_arguments(parser: argparse.ArgumentParser) -> None:
    gate = parser.add_argument_group("gate evidence hook")
    gate.add_argument("--test-directory", default="tests", help="verify: project-local unittest discovery directory")
    gate.add_argument("--test-pattern", default="test_*.py", help="verify: unittest discovery filename glob")
    gate.add_argument('--test-selector', action='append', default=[],
                      help='verify: named module/class/method relative to --test-directory; repeat for a bounded batch')
    gate.add_argument("--verify-timeout", type=int, default=600, help="verify: maximum test process seconds")
    gate.add_argument("--retry-reason", default="", help="verify: changed external condition requiring fresh verification")
    gate.add_argument("--gate-name", "--name", dest="gate_name",
                      help="route gate name to record in the structured ledger")
    from agent_hook_gate_records import canonical_status
    gate.add_argument("--status", type=canonical_status, choices=("SUCCESS", "FAIL"), default="SUCCESS")
    gate.add_argument("--source", default="manual")
    gate.add_argument("--gate-evidence", default="")
    gate.add_argument("--field", action="append", default=[], help="structured evidence field as key=value")
    gate.add_argument(
        "--gate-record",
        action="append",
        default=[],
        help="JSON object or array of objects with gate, evidence, fields, source, and status",
    )
    gate.add_argument(
        "--template", dest="gate_template", action="store_true",
        help="gate-batch: print the bound run's remaining gates as fill-in records; records nothing",
    )
    gate.add_argument(
        "--from-plan", action="store_true",
        help="gate-batch: validate the delegation plan once and record remaining role/scope/brief metadata",
    )
    gate.add_argument(
        "--gate-json", "--gates-json",
        type=_gate_file,
        help="JSON file containing a gate evidence object or array of objects",
    )


class _HookArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        if message.startswith("argument --rules:"):
            self.exit(2, f"{self.prog}: error: {message}\n"
                      f"Use the runtime rules root: --rules {ROOT}, or omit --rules to use "
                      "this launcher's default. Project AGENTS.md is read separately.\n")
        self.exit(2, f"{self.prog}: error: {message}\nUse --help for command options.\n")


_HOOK_HELP_GROUPS = {
    "start": (_add_start_arguments,),
    "fingerprint": (_add_start_arguments,),
    "handoff": (_add_start_arguments,),
    "cancel": (_add_cancel_arguments,),
    "resume": (add_resume_arguments,),
    "checkpoint": (add_checkpoint_arguments, _add_review_arguments),
    "gate": (_add_gate_arguments,),
    "gate-batch": (_add_gate_arguments,),
    "verify": (_add_gate_arguments,),
    "review": (_add_review_arguments,),
    "finish": (_add_finish_arguments,),
    "skill-feedback": (_add_skill_feedback_arguments,),
    "skill-draft": (_add_skill_feedback_arguments,),
    "skill-curate": (_add_skill_feedback_arguments,),
    "skill-review": (_add_skill_feedback_arguments,),
    "skill-maintenance": (_add_skill_feedback_arguments,),
    "repair-verify": (),
}


def _build_hook_help_parser(hook: str) -> argparse.ArgumentParser:
    parser = _HookArgumentParser(
        prog=f"{Path(sys.argv[0]).name} {hook}",
        description=f"Run the Moru Core '{hook}' hook.",
        allow_abbrev=False,
    )
    _add_common_arguments(parser)
    for adder in _HOOK_HELP_GROUPS.get(hook, ()):
        adder(parser)
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = _HookArgumentParser(
        description="Run essential Moru Core hooks.",
        allow_abbrev=False,
    )
    _add_common_arguments(parser)
    _add_start_arguments(parser)
    add_resume_arguments(parser)
    add_checkpoint_arguments(parser)
    _add_review_arguments(parser)
    _add_finish_arguments(parser)
    _add_cancel_arguments(parser)
    _add_skill_feedback_arguments(parser)
    _add_gate_arguments(parser)
    return parser


def _parse_args(parser: argparse.ArgumentParser) -> argparse.Namespace:
    argv = sys.argv[1:]
    if any(item in {"-h", "--help"} for item in argv):
        named = next((item for item in argv if item in _HOOK_HELP_GROUPS), "")
        if named:
            return _build_hook_help_parser(named).parse_args(["--help"])
    if argv and argv[0] == "finish" and any(
        argument == "--gate" or argument.startswith("--gate=")
        for argument in argv
    ):
        parser.error(
            "finish no longer accepts --gate; record gate evidence first with "
            "the gate or gate-batch hook, then run finish"
        )
    if argv and argv[0] == "gate":
        argv = [arg.replace("--gate", "--gate-name", 1) if arg == "--gate" or arg.startswith("--gate=")
                else arg for arg in argv]
    args = parser.parse_args(argv)
    _materialize_new_project(parser, args)
    if getattr(args, "retrospective_record", None) is not None and args.hook != "finish":
        parser.error("--retrospective-record is only valid for finish")
    if args.from_plan and (args.hook != "gate-batch" or args.gate_template or args.gate_record or args.gate_json):
        parser.error("--from-plan requires gate-batch without --template or manual gate records")
    if args.test_selector and args.hook != 'verify':
        parser.error('--test-selector is only valid for verify')
    return args


_CREATE_PROJECT_EFFECTS = frozenset({"local_write", "git_write", "external_write"})


def _materialize_new_project(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Create a not-yet-existing `--project` only for an approved writable start.

    Without this a user-approved new repository is a deadlock: `start` needs the
    project to exist and the pre-tool gate refuses `mkdir` before a start. Every
    other case keeps the old refusal: another hook, no `--create-project`,
    `--read-only`, a missing/read effect, or a prohibited write effect.
    """

    if args.project.is_dir():
        return
    refusal = f"expected a directory: {args.project}"
    if args.hook != "start" or not args.create_project:
        parser.error(refusal + (" (new projects need `start --create-project`)" if args.hook == "start" else ""))
    effects = {str(getattr(args, name, "") or "").strip() for name in ("requested_effect", "approved_effect")}
    granted = effects & _CREATE_PROJECT_EFFECTS
    prohibited = set(getattr(args, "prohibited_effect", []) or [])
    if args.read_only or not granted or granted & prohibited:
        parser.error(refusal + " (--create-project needs a non-read-only start with an approved write effect)")
    try:
        args.project.mkdir()
    except OSError as error:
        parser.error(f"cannot create project {args.project}: {error}")
    subprocess.run(["git", "init", "-q", "-b", "main", str(args.project)], capture_output=True, check=False)


def _lifecycle_evidence_error(args: argparse.Namespace) -> str:
    if not args.evidence:
        return ""
    if args.hook == "start":
        try:
            args.evidence.resolve().relative_to(project_state_dir_target(args.project).resolve())
        except (OSError, RuntimeError, ValueError):
            return (
                "start --evidence must be under the current project's state directory "
                "evidence root so later lifecycle hooks can validate the same capsule"
            )
        # Only start is refused: a run already begun under an unbindable name
        # must still be able to review and finish.
        return unbindable_run_directory_error(args)
    try:
        payload = json.loads(args.evidence.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if (
        isinstance(payload, dict)
        and payload.get("hook") == "start"
        and "preflight" in payload
        and "route" not in payload
    ):
        return (
            "--evidence must name the preflight evidence written by start --evidence, "
            "not the start hook result written by --output"
        )
    return _not_preflight_evidence_error(args.evidence, payload)


def _not_preflight_evidence_error(evidence: Path, payload: object) -> str:
    """Refuse a run side-file that was named where the preflight belongs.

    A run directory holds the gate ledger and the continuation packet beside
    the preflight, and the ledger is the one that looks usable. Named as
    `--evidence` it made `gate-batch` report SUCCESS while writing a *second*
    ledger beside the first (`gate-evidence-gate-evidence.json`), so those
    gates went where no finish would read them. `review` was the first call to
    object, several hooks later, and its message named an unbound run id
    rather than the file that caused it.

    Each side-file is identified by fields only it carries, never by the
    absence of the preflight's own: evidence written before a field existed,
    including an empty object, is a run that started and must still be able to
    review and finish. The ledger records which preflight it belongs to, so
    the refusal names the exact file to pass rather than describing one.
    """

    if not isinstance(payload, dict):
        return ""
    recorded = payload.get("preflight_evidence")
    is_ledger = isinstance(recorded, str) and isinstance(payload.get("entries"), list)
    is_packet = all(
        isinstance(payload.get(field), dict) for field in ("binding", "work", "drift")
    )
    if not is_ledger and not is_packet:
        return ""
    named = recorded if is_ledger and recorded else str(evidence.parent / "preflight.json")
    return (
        f"--evidence must name this run's preflight evidence; {evidence.name} is the "
        f"{'gate ledger' if is_ledger else 'continuation packet'} beside it. Pass "
        f"{named}, or omit --evidence and let the hook resolve the run bound to this "
        "runtime session"
    )


def _lifecycle_output_error(args: argparse.Namespace) -> str:
    """Reject a diagnostic result path before a costly lifecycle hook runs."""

    if not args.output:
        return ""
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=args.output.parent,
            prefix=".moru-output-probe-",
        ):
            pass
    except OSError as error:
        return (
            f"--output parent is not writable ({type(error).__name__}); "
            "omit --output, choose a writable result location, or relaunch with "
            "the current project as the writable primary workspace"
        )
    return ""


def _run_cancel_hook(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> int:
    """Route the two ways a run can be settled without finishing it.

    They are mutually exclusive on purpose. A transfer says another run did the
    work; a no-change close says the work was correctly not done. Accepting both
    at once would let a caller claim a replacement finished a run that also
    changed nothing, which is two different stories about one run.
    """

    abandon = (args.abandon_reason or "").strip()
    if sum(map(bool, (args.replacement_evidence, args.no_change_evidence, abandon))) != 1:
        parser.error(
            "cancel requires exactly one of --replacement-evidence, when a "
            "completed run in another checkout of this repository replaced this "
            "one, --no-change-evidence, when this run correctly produced no diff, "
            "or --abandon-reason, when the run is being stopped without completion"
        )
    unresolved = _bind_cancelled_run_evidence(args)
    if unresolved:
        return finish_with_result(
            "cancel", False, [unresolved], args.output, {}, args.repair_cycle,
            invocation_error=True,
        )
    # A transfer is admitted only once the replacement completed, so this run's
    # work is done even when the replacement began as separate work.
    transferred = bool(args.replacement_evidence)
    status = abandon_run(args) if abandon else (
        cancel_transferred_run(args) if transferred else cancel_no_change_run(args)
    )
    if status == 0:
        settle_work_card(args.project, args.evidence, "done" if transferred else "cancelled")
    return status


def _bind_cancelled_run_evidence(args: argparse.Namespace) -> str:
    """Name the run this cancellation settles, or say why it cannot be found.

    A cancellation is most often needed exactly when the run is no longer
    active -- parked at `reconcile_required` by a refused resume, or left
    `interrupted` by a turn boundary -- and those states are outside the active
    binding every other hook resolves through. `args.evidence` was then `None`
    all the way into the registry, where the first thing done to it is
    `.resolve()`: the hook that exists to settle a stranded run crashed with a
    traceback on the stranded run. Resolving the settleable states here keeps
    the omission an ordinary message, and keeps the path the registry receives
    a real one.
    """

    if args.evidence:
        return ""
    session = runtime_session()
    if not session:
        return (
            "cancel needs the run's evidence path: no runtime session is set, so "
            "the run cannot be resolved. Pass --evidence <run>/preflight.json"
        )
    from agent_run_registry import TRANSFER_CANCELLABLE_RUN_STATES
    from agent_runtime_session import resolve_runtime_evidence

    resolved = resolve_runtime_evidence(
        args.project, session, TRANSFER_CANCELLABLE_RUN_STATES
    )
    if resolved is None:
        return (
            "cancel found no single settleable run bound to this runtime session "
            "in this project. Pass --evidence <run>/preflight.json for the exact "
            "run to settle"
        )
    args.evidence = resolved
    return ""


def _run_checkpoint_hook(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> int:
    # `--work-shape` writes no checkpoint; it answers what one must contain, so
    # the start hook can name it instead of reprinting it every session.
    if getattr(args, "work_template", False) and any((
        args.checkpoint_kind, args.work_stdin, args.work_file, getattr(args, "work_json", None), args.work_shape, args.mutation_kind,
        args.mutation_path, args.phase, args.last_completed,
    )):
        parser.error("--work-template cannot be combined with checkpoint inputs")
    if args.work_shape and (args.work_file is not None or getattr(args, "work_json", None) is not None):
        parser.error("--work-shape cannot be combined with --work-file or --work-json")
    if not args.checkpoint_kind and not (
        getattr(args, "work_shape", False) or getattr(args, "work_template", False)
    ):
        parser.error("checkpoint requires --checkpoint-kind")
    if args.mutation_kind and args.checkpoint_kind != "pre_mutation":
        parser.error("--mutation-kind is only valid for pre_mutation")
    return checkpoint_hook(args)


def _run_repair_verify_hook(args: argparse.Namespace) -> int:
    repair_evidence_path = preflight_evidence_path(args)
    try:
        repair_preflight = json.loads(repair_evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        repair_preflight = {}
    from agent_repair_verification import create_repair_receipt

    result = create_repair_receipt(
        project=args.project,
        rules=args.rules,
        evidence_path=repair_evidence_path,
        preflight=repair_preflight,
        target=args.repair_target,
        checkpoint=args.resume_checkpoint,
        verification_kind=args.repair_verification_kind,
        test_selector=args.repair_test_selector,
        output_path=args.repair_receipt_output,
    )
    success = bool(result.get("created")) and result.get("status") == "SUCCESS"
    details = [
        f"repair receipt: {result.get('receipt_path', 'not_created')}",
        f"verification status: {result.get('status', result.get('reason', 'unknown'))}",
    ]
    if result.get("diagnostic"):
        details.append(str(result["diagnostic"]))
    if success:
        doc_receipt = result.get("documentation_receipt") or {}
        if doc_receipt.get("recorded"):
            details.append(f"documentation drift receipt recorded: {doc_receipt['target']}")
        # A verified repair is the only thing that retires a lesson. Without
        # this the inbox was write-only, so a signature kept counting up
        # (89 at the worst) with no way to ever record that it was fixed.
        promotion = promote_lessons_for_repair(
            str(repair_preflight.get("agent_run_id") or ""),
            str(result.get("receipt_id") or ""),
        )
        result["lesson_promotion"] = promotion
        promoted = promotion.get("promoted") or []
        if promoted:
            details.append(f"lessons promoted by this repair: {', '.join(promoted)}")
    return finish_with_result(
        "repair-verify",
        success,
        details,
        args.output,
        {"repair_verification": result},
        0,
    )


def _apply_repair_cycle_context(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    # Must run after _apply_worker_evidence_boundary: that call is what
    # points args.evidence at a worker's launcher-issued isolated
    # evidence path. Resolving preflight_evidence_path(args) any earlier
    # would silently read/write the parent's preflight.json instead of
    # the worker's, so checkpoint_has_recorded_failure would always miss
    # and every worker repair-cycle claim would be rejected.
    repair_evidence_path = preflight_evidence_path(args)
    try:
        repair_preflight = json.loads(repair_evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        repair_preflight = {}
    repair_failures = repair_context_failures(
        args.repair_target,
        args.repair_evidence,
        args.resume_checkpoint,
        route=repair_preflight.get("route") or {},
        evidence_path=repair_evidence_path,
        preflight=repair_preflight,
        project=args.project,
        rules=args.rules,
    )
    if repair_failures:
        parser.error(
            "--repair-cycle 1 requires verified repair context: "
            + "; ".join(repair_failures)
        )
    repair_signature = checkpoint_failure_signature(
        route=repair_preflight.get("route") or {},
        evidence_path=repair_evidence_path,
        checkpoint=args.resume_checkpoint,
    )

    def release_failed_repair_invocation() -> None:
        release_repair_attempt(
            evidence_path=repair_evidence_path,
            preflight=repair_preflight,
            checkpoint=args.resume_checkpoint,
            failure_signature=repair_signature,
        )

    # Hook-specific CLI validation runs before the repair context is claimed.
    # Downstream pre-write validation can still reject an invocation after the
    # claim, so every such hook needs the same rollback that review already
    # used; otherwise the only repair cycle becomes unavailable.
    args.repair_invocation_rollback = release_failed_repair_invocation


def _fingerprint_hook(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Print the current request's fingerprint and an envelope skeleton.

    A work route needs an intent envelope carrying the exact request
    fingerprint, but before the first start the Claude gate only allows this
    runtime's own hooks -- generic interpreters that could compute the hash are
    denied. This helper is that sanctioned bootstrap: it reads nothing and
    writes no state, so it stays callable before any lifecycle exists.
    """

    if args.output is not None:
        parser.error("fingerprint is stdout-only; --output is not supported")
    if not args.request:
        parser.error("fingerprint requires --request with the exact current user request")
    fingerprint = request_fingerprint(request_intake_from_args(args))
    effect = route_minimum_effect(args.command)
    skeleton = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "request_fingerprint": fingerprint,
        "runtime_session_id": runtime_session().get("session_id", ""),
        "mode": "work",
        "intent": "<safe_lowercase_slug>",
        "target_summary": "<one bounded line naming the work target>",
        "requested_effects": [effect],
        "ambiguity": "resolved",
    }
    approval_skeleton = None
    if EFFECT_RANK[effect] >= EFFECT_RANK[APPROVAL_REQUIRED_FROM]:
        approval_skeleton = {
            "request_fingerprint": fingerprint,
            "target_summary": "<same bounded target line as the envelope>",
            "effect": effect,
            "command": args.command,
        }
    details = [
        f"request fingerprint: {fingerprint}",
        "binding covers --request, --continuation-scope, --request-classified, "
        "and --classification-evidence exactly as passed here; pass identical "
        "values to start or the envelope will describe a different request",
        "envelope skeleton (fill intent, target_summary, and the session id before use): "
        + json.dumps(skeleton, ensure_ascii=False),
    ]
    if approval_skeleton is not None:
        details.append(
            "approval skeleton (use only when the current request authorizes this effect): "
            + json.dumps(approval_skeleton, ensure_ascii=False)
        )
    return finish_with_result(
        "fingerprint",
        True,
        details,
        args.output,
        {
            "request_fingerprint": fingerprint,
            "envelope_skeleton": skeleton,
            "approval_skeleton": approval_skeleton,
        },
        args.repair_cycle,
    )


# Route names agents reach for that are not routes. Each was refused as
# "unknown route" in a week of transcripts and retried with the name below;
# only these exact words are mapped, so a typo is still named and refused.
START_ROUTE_NAME_ALIASES = {
    "implement": "build",
    "implementation": "build",
    "develop": "build",
    "work": "task",
    "debug": "bugfix",
    "fix": "bugfix",
    "git commit": "commit",
    "write": "writing",
    "prose": "writing",
    "article": "writing",
    "blog": "writing",
    "new": "build",
    "create": "build",
}


def _bind_recorded_prompt_quotes(args, sources):
    """Persist only caller-supplied citations matched to recorded session text."""
    from workflow_decision_attribution import parse_decision_source_entry
    quotes = []
    summary = str(getattr(args, "request", "") or "")
    for raw in sources:
        entry, error = parse_decision_source_entry(raw)
        if not error and entry["kind"] == "request" and entry["value"] not in summary:
            quotes.append(entry["value"])
    if not quotes:
        return "--request"
    from agent_runtime_session import detect_runtime
    from claude_pretool_auto_start import current_request
    recorded = current_request(detect_runtime()[1])
    verified = [quote for quote in quotes if quote in recorded]
    if verified:
        args.request = "\n".join([summary, *verified])
        args.start_notes = [*getattr(args, "start_notes", []),
                            "request citations matched the session's recorded prompt text"]
    return "--request and the session's recorded prompt text" if recorded else "--request; recorded prompt unavailable"


def _evaluate_compact_start_attribution(
    args: argparse.Namespace,
    intent: str,
    target: str,
) -> tuple[dict[str, Any], bool, str, str, list[str]]:
    from agent_input_normalizer import normalize_decision_source_alias
    raw_sources = []
    for raw_src in list(getattr(args, "decision_source", []) or []):
        norm_src, src_note = normalize_decision_source_alias(raw_src)
        raw_sources.append(norm_src)
        if src_note:
            args.start_notes = [*getattr(args, "start_notes", []), src_note]
    compared = _bind_recorded_prompt_quotes(args, raw_sources)
    raw_open_choices = list(getattr(args, "open_choice", []) or [])
    declared_ambiguity = str(getattr(args, "ambiguity", "") or "").strip()
    has_attribution = bool(raw_sources or raw_open_choices or declared_ambiguity)
    attribution = evaluate_decision_attribution(
        project=getattr(args, "project", None) or ROOT,
        request_text=str(getattr(args, "request", "") or ""),
        continuation_scope=str(getattr(args, "continuation_scope", "") or ""),
        raw_sources=raw_sources,
        raw_open_choices=raw_open_choices,
        declared_ambiguity=declared_ambiguity,
    )
    problems = [f"{problem} (compared {compared})" if "substring of --request" in problem else problem
                for problem in attribution["problems"]]
    if attribution["ambiguity"] == "blocking":
        if args.command not in ("triage", "ambiguity"):
            problems.append(
                format_open_choice_grill_me_refusal(args.command, attribution["open_choices"])
            )
        else:
            note_items = attribution["open_choices"] or ["blocking ambiguity declared"]
            args.start_notes = [
                *getattr(args, "start_notes", []),
                f"open choices recorded for Grill-Me alignment: {'; '.join(note_items)}",
            ]
    if args.command in ("triage", "ambiguity") and has_attribution and not (intent and target):
        intent = intent or f"resolve_{args.command}_choices"
        fallback_target = (
            attribution["open_choices"][0]
            if attribution["open_choices"]
            else f"{args.command} request alignment"
        )
        args.target_summary = target or fallback_target
        target = _bounded_target_summary(args)
    return attribution, has_attribution, intent, target, problems


def _native_compact_start_effects(
    command: str, requested: str, approved: str, raw_target: str,
) -> dict[str, Any] | None:
    if (requested and requested not in EFFECT_RANK) or (approved and approved not in EFFECT_RANK):
        return None
    reply = NativeProbe.request("--completion-probe", "hook-compact-start-effects", {
        "command": command,
        "requested_effect": requested,
        "approved_effect": approved,
        "raw_target_summary": raw_target,
    })
    keys = {
        "target_summary", "shortened", "target_chars", "route_minimum_effect",
        "normalized_approved", "requested_effect", "effective_effect", "problem",
    }
    if not isinstance(reply, dict) or set(reply) != keys:
        return None
    route_floor = route_minimum_effect(command)
    norm_app = "" if (approved and EFFECT_RANK[approved] < EFFECT_RANK[APPROVAL_REQUIRED_FROM]) else approved
    exp_req = requested or route_floor
    if not requested and norm_app and EFFECT_RANK[norm_app] > EFFECT_RANK[exp_req]:
        exp_req = norm_app
    exp_eff = max((exp_req, route_floor), key=EFFECT_RANK.__getitem__)
    must_fail = (
        EFFECT_RANK[exp_eff] >= EFFECT_RANK[APPROVAL_REQUIRED_FROM]
        and (not norm_app or EFFECT_RANK[norm_app] < EFFECT_RANK[exp_eff])
    )
    if (
        type(reply["target_summary"]) is str
        and type(reply["shortened"]) is bool
        and type(reply["target_chars"]) is int
        and reply["target_chars"] == len(reply["target_summary"])
        and reply["route_minimum_effect"] == route_floor
        and reply["normalized_approved"] == norm_app
        and reply["requested_effect"] == exp_req
        and reply["effective_effect"] == exp_eff
        and type(reply["problem"]) is str
        and (not must_fail or bool(reply["problem"]))
    ):
        return reply
    return None


def _materialize_compact_start_authority(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    """Bind typed start metadata without a fingerprint/JSON round trip.

    The runtime still chooses the route, intent, target, and any approval
    ceiling from the conversation. Moru derives only deterministic values it
    already owns: the request fingerprint, current session id, route effect
    floor, envelope shape, and approval binding. Natural-language text never
    selects a route or grants an effect here.

    Every input problem is reported at once. Each of these refusals ends a
    `start` call, and answering them one at a time is how a single task spent
    four calls in forty-five seconds: a missing effect flag, then a malformed
    slug, then the next thing.
    """

    args.command = START_ROUTE_NAME_ALIASES.get(args.command, args.command)
    from agent_input_normalizer import coerce_safe_intent_slug
    coerced_intent, intent_note = coerce_safe_intent_slug(getattr(args, "intent", ""))
    if intent_note:
        args.start_notes = [*getattr(args, "start_notes", []), intent_note]
    intent = normalize_intent_slug(coerced_intent)
    raw_target = str(getattr(args, "target_summary", "") or "")
    requested = str(getattr(args, "requested_effect", "") or "").strip()
    approved = str(getattr(args, "approved_effect", "") or "").strip()
    native_effects = _native_compact_start_effects(args.command, requested, approved, raw_target)
    if native_effects is not None:
        target = native_effects["target_summary"]
        if native_effects["shortened"]:
            args.start_notes = [
                *getattr(args, "start_notes", []),
                f"target summary shortened to {native_effects['target_chars']} characters: {target}",
            ]
        args.target_summary = target
        if approved and not native_effects["normalized_approved"]:
            approved = ""
            args.approved_effect = None
    else:
        target = _bounded_target_summary(args)
        if approved in EFFECT_RANK and EFFECT_RANK[approved] < EFFECT_RANK[APPROVAL_REQUIRED_FROM]:
            # Nothing below `git_write` consults an approval record, so this one
            # authorizes nothing and is simply not recorded. Refusing it ended
            # eight starts in a week over a flag that could not change the result.
            approved = ""
            args.approved_effect = None
    prohibited = list(getattr(args, "prohibited_effect", []) or [])
    attribution, has_attribution, intent, target, problems = (
        _evaluate_compact_start_attribution(args, intent, target)
    )
    compact = bool(intent or target or requested or approved or prohibited or has_attribution)
    if not compact:
        _canonicalize_publication_start(parser, args)
        return
    if args.intent_envelope or args.approval_record:
        parser.error(
            "compact start authority cannot be combined with --intent-envelope or "
            "--approval-record"
        )
    # A route missing from the catalog has no declared effect floor, so below it
    # would surface only as a demand for external_write approval. Without compact
    # authority the preflight parser already names the invalid choice.
    if args.command not in COMMANDS and canonical_route_command(args.command) == args.command:
        parser.error(
            f"unknown route `{args.command}`; no approval changes this. "
            f"Choose one of: {', '.join(sorted(COMMANDS))}"
        )
    if not intent or not target:
        if not (attribution["ambiguity"] == "blocking" and args.command not in ("triage", "ambiguity")):
            problems.append("compact start authority requires --intent and --target-summary")
    elif intent_slug_failure(intent):
        problems.append(f"--intent `{intent}` {intent_slug_failure(intent)}")
    args.intent = intent

    active_session_id = str(runtime_session().get("session_id") or "")
    supplied_session_id = str(getattr(args, "runtime_session_id", "") or "")
    if active_session_id and supplied_session_id and active_session_id != supplied_session_id:
        problems.append("--runtime-session-id does not match the current runtime session")
    session_id = active_session_id or supplied_session_id
    if not session_id:
        problems.append(
            "compact start authority requires a runtime session binding; the active "
            "runtime did not expose one; supply --runtime and --runtime-session-id "
            "with the executing child's own session ID"
        )

    if native_effects is not None:
        requested_effect = native_effects["requested_effect"]
        effective_effect = native_effects["effective_effect"]
        if native_effects["problem"]:
            problems.append(native_effects["problem"])
    else:
        route_effect = route_minimum_effect(args.command)
        requested_effect = requested or route_effect
        if not requested and approved and EFFECT_RANK[approved] > EFFECT_RANK[requested_effect]:
            requested_effect = approved
        effective_effect = max((requested_effect, route_effect), key=EFFECT_RANK.__getitem__)
        if EFFECT_RANK[effective_effect] >= EFFECT_RANK[APPROVAL_REQUIRED_FROM]:
            if not approved:
                problems.append(
                    f"compact `{args.command}` start reaches `{effective_effect}`; pass "
                    "--approved-effect only when the current request authorizes that ceiling"
                )
            elif EFFECT_RANK[approved] < EFFECT_RANK[effective_effect]:
                problems.append(f"--approved-effect {approved} is below the effective {effective_effect} ceiling")
        elif approved:
            problems.append(
                f"--approved-effect {approved} is unnecessary: an approval record is "
                f"required only from `{APPROVAL_REQUIRED_FROM}` up"
            )
    if problems:
        _learn_start_block(_start_problem_code(problems[0]))
        parser.error("; ".join(problems))

    fingerprint = request_fingerprint(request_intake_from_args(args))
    envelope_json, approval_json = build_compact_envelope_and_approval(
        command=args.command,
        fingerprint=fingerprint,
        session_id=session_id,
        intent=intent,
        target=target,
        requested_effect=requested_effect,
        approved=approved,
        prohibited=prohibited,
        attribution=attribution,
        schema_version=ENVELOPE_SCHEMA_VERSION,
    )
    args.intent_envelope = envelope_json
    args.runtime_session_id = session_id
    if approval_json:
        args.approval_record = approval_json
    _canonicalize_publication_start(parser, args)


def _bounded_target_summary(args: argparse.Namespace) -> str:
    """The target line folded to one line and cut to the envelope's limit.

    The summary is a label for the work card and envelope, not a contract the
    caller's exact wording has to survive. Refusing an over-long one ended 45
    starts in a week, each retried with a shorter line saying the same thing.
    The cut is reported in the start output so the caller sees what was kept.
    """

    raw = str(getattr(args, "target_summary", "") or "")
    target = " ".join(raw.split())
    if len(target) > MAX_TARGET_SUMMARY_CHARS:
        cut = target[: MAX_TARGET_SUMMARY_CHARS - 1]
        if " " in cut[MAX_TARGET_SUMMARY_CHARS // 2:]:
            cut = cut.rsplit(" ", 1)[0]
        target = cut.rstrip(" ,;:-") + "…"
    if target != raw.strip():
        args.start_notes = [
            *getattr(args, "start_notes", []),
            f"target summary shortened to {len(target)} characters: {target}",
        ]
    args.target_summary = target
    return target


def _start_problem_code(problem: str) -> str:
    """Map a compact-start refusal to its fixed lesson slug, never its text."""
    if "unresolved open choice" in problem:
        return "start_open_choice_grill_me_required"
    if problem.startswith(("--decision-source", "--open-choice", "--ambiguity")):
        return "start_decision_source_invalid"
    if problem.startswith("--intent"):
        return "start_intent_slug_invalid"
    if "effect" in problem:
        return "start_effect_approval_mismatch"
    if "session" in problem:
        return "start_session_unbound"
    return "start_arguments_invalid"


def _canonicalize_publication_start(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    """Fold PR shorthand into commit after preserving its external-write floor.

    The approval is rebound only from the exact alias being normalized. Other
    route bindings stay untouched and fail normally, so this cannot repair or
    widen an unrelated approval record.
    """

    original = str(args.command)
    canonical = canonical_route_command(original)
    if canonical == original:
        return
    envelope = read_intent_envelope(getattr(args, "intent_envelope", ""))
    effects = envelope.get("requested_effects", []) if isinstance(envelope, dict) else []
    if not any(
        isinstance(effect, str)
        and effect in EFFECT_RANK
        and EFFECT_RANK[effect] >= EFFECT_RANK["external_write"]
        for effect in effects
    ):
        parser.error(
            f"publication alias `{original}` requires an `external_write` request; "
            "use compact start with --approved-effect external_write or bind an "
            "equivalent compatibility envelope"
        )
    approval = read_approval_record(getattr(args, "approval_record", ""))
    if isinstance(approval, dict) and approval.get("command") == original:
        approval = dict(approval)
        approval["command"] = canonical
        args.approval_record = json.dumps(
            approval,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    args.command = canonical


def _validate_hook_arguments_before_repair(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    """Reject hook-specific CLI errors before a repair attempt is claimed."""

    raw_review_paths = list(getattr(args, "review_path", []) or [])
    review_scope = str(getattr(args, "review_scope", "working-tree") or "working-tree")
    has_base = bool(str(getattr(args, "review_base", "") or "").strip())
    has_head = bool(str(getattr(args, "review_head", "") or "").strip())
    commit_ready = bool(getattr(args, "commit_ready", False))
    has_continue = bool(getattr(args, "continue_from", ""))
    has_reuse = bool(getattr(args, "reuse_inputs", ""))
    req_classified = bool(getattr(args, "request_classified", False))
    has_ev = bool(getattr(args, "classification_evidence", ""))
    has_req = bool(getattr(args, "request", ""))
    has_gate = bool(getattr(args, "gate_name", ""))
    clean_paths = [p.strip() for p in raw_review_paths if p.strip()]
    exp_scope = (
        "pathspec"
        if (
            args.hook == "review"
            and not commit_ready
            and not has_continue
            and not has_reuse
            and clean_paths
            and review_scope == "working-tree"
        )
        else review_scope
    )
    must_fail = (
        (commit_ready and args.hook != "start")
        or (args.hook != "start" and (has_continue or has_reuse))
        or (args.hook == "start" and ((req_classified and not has_ev) or not has_req))
        or (
            args.hook == "review"
            and (
                (exp_scope in REVIEW_SCOPES_NEEDING_PATH and not clean_paths)
                or (exp_scope == REVIEW_RANGE_SCOPE and (bool(clean_paths) or not (has_base and has_head)))
                or (exp_scope != REVIEW_RANGE_SCOPE and (has_base or has_head))
            )
        )
        or (args.hook == "gate" and not has_gate)
    )
    reply = NativeProbe.request("--completion-probe", "hook-validate-args", {
        "hook": str(args.hook), "commit_ready": commit_ready,
        "has_continue_from": has_continue, "has_reuse_inputs": has_reuse,
        "request_classified": req_classified, "has_classification_evidence": has_ev,
        "has_request": has_req, "review_scope": review_scope,
        "review_paths": raw_review_paths, "has_review_base": has_base,
        "has_review_head": has_head, "has_gate_name": has_gate,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error", "review_scope", "review_paths"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
        and reply["review_scope"] == exp_scope
        and reply["review_paths"] == clean_paths
    ):
        if args.hook == "review":
            args.review_path = reply["review_paths"]
            args.review_scope = reply["review_scope"]
        if not reply["ok"]:
            parser.error(reply["error"])
        if args.hook == "start":
            _materialize_compact_start_authority(parser, args)
        return
    if commit_ready and args.hook != "start":
        parser.error("--commit-ready is supported only by start --command commit")
    if args.hook != "start" and (has_continue or has_reuse):
        parser.error("work continuation arguments are supported only by start")
    if args.hook == "start":
        if req_classified and not has_ev:
            parser.error("start --request-classified requires --classification-evidence")
        if not has_req:
            parser.error(
                "start requires --request with the real current request; only a delegated "
                "worker with a matching parent capsule may additionally use "
                "--request-classified"
            )
        _materialize_compact_start_authority(parser, args)
        return
    if args.hook == "review":
        args.review_path = clean_paths
        args.review_scope = exp_scope
        if args.review_scope in REVIEW_SCOPES_NEEDING_PATH and not args.review_path:
            parser.error(
                f"review --review-scope {args.review_scope} requires at least one --review-path"
            )
        if args.review_scope == REVIEW_RANGE_SCOPE:
            if args.review_path:
                parser.error("review --review-scope commit-range does not accept --review-path")
            if not has_base or not has_head:
                parser.error(
                    "review --review-scope commit-range requires --review-base and --review-head"
                )
        elif has_base or has_head:
            parser.error(
                "review --review-base and --review-head require --review-scope commit-range"
            )
        return
    if args.hook == "gate" and not has_gate:
        parser.error("gate requires --gate-name")



def _name_timing_sink(args: argparse.Namespace) -> None:
    """Point this process's stage durations at the run it is working in.

    Only the hook CLI names a sink, and only after the worker boundary has
    redirected the evidence path, so a worker's numbers land in the worker's
    run. `resume` is excluded because it promises to leave the registry
    byte-identical and resolving evidence would adopt a path it only reads.
    """

    if args.hook in ("resume", "fingerprint"):
        return
    try:
        with cli_runtime_session_scope(
            getattr(args, "runtime_session_id", "") if args.hook != "start" else "",
            getattr(args, "runtime", "") if args.hook != "start" else "",
        ):
            sink_dir = preflight_evidence_path(args).resolve().parent
            if not any(part in (".moru", ".tao") for part in sink_dir.parts):
                from support.global_state import STATE_HOME_ENV, UNDER_TEST_ENV, global_state_dir

                # A test's temporary evidence must not land in the user's real timings.
                if os.environ.get(UNDER_TEST_ENV) and not os.environ.get(STATE_HOME_ENV):
                    return
                sink_dir = global_state_dir()
            set_timing_sink(sink_dir / "timings.jsonl")
    except (OSError, RuntimeError, TypeError, ValueError):
        return

def main() -> int:
    if sys.argv[1:] == ["--version"]:
        from agent_finish_evidence import core_version
        print(core_version())
        return 0
    begin_hook()
    parser = build_parser()
    args = _parse_args(parser)
    from agent_lookup_start import lookup_start

    lookup_result = lookup_start(args)
    if lookup_result is not None:
        return lookup_result
    if args.hook == "fingerprint":
        # Answered entirely from the arguments: no evidence path, no worker
        # boundary, and no heartbeat -- a registry write here would turn the
        # pre-lifecycle helper into the mutation it exists to precede.
        return _fingerprint_hook(parser, args)
    if (
        args.hook == "start"
        and args.output
        and not args.evidence
        and args.output.name == "preflight.json"
    ):
        parser.error(
            "start --output stores the hook result, not preflight evidence; "
            "pass the preflight path with --evidence and use a distinct "
            "--output path such as start.json"
        )
    lifecycle_evidence_error = _lifecycle_evidence_error(args)
    if lifecycle_evidence_error:
        parser.error(lifecycle_evidence_error)
    lifecycle_output_error = _lifecycle_output_error(args)
    if lifecycle_output_error:
        parser.error(lifecycle_output_error)
    worker_error = _apply_worker_evidence_boundary(args)
    if worker_error:
        print_status(args.hook, False, [worker_error])
        return 2
    _name_timing_sink(args)
    try:
        code = _dispatch_hook(parser, args)
    except SystemExit:
        # An argparse refusal is not a hook result, and recording one would
        # put a usage error in the run's durations.
        raise
    if not (code and args.hook == "start" and not preflight_evidence_path(args).is_file()):
        append_recorded_stages(args.hook, "SUCCESS" if code == 0 else "FAIL")
    return code


def _dispatch_hook(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run the selected hook. Split from `main` so one invocation records once.

    The durations used to be appended by the shared result writer, which any
    caller of a hook function reached -- including a test process that had
    already resolved a live run. One invocation now names the sink, runs, and
    writes the line, so nothing else in the process can.
    """

    if args.hook == "resume":
        _validate_hook_arguments_before_repair(parser, args)
        if args.references_mode:
            if args.list_mode or args.last_mode or not args.resume_run_id:
                parser.error("resume --references requires --run-id and cannot claim or list runs")
            if args.runtime or args.runtime_session_id:
                parser.error("resume --references cannot bind a runtime session")
            return resume_hook(args)
        if args.check_files:
            parser.error("--check-files requires resume --references")
        if args.resume_run_id and not args.list_mode:
            # Naming the run is the claim: --run-id only ever selects what
            # --last claims, so refusing it for a missing --last cost a retry.
            args.last_mode = True
        if args.list_mode == args.last_mode:
            parser.error("resume requires exactly one of --list or --last")
        if args.list_mode and args.resume_run_id:
            # Listing reports every unfinished run, so a silently ignored
            # --run-id would read as a filter that had been applied.
            parser.error("resume --run-id selects what --last claims; it does not filter --list")
        return resume_hook(args)
    with cli_runtime_session_scope(
        getattr(args, "runtime_session_id", ""),
        getattr(args, "runtime", ""),
    ):
        _validate_hook_arguments_before_repair(parser, args)
        # Must follow _apply_worker_evidence_boundary so a worker refreshes its own
        # run, and must skip `start`: start refreshes nothing it is about to sweep,
        # or it would revive the very record whose evidence path it needs to claim.
        # `resume` is skipped for the opposite reason: a heartbeat is a registry
        # write, and `resume --list` promises to leave the registry byte-identical.
        if args.hook != "start" and not (args.hook == "cancel" and args.abandon_reason):
            _refresh_run_heartbeat(args)
        if args.hook == "cancel":
            return _run_cancel_hook(parser, args)
        if args.hook == "checkpoint":
            return _run_checkpoint_hook(parser, args)
        if args.hook == "repair-verify":
            return _run_repair_verify_hook(args)
        if args.repair_cycle:
            _apply_repair_cycle_context(parser, args)
        if args.hook == "start":
            if getattr(args, "commit_ready", False):
                from agent_commit_ready import prepare_commit
                return prepare_commit(args, start_hook, lambda step: _dispatch_hook(parser, step))
            return start_hook(args)
        # Review and finish re-read the same worktree state many times; one scope
        # per invocation lets those reads share answers. Each hook drops worktree
        # answers after the checks it runs, so its post-check reads stay fresh.
        with git_read_scope(enabled=args.hook in ("review", "finish")):
            return _dispatch_lifecycle_hook(args)


def _dispatch_lifecycle_hook(args: argparse.Namespace) -> int:
    if args.hook in _PAUSED_RUN_RESUMING_HOOKS and not getattr(args, "gate_template", False):
        _resume_paused_session_run(args)
    checkpointed = _checkpointed_hook(args)
    if checkpointed is not None:
        return checkpointed
    if args.hook == "handoff":
        from agent_handoff_hook import handoff_hook

        return handoff_hook(args)
    if args.hook in ("skill-feedback", "skill-draft", "skill-curate", "skill-review", "skill-maintenance"):
        from agent_skill_hooks import (
            skill_curate_hook,
            skill_draft_hook,
            skill_feedback_hook,
            skill_maintenance_hook,
            skill_review_hook,
        )
        skill_handlers = {
            "skill-feedback": skill_feedback_hook,
            "skill-draft": skill_draft_hook,
            "skill-curate": skill_curate_hook,
            "skill-review": skill_review_hook,
            "skill-maintenance": skill_maintenance_hook,
        }
        return skill_handlers[args.hook](args)
    return finish_hook(args)


# Hooks that write the run's ledger. The pretool gate already reclaims a paused
# run before an edit; these reach the ledger through the launcher instead.
_PAUSED_RUN_RESUMING_HOOKS = frozenset({"gate", "gate-batch", "review", "verify", "finish"})


def _resume_paused_session_run(args: argparse.Namespace) -> None:
    """Reclaim this session's run a turn boundary paused, and say so."""

    from agent_paused_run_resume import resume_session_paused_run

    resumed, note = resume_session_paused_run(args.project, args.evidence)
    if resumed is not None:
        args.evidence = resumed
    if note:
        print(f"- {note}", file=sys.stderr)


def _checkpointed_hook(
    args: argparse.Namespace,
) -> int | None:
    """Run a hook whose completion is a continuation lifecycle transition.

    A gate record, a batch of them and a review are the during-work points the
    packet must be refreshed at, so they dispatch together rather than each
    growing its own copy of the same side effect. ``None`` means this was not
    one of them.
    """

    if args.hook == "review":
        from agent_finish_retrospective_default import friction_summary
        print(friction_summary(preflight_evidence_path(args)))
        return checkpoint_after_hook(
            args,
            review_hook(
                args,
                run_command,
                git_status,
                vibeguard_command,
                parse_overall,
                finish_with_result,
                getattr(args, "repair_invocation_rollback", None),
            ),
            "lifecycle",
            phase="reviewing",
        )
    if args.hook == "gate":
        return checkpoint_after_hook(
            args, gate_hook(args), "lifecycle", last_completed=gate_checkpoint_name(args)
        )
    if args.hook == "gate-batch" and getattr(args, "gate_template", False):
        return gate_template_hook(args)
    if args.hook == "gate-batch":
        return checkpoint_after_hook(args, gate_batch_hook(args), "lifecycle")
    if args.hook == "verify":
        from agent_verification_hook import verification_hook
        return checkpoint_after_hook(args, verification_hook(args), "lifecycle")
    return None


def _apply_worker_evidence_boundary(args: argparse.Namespace) -> str:
    parent_ro = os.environ.get("MORU_PARENT_EVIDENCE_READONLY", "")
    expected = os.environ.get("MORU_WORKER_EVIDENCE", "")
    expected_path = Path(expected).expanduser().resolve() if expected else None
    actual_str = str(args.evidence.resolve()) if args.evidence else None
    expected_str = str(expected_path) if expected_path is not None else ""
    must_fail = parent_ro == "1" or (
        bool(expected_str) and actual_str is not None and actual_str != expected_str
    )
    reply = NativeProbe.request("--completion-probe", "hook-worker-boundary", {
        "parent_readonly": parent_ro,
        "expected_evidence": expected_str,
        "actual_evidence": actual_str,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error", "evidence"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
        and (not reply["ok"] or not expected_str or reply["evidence"] == expected_str)
    ):
        if not reply["ok"]:
            return reply["error"]
        if expected_path is not None:
            args.evidence = expected_path
        return ""
    if parent_ro == "1":
        return "reusable worker capsule cannot run lifecycle hooks that write parent evidence"
    if expected_path is None:
        return ""
    if args.evidence and args.evidence.resolve() != expected_path:
        return "worker lifecycle must use the launcher-issued isolated evidence path"
    args.evidence = expected_path
    return ""


if __name__ == "__main__":
    sys.exit(main())
