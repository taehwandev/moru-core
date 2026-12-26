"""Safely settle a source run whose work completed in a linked worktree."""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json
from agent_continuation_mutation_state import no_mutation_evidence
from agent_hook_runtime import finish_with_result
from agent_run_owner import (
    is_recorded_owner,
    owner_death_is_proven,
    owner_is_gone,
    process_owner,
)
from agent_run_registry import TRANSFER_CANCELLABLE_RUN_STATES, cancel_run, registered_run
from agent_run_states import CLAIMING_RUN_STATE
from agent_runtime_session import (
    SETTLED_SUFFIX,
    recorded_session_id,
    record_session_close,
)
from agent_transfer_validate import git, validate_transfer
from support.native_probe_transport import NativeProbe


CANCEL_RECEIPT_NAME = "cancel.json"
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")

TRANSFERRED = "transferred_to_completed_linked_worktree"
NO_CHANGE = "no_change_required"
ABANDONED = "abandoned_without_completion"
# How long a run held by another live process must be idle before a
# no-change close may settle it without that process.
FOREIGN_OWNER_IDLE_SECONDS = 30 * 60

# A transfer names the run that finished the work instead. Nothing finished a
# no-change run, so it names no replacement; what it names instead is the two
# observations that make "nothing changed" checkable rather than asserted.
CANCEL_REASONS = frozenset({TRANSFERRED, NO_CHANGE, ABANDONED})


def _native_validate_receipt(
    cancellation: dict,
    source_run_id: str | None,
    request_fingerprint: str | None,
) -> tuple[bool, str | None]:
    reply = NativeProbe.request(
        "--completion-probe",
        "hook-transfer-cancel-policy",
        {
            "kind": "validate_receipt",
            "cancellation": cancellation,
            "source_run_id": source_run_id,
            "request_fingerprint": request_fingerprint,
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"failure", "needs_timestamp_check"}
        or type(reply["needs_timestamp_check"]) is not bool
        or (reply["failure"] is not None and not isinstance(reply["failure"], str))
    ):
        return False, None
    failure = reply["failure"]
    if reply["needs_timestamp_check"]:
        created_at = cancellation.get("created_at")
        if not isinstance(created_at, str) or not created_at.strip():
            return True, "cancellation receipt created_at must be a timezone-aware timestamp"
        try:
            created = datetime.fromisoformat(created_at)
        except ValueError:
            return True, "cancellation receipt created_at must be a parseable timestamp"
        if created.tzinfo is None or created.utcoffset() is None:
            return True, "cancellation receipt created_at must be timezone-aware"
    if failure is None:
        # Fail closed against forged acceptance of malformed or mismatched receipts.
        if (
            cancellation.get("schema_version") != 1
            or cancellation.get("status") != "cancelled"
            or cancellation.get("reason") not in CANCEL_REASONS
            or (source_run_id is not None and cancellation.get("source_run_id") != source_run_id)
            or (
                request_fingerprint is not None
                and cancellation.get("request_fingerprint") != request_fingerprint
            )
        ):
            return False, None
    return True, failure


def _native_recorded_scope_refusal(changed: int | None) -> tuple[bool, list[str] | None]:
    reply = NativeProbe.request(
        "--completion-probe",
        "hook-transfer-cancel-policy",
        {"kind": "recorded_scope_refusal", "changed": changed},
    )
    if not isinstance(reply, dict) or set(reply) != {"refusal"}:
        return False, None
    refusal = reply["refusal"]
    if refusal is None:
        return (changed == 0), None
    if isinstance(refusal, list) and refusal and all(isinstance(s, str) for s in refusal):
        return True, refusal
    return False, None


def _native_settlement_refusal(
    refusals: list[str],
    state: str,
    is_cancellable_state: bool,
    require_owner: bool,
    owner_is_recorded: bool,
    owner_matches_process: bool,
) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "hook-transfer-cancel-policy",
        {
            "kind": "settlement_refusal",
            "refusals": refusals,
            "state": state,
            "is_cancellable_state": is_cancellable_state,
            "require_owner": require_owner,
            "owner_is_recorded": owner_is_recorded,
            "owner_matches_process": owner_matches_process,
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"refusal"}
        and isinstance(reply["refusal"], str)
        and bool(reply["refusal"])
    ):
        return reply["refusal"]
    return None


def cancellation_receipt_failure(
    cancellation: dict,
    *,
    source_run_id: str | None = None,
    request_fingerprint: str | None = None,
) -> str | None:
    """Return why a transfer-cancellation receipt cannot be trusted."""

    ok, native_failure = _native_validate_receipt(
        cancellation, source_run_id, request_fingerprint
    )
    if ok:
        return native_failure
    if cancellation.get("schema_version") != 1:
        return "cancellation receipt schema_version must be 1"
    if cancellation.get("status") != "cancelled":
        return "cancellation receipt status must be cancelled"
    reason = cancellation.get("reason")
    if reason not in CANCEL_REASONS:
        return (
            "cancellation receipt reason is not a completed linked-worktree "
            "transfer or a proven no-change close"
        )

    required = ["source_run_id"]
    if reason == ABANDONED:
        required.append("operator_reason")
    if reason == TRANSFERRED:
        required.append("replacement_run_id")
    for field in required:
        value = cancellation.get(field)
        if not isinstance(value, str) or not value.strip():
            return f"cancellation receipt {field} must be a non-empty string"
    if reason == NO_CHANGE and cancellation.get("recorded_changed_scope") != 0:
        return (
            "cancellation receipt recorded_changed_scope must be 0 for a "
            "no-change close"
        )

    fingerprint = cancellation.get("request_fingerprint")
    if not isinstance(fingerprint, str) or SHA256_PATTERN.fullmatch(fingerprint) is None:
        return "cancellation receipt request_fingerprint must be a SHA-256 hex digest"

    created_at = cancellation.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        return "cancellation receipt created_at must be a timezone-aware timestamp"
    try:
        created = datetime.fromisoformat(created_at)
    except ValueError:
        return "cancellation receipt created_at must be a parseable timestamp"
    if created.tzinfo is None or created.utcoffset() is None:
        return "cancellation receipt created_at must be timezone-aware"

    signature = cancellation.get("verified_worktree_signature")
    if not isinstance(signature, str) or SHA256_PATTERN.fullmatch(signature) is None:
        return (
            "cancellation receipt verified_worktree_signature must be a SHA-256 hex digest"
        )

    if source_run_id is not None and cancellation["source_run_id"] != source_run_id:
        return "cancellation receipt source_run_id does not match the bound source run"
    if (
        request_fingerprint is not None
        and cancellation["request_fingerprint"] != request_fingerprint
    ):
        return "cancellation receipt request_fingerprint does not match the bound source run"
    return None


def worktree_signature(project: Path) -> str | None:
    """Hash the checkout's Git status, or None when it cannot be read."""

    status = git(project, "status", "--porcelain=v1", "--untracked-files=all")
    if status.returncode != 0:
        return None
    return hashlib.sha256(status.stdout.encode("utf-8")).hexdigest()


def cancellation_worktree_drift(project: Path, cancellation: dict) -> str | None:
    """Report a checkout that no longer matches the cancellation's own record.

    A cancellation cannot be made simultaneous with the filesystem observation
    it rests on, so the pairing is recorded rather than guaranteed. This is the
    reader that makes the record worth writing: without it the signature was
    only a claim.
    """

    receipt_failure = cancellation_receipt_failure(cancellation)
    if receipt_failure is not None:
        return receipt_failure
    recorded = cancellation["verified_worktree_signature"]
    current = worktree_signature(project)
    if current is None:
        return "source checkout Git status could not be verified against the cancellation"
    if current != recorded:
        return "source checkout no longer matches the state the cancellation verified"
    return None


def restore_missing_receipt(args: Any, evidence: Path) -> int | None:
    """Rewrite a receipt the registry already describes, or return None.

    A crash or a full disk between settling the run and writing its receipt
    used to be unrecoverable: the run was terminal, so validation refused to
    run again, and the file explaining why never existed. The registry now
    carries the same record, which makes the file reproducible -- so a rerun
    against an already-cancelled run rewrites it instead of failing. Rewriting
    an identical file is harmless, which is what lets this run first and
    unconditionally.
    """

    run = registered_run(args.project, evidence)
    if run is None or run.get("state") != "cancelled":
        return None
    cancellation = run.get("cancellation")
    if not isinstance(cancellation, dict):
        return None
    receipt_failure = cancellation_receipt_failure(
        cancellation,
        source_run_id=str(run.get("run_id") or ""),
        request_fingerprint=str(run.get("request_fingerprint") or ""),
    )
    if receipt_failure is not None:
        return finish_with_result(
            "cancel",
            False,
            [
                "source run is settled as cancelled",
                receipt_failure,
                "repair the registry cancellation record before restoring its receipt",
            ],
            args.output,
            {"cancellation": cancellation},
            args.repair_cycle,
            invocation_error=True,
        )
    # The recorded signature exists to be checked, and until this read it was
    # written and never compared -- a claim of detectability with no detector.
    # A cancellation vouches for the checkout it saw, and the residual race it
    # cannot rule out is exactly a checkout that changed immediately after; the
    # rerun is where that shows up, so the mismatch is reported rather than
    # papered over by rewriting the receipt.
    drift = cancellation_worktree_drift(args.project, cancellation)
    if drift is not None:
        return finish_with_result(
            "cancel",
            False,
            [
                "source run is settled as cancelled",
                drift,
                "reconcile the checkout against the recorded cancellation before continuing",
            ],
            args.output,
            {"cancellation": cancellation},
            args.repair_cycle,
            invocation_error=True,
        )
    receipt_path = evidence.parent / CANCEL_RECEIPT_NAME
    try:
        atomic_write_json(receipt_path, cancellation)
    except OSError as error:
        return finish_with_result(
            "cancel",
            False,
            [f"cancellation receipt could not be written: {type(error).__name__}"],
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )
    return finish_with_result(
        "cancel",
        True,
        [
            "source run was already settled as cancelled",
            "cancellation receipt restored from the registry record",
        ],
        args.output,
        {"cancellation": cancellation},
        args.repair_cycle,
    )


def cancel_transferred_run(args: Any) -> int:
    """Cancel only after a completed same-request linked-worktree run is proven."""

    evidence = args.evidence
    replacement = args.replacement_evidence
    restored = restore_missing_receipt(args, evidence)
    if restored is not None:
        return restored
    failures, context = validate_transfer(args.project, args.rules, evidence, replacement)
    if failures:
        return finish_with_result(
            "cancel",
            False,
            failures,
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )

    source_run = context["source_run"]
    replacement_run = context["replacement_run"]
    receipt = {
        "schema_version": 1,
        "status": "cancelled",
        "reason": TRANSFERRED,
        "source_run_id": source_run["run_id"],
        "replacement_run_id": replacement_run["run_id"],
        "request_fingerprint": source_run["request_fingerprint"],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    return _settle_cancellation(
        args,
        evidence,
        receipt,
        [
            "source checkout is clean",
            "replacement is a completed linked-worktree run for the same request and session",
            "source run settled as cancelled; existing evidence was preserved",
        ],
    )


def cancel_no_change_run(args: Any) -> int:
    """Settle a run whose outcome is that nothing needed changing.

    An investigation can be finished and correct and still produce no diff --
    the reported defect was a deliberate guard, the measurement did not support
    the change. Until now such a run could not be closed: the review hook
    refuses every scope with "no changed paths", and the transfer cancellation
    above needs a replacement run that finished the work, which is exactly what
    does not exist here. The run was left unfinished, which is its own hazard.

    New packets retain a monotonic mutation count and initial HEAD. No mutation,
    pending entry, changed scope or HEAD movement permits settlement even when
    other sessions keep editing the checkout. Legacy packets without that
    history still require a clean checkout. Ownership is checked in either case.

    The residual limit is stated rather than hidden: a file written outside the
    governed path leaves no record in either place. Preventing that is the
    pretool gate's job, not this one's.
    """

    evidence = args.evidence
    restored = restore_missing_receipt(args, evidence)
    if restored is not None:
        return restored
    run = registered_run(args.project, evidence)
    if run is None:
        return finish_with_result(
            "cancel",
            False,
            ["no registered run is bound to this evidence path"],
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )
    scope_refusal = _recorded_scope_refusal(
        recorded_changed_scope(args.project, str(run.get("run_id") or ""))
    )
    if scope_refusal is not None:
        return finish_with_result(
            "cancel", False, scope_refusal, args.output, {}, args.repair_cycle,
            invocation_error=True,
        )
    untouched = no_mutation_evidence(args.project, str(run["run_id"]))
    if untouched is False:
        return finish_with_result(
            "cancel", False, ["source run recorded a mutation or its initial HEAD changed; "
                              "complete review and finish instead of cancelling"],
            args.output, {}, args.repair_cycle, invocation_error=True,
        )
    idle = foreign_live_owner_is_idle(args.project, evidence, run)
    if idle is False:
        return finish_with_result(
            "cancel",
            False,
            [
                "source run is active in another session: a different live runtime "
                "process holds it and it had activity within the last "
                f"{FOREIGN_OWNER_IDLE_SECONDS // 60} minutes",
                "let that session finish or cancel it, or retry once it has been idle",
            ],
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )
    # A provably dead owner can never finish or cancel the run itself, so
    # requiring it would strand the run for good. It is waived on the same proof
    # as an idle live owner, and the proof is taken again inside the lock.
    owner_dead = foreign_owner_death_is_proven(run)

    def unchanged_no_change_run(current: dict) -> str | None:
        identity_fields = ("owner", "started_at", "resume_generation", "request_fingerprint")
        if any(current.get(field) != run.get(field) for field in identity_fields):
            return "source run was rebound after validation"
        if recorded_changed_scope(args.project, str(current["run_id"])) != 0:
            return "source run recorded changes after validation"
        if untouched is True and no_mutation_evidence(args.project, str(current["run_id"])) is not True:
            return "source run recorded a mutation or HEAD changed after validation"
        if idle is True and foreign_live_owner_is_idle(args.project, evidence, current) is not True:
            return "source run is no longer idle"
        if owner_dead and not foreign_owner_death_is_proven(current):
            return "source run's recorded owner is no longer provably gone"
        return None

    receipt = {
        "schema_version": 1,
        "status": "cancelled",
        "reason": NO_CHANGE,
        "source_run_id": run["run_id"],
        "request_fingerprint": run.get("request_fingerprint") or "",
        "recorded_changed_scope": 0,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    return _settle_cancellation(
        args,
        evidence,
        receipt,
        [
            "source run has no mutation or commit evidence" if untouched else "source checkout is clean",
            "the run's continuation packet records no changed scope",
            "run settled as cancelled with no change; existing evidence was preserved",
        ],
        require_owner=not (idle or owner_dead),
        run_precondition=unchanged_no_change_run,
        allow_dirty=untouched is True,
    )


def abandon_run(args: Any, *, run_precondition=None) -> int:
    """Archive an explicitly abandoned run without claiming its deliverable or gates passed."""
    evidence = args.evidence
    restored = restore_missing_receipt(args, evidence)
    if restored is not None:
        return restored
    run = registered_run(args.project, evidence)
    if run is None:
        return finish_with_result(
            "cancel", False, ["no registered run is bound to this evidence path"],
            args.output, {}, args.repair_cycle, invocation_error=True,
        )

    def unchanged_owner(current: dict) -> str | None:
        if any(current.get(key) != run.get(key) for key in (
            "state", owner_field, "resume_generation", "request_fingerprint", "started_at", "updated_at",
        )):
            return "source run changed after abandonment was requested"
        if owner_dead and not owner_death_is_proven(current.get(owner_field)):
            return "source run's recorded owner is no longer provably gone"
        return run_precondition(current) if run_precondition is not None else None

    owner_field = "claim_owner" if run.get("state") == CLAIMING_RUN_STATE else "owner"
    owner_dead = owner_death_is_proven(run.get(owner_field))
    return _settle_cancellation(
        args, evidence,
        {
            "schema_version": 1, "status": "cancelled", "reason": ABANDONED,
            "operator_reason": args.abandon_reason.strip(), "source_run_id": run["run_id"],
            "request_fingerprint": run.get("request_fingerprint") or "",
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
        ["run abandoned with its existing evidence preserved; no completion was recorded"],
        require_owner=not owner_dead, run_precondition=unchanged_owner,
    )


def _recorded_scope_refusal(changed: int | None) -> list[str] | None:
    """Why the run's own record does not show a no-change run, or None."""

    ok, native_refusal = _native_recorded_scope_refusal(changed)
    if ok:
        return native_refusal
    if changed is None:
        return [
            "this run's continuation packet is missing or unreadable, so nothing "
            "proves it recorded no change (a pruned run directory, or evidence "
            "kept outside a per-run directory, leaves no packet)",
            "complete the review hook and finish, or reclaim the run with the "
            "stale-run maintenance sweep",
        ]
    if changed:
        return [
            f"this run recorded {changed} changed path(s), so it is not a "
            "no-change run",
            "complete the review hook and finish instead of cancelling",
        ]
    return None


def foreign_owner_death_is_proven(run: dict) -> bool:
    """True when another process recorded as owner is proven to have exited."""

    owner = run.get("owner")
    return owner != process_owner() and owner_death_is_proven(owner)


def foreign_live_owner_is_idle(project: Path, evidence: Path, run: dict) -> bool | None:
    """None unless another live process holds the run; then whether it is idle.

    A run owned by this session or unowned keeps the registry's ordinary owner
    handling, and one held by a provably dead owner is settled around by
    `foreign_owner_death_is_proven` instead. Only a live foreign owner whose
    run shows no activity for the idle window may be settled around: before
    that, it may simply not have recorded its changes yet.
    """

    owner = run.get("owner")
    if not is_recorded_owner(owner) or owner == process_owner() or owner_is_gone(owner):
        return None
    stamps: list[float] = []
    try:
        stamps.append(datetime.fromisoformat(str(run.get("updated_at"))).timestamp())
    except (TypeError, ValueError):
        pass
    from agent_continuation_store import continuation_path

    paths = [continuation_path(project, str(run.get("run_id") or ""))]
    try:
        paths.extend(path for path in evidence.parent.iterdir() if path.is_file())
    except OSError:
        pass
    for path in paths:
        try:
            stamps.append(path.stat().st_mtime)
        except OSError:
            continue
    # No readable signal is not proof of inactivity.
    return bool(stamps) and time.time() - max(stamps) >= FOREIGN_OWNER_IDLE_SECONDS


def recorded_changed_scope(project: Path, run_id: str) -> int | None:
    """How many paths this run recorded changing, or None when it cannot tell.

    Start writes an initial packet for every run kept in a per-run directory,
    and the mutation checkpoints add each changed path to it, so an empty
    changed scope is a record that nothing changed. A missing or unreadable
    packet is no record at all -- a pruned run directory looks exactly like
    that -- so it answers None rather than the 0 a real empty scope gives. Even
    Pending mutations also refuse settlement. The mutation ledger/initial HEAD,
    or the legacy clean-checkout precondition, supplies the rest of the proof.
    """

    if not run_id:
        return None
    from agent_continuation_store import continuation_path, read_continuation_packet

    result = read_continuation_packet(project, continuation_path(project, run_id))
    if result["status"] != "ok":
        return None
    work = (result["packet"] or {}).get("work") or {}
    scope = work.get("changed_scope")
    pending = (result["packet"].get("checkpoint") or {}).get("mutation_pending")
    return max(len(scope) if isinstance(scope, list) else 0, int(pending is not None))


def _record_settled_session(project: Path, evidence: Path) -> None:
    """Tell the Claude Stop gate this session's work here was settled.

    That gate blocks a stop when a session edited files in a project and no
    close from the same session vouches for them. It only ever read `finish`'s
    marker, so a run settled here -- proven clean, correctly not finished --
    left the gate armed and it blocked a session that had done exactly what the
    lifecycle asked. The cancellation this follows is the strongest answer the
    gate could want: the transition ran with a clean checkout as its
    precondition.

    Written after the transition, never before: a marker for a cancellation that
    then failed would release the gate over work nothing settled. The residual
    race is the one the receipt's own signature documents -- a tool approved
    before the transition can land after it -- and it is no wider here than for
    `finish`, which vouches on the same terms.
    """

    try:
        preflight = json.loads(evidence.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    record_session_close(project, recorded_session_id(preflight), SETTLED_SUFFIX)


def _settle_cancellation(
    args: Any, evidence: Path, receipt: dict, details: list[str],
    require_owner: bool = True,
    run_precondition=None,
    allow_dirty: bool = False,
) -> int:
    """Take the clean-checkout observation and the transition in one transaction."""

    receipt_path = evidence.parent / CANCEL_RECEIPT_NAME
    # The registry reports only that it refused, so each precondition keeps its
    # own reason here. Without them an owner mismatch was reported as a checkout
    # that stopped being clean, and the rerun it advised could never succeed.
    refusals: list[str] = []

    # The clean-checkout test is only true at the instant it runs, and no
    # placement makes it simultaneous with the write. Running it as a
    # precondition inside the registry lock is what keeps the check and the
    # settlement in one transaction; the observation it made is recorded on the
    # receipt so a later reader can compare it against the checkout instead of
    # taking the cancellation's word for it.
    def source_checkout_is_still_clean() -> str | None:
        status = git(args.project, "status", "--porcelain=v1", "--untracked-files=all")
        if status.returncode != 0:
            refusals.append("source checkout Git status could not be verified")
            return refusals[-1]
        if status.stdout.strip() and not allow_dirty:
            refusals.append(
                "source checkout stopped being clean before the cancellation "
                "transition: Git reports tracked or untracked changes; clean it "
                "and rerun the cancellation"
            )
            return refusals[-1]
        receipt["verified_worktree_signature"] = hashlib.sha256(
            status.stdout.encode("utf-8")
        ).hexdigest()
        return None

    def run_is_unchanged(current: dict) -> str | None:
        reason = run_precondition(current)
        if reason is not None:
            refusals.append(reason)
        return reason

    # Only a no-change close waives ownership, for a run whose live foreign
    # owner has gone idle or whose recorded owner is provably dead; its proof is
    # the in-lock clean checkout plus the empty recorded scope.
    transitioned = cancel_run(
        args.project,
        evidence,
        run_id=str(receipt["source_run_id"]),
        precondition=source_checkout_is_still_clean,
        cancellation=receipt,
        require_owner=require_owner,
        **({"run_precondition": run_is_unchanged} if run_precondition is not None else {}),
    )
    if transitioned is None:
        current = registered_run(args.project, evidence) or {}
        state = str(current.get("state") or "")
        owner = current.get("owner")
        native_refusal = _native_settlement_refusal(
            refusals,
            state,
            state in TRANSFER_CANCELLABLE_RUN_STATES,
            require_owner,
            is_recorded_owner(owner),
            owner == process_owner(),
        )
        if native_refusal is not None:
            refusal = native_refusal
        elif refusals:
            refusal = refusals[-1]
        elif state in {"completed", "cancelled"}:
            refusal = f"source run is {state}, which cannot be cancelled"
        elif state and state not in TRANSFER_CANCELLABLE_RUN_STATES:
            refusal = f"source run is {state}, which cannot be cancelled yet"
        elif require_owner and is_recorded_owner(owner) and owner != process_owner():
            refusal = (
                "source run is owned by another runtime process, not this session; "
                "the checkout was not the obstacle, so a rerun from here will not "
                "help -- settle it from the session that holds it"
            )
        else:
            refusal = (
                "source run changed before the cancellation transition; rerun the "
                "cancellation"
            )
        return finish_with_result(
            "cancel",
            False,
            [refusal],
            args.output,
            {},
            args.repair_cycle,
            invocation_error=True,
        )
    _record_settled_session(args.project, evidence)
    # The registry already carries this record, written in the same transaction
    # as the state, so the file is a convenience copy. Losing it to a crash no
    # longer loses the outcome, and rewriting it is idempotent -- which is why a
    # failure here is reported as a result rather than raised: the cancellation
    # succeeded, only its copy did not, and rerunning restores it.
    try:
        atomic_write_json(receipt_path, receipt)
    except OSError as error:
        return finish_with_result(
            "cancel",
            False,
            [
                "source run was settled as cancelled and the registry holds its record",
                f"cancellation receipt could not be written: {type(error).__name__}",
                "rerun the cancellation to restore the receipt from the registry",
            ],
            args.output,
            {"cancellation": receipt},
            args.repair_cycle,
            invocation_error=True,
        )
    return finish_with_result(
        "cancel", True, details, args.output, {"cancellation": receipt}, args.repair_cycle
    )
