"""The during-work continuation checkpoint writer.

A shutdown-time write cannot describe a shutdown that never runs, and a
gate-only write hides hours of edits behind the same defect. The packet is
therefore rewritten in full at every durable semantic or mutation boundary:
initial, before and after each bounded mutation, at each material decision, at
each lifecycle transition, and -- best effort only -- at Stop.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_continuation_drift import capture_drift_state, required_docs_digest, verify_drift
from agent_continuation_fields import failure
from agent_continuation_mutation_state import MutationCheckpointState
from agent_continuation_packet import (
    CONTINUATION_SCHEMA_VERSION,
    STORAGE_CLASS,
    ContinuationPacketError,
    validate_continuation_packet,
)
from agent_continuation_store import (
    boundary_failures,
    continuation_path,
    read_continuation_packet,
    write_continuation_packet,
)
from agent_execution_capsule_state import (
    CAPSULE_FILENAME,
    atomic_write_json,
    execution_capsule_binding_fingerprint,
    preflight_snapshot_binding_fingerprint,
    read_json_object,
    sha256_file,
)
from agent_gate_evidence import (
    gate_evidence_path_for_preflight,
    read_gate_evidence_ledger,
)
from agent_route_state import route_fingerprint
from agent_run_owner import is_recorded_owner, owner_is_gone, process_owner
from agent_runtime_session import runtime_session, same_runtime_session
from agent_run_registry import read_registry_state, registry_path
from agent_state_lock import project_state_lock, state_lock
from support.native_probe_transport import NativeProbe


CHECKPOINT_KINDS = ("initial", "pre_mutation", "post_mutation", "decision", "lifecycle", "stop", "reconcile")
PHASE_BY_KIND = {"initial": "scoped", "pre_mutation": "acting", "post_mutation": "acting"}
ACTIVE_CHECKPOINT_STATES = {"running", "resuming"}
# Where the owning session finds its own run when an edit's close never came:
# the Stop hook parks an open run at `interrupted` (or `blocked`) at every turn
# end, and a failed finish leaves `failed`. Reconciling a pending mutation from
# there is the same session acknowledging its own effects; the session,
# generation and owner checks below still refuse every other caller.
PAUSED_RECONCILE_STATES = {"interrupted", "blocked", "failed"}
# How recently a pending mutation must have started to be a parallel sibling
# of this one rather than a mutation whose close never arrived.
PARALLEL_MUTATION_WINDOW_SECONDS = 60
EMPTY_WORK: dict[str, Any] = {
    "objective": "",
    "non_goals": [],
    "decisions": [],
    "changed_scope": [],
    "inspected_scope": [],
    "verification": [],
    "remaining_work": [],
    "blockers": [],
}


def write_continuation_checkpoint(**kwargs: Any) -> dict[str, Any]:
    """Serialize the entire read/capture/write cycle for sibling tool hooks."""
    path = continuation_path(kwargs["project"], kwargs["run_id"])
    failures = boundary_failures(kwargs["project"], path)
    if failures:
        raise ContinuationPacketError(failures)
    with state_lock(path.with_name(".checkpoint-transaction")):
        return _write_continuation_checkpoint(**kwargs)


def _write_continuation_checkpoint(
    *,
    project: Path,
    rules: Path,
    run_id: str,
    kind: str,
    binding_path: Path,
    work: dict[str, Any] | None = None,
    phase: str | None = None,
    mutation: dict[str, Any] | None = None,
    last_completed: str | None = None,
    finalize_completed: bool = False,
) -> dict[str, Any]:
    """Rewrite the whole packet for one checkpoint and return it.

    The packet is a snapshot, not a log: append-only history already belongs to
    the gate ledger. A failed rewrite raises and leaves the previous valid
    generation intact, so a mutating tool that waits for this call cannot run
    against a packet that was never written.
    """

    if kind not in CHECKPOINT_KINDS:
        raise ValueError(f"unsupported continuation checkpoint kind: {kind}")
    record = _owned_run(project, run_id)
    if finalize_completed and not (
        kind == "lifecycle"
        and phase == "done"
        and record.get("state") == "completed"
    ):
        raise ContinuationPacketError(
            [failure("invalid_completed_checkpoint", "/phase")]
        )
    base = _base_packet(project, run_id, kind)
    tool_id = (mutation or {}).get("tool_use_id")
    previous = (base.get("checkpoint") or {}).get("mutation_pending") or {}
    previous_ids = previous.get("tool_use_ids", [])
    if (kind == "post_mutation" and tool_id not in previous_ids
            and (tool_id or previous.get("outstanding", 1) <= len(previous_ids))):
        raise ContinuationPacketError([failure("unknown_mutation_tool", "/checkpoint/mutation_pending")])
    if kind == "pre_mutation" and tool_id and tool_id in previous.get("tool_use_ids", []):
        return base
    binding_payload = _binding_payload(project, run_id, binding_path)
    work_update = dict(work or {})
    if "requirements" in work_update:
        from agent_completion_checks import requirement_update
        requirement_update(work_update["requirements"], (base.get("work") or {}).get("requirements"))
    if kind == "reconcile":
        _validate_reconciliation(project, rules, record, binding_payload, base, work_update, phase)
    if kind == "post_mutation":
        if "verification" in work_update:
            raise ContinuationPacketError(
                [
                    failure(
                        "post_mutation_verification_not_allowed",
                        "/work/verification",
                    )
                ]
            )
        work_update = MutationCheckpointState.merge_changed_scope(
            project, run_id, base, work_update
        )
        # A successful check describes the bytes that existed before this
        # mutation.  The refreshed packet is authoritative for the new bytes,
        # so it must not carry those successes forward as reusable evidence.
        work_update["verification"] = []
    drift = capture_drift_state(
        project,
        rules,
        str((base.get("drift") or {}).get("required_docs_sha256") or "")
        or required_docs_digest(binding_required_docs(binding_payload)),
    )
    pending = _pending(kind, base, mutation, drift)
    packet = {
        "schema_version": CONTINUATION_SCHEMA_VERSION,
        "storage_class": STORAGE_CLASS,
        "run_id": run_id,
        "generation": 0 if kind == "initial" else int(base.get("generation", 0)) + 1,
        "phase": phase or PHASE_BY_KIND.get(kind) or str(base.get("phase") or "scoped"),
        "binding": binding_record(binding_path, binding_payload),
        "drift": drift,
        "work": {**(base.get("work") or EMPTY_WORK), **work_update},
        "checkpoint": {
            "last_completed": last_completed
            if last_completed is not None
            else (base.get("checkpoint") or {}).get("last_completed"),
            "first_unfinished": first_unfinished_checkpoint(
                binding_path, run_state=str(record.get("state") or "")
            ),
            "mutation_pending": pending,
            **({"mutation_count": 0, "initial_head": drift["project"]["head"]}
               if kind == "initial" else {
                   key: value + int(kind == "pre_mutation") if key == "mutation_count" else value
                   for key, value in (base.get("checkpoint") or {}).items()
                   if key in {"mutation_count", "initial_head"}
               }),
        },
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if kind == "post_mutation":
        MutationCheckpointState.reject_undeclared_paths(project, run_id, base, packet)
    # `capture_baseline`, not `capture`: the plain capture records file states
    # and nothing about which declared boundary owns each one, so a deletion
    # inside a declared directory had no boundary to be attributed to and came
    # back as an undeclared changed path. Declaring a directory is exactly the
    # case the boundary map exists for, and it was never reached.
    baseline = _baseline_for(project, run_id, kind, base, pending, mutation)
    _write_owned_checkpoint(
        project,
        run_id,
        record,
        packet,
        baseline=baseline,
        expected_packet_generation=None
        if kind == "initial"
        else int(base.get("generation") or 0),
        finalize_completed=finalize_completed,
        reconcile=kind == "reconcile",
    )
    return packet


def _baseline_for(
    project: Path,
    run_id: str,
    kind: str,
    base: dict[str, Any],
    pending: dict[str, Any] | None,
    mutation: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The baseline sidecar this checkpoint writes, or None to leave/remove it.

    A fresh bracket captures the project now. A bracket still shared by a
    running sibling keeps the state from before the first sibling wrote, so
    every sibling's bytes are compared against the same "before"; it is only
    re-stamped with the new packet generation, plus the new paths' boundaries.
    """

    previous = (base.get("checkpoint") or {}).get("mutation_pending")
    shared = pending is not None and previous is not None and (
        kind != "pre_mutation"
        or (kind == "pre_mutation" and int(pending.get("outstanding") or 1) > 1)
    )
    if not shared:
        if kind != "pre_mutation":
            return None
        return MutationCheckpointState.capture_baseline(
            project, [str(path) for path in (mutation or {}).get("paths") or []]
        )
    kept = MutationCheckpointState._read(project, run_id)
    if not isinstance(kept.get("states"), dict) or kept.get("packet_generation") != base.get("generation"):
        raise ContinuationPacketError(
            [failure("missing_mutation_baseline", "/checkpoint/mutation_pending")]
        )
    boundaries = dict(kept.get("path_boundaries") or {})
    if kind == "pre_mutation":
        added = MutationCheckpointState.capture_baseline(
            project, [str(path) for path in (mutation or {}).get("paths") or []]
        )
        for key, owner in (added.get("path_boundaries") or {}).items():
            boundaries.setdefault(key, owner)
    return {"states": kept["states"], "path_boundaries": boundaries}


def _owner_state_summary(record: dict[str, Any]) -> tuple[str, bool]:
    owner = record.get("owner") or {}
    run_state = str(record.get("state") or "unknown")
    if not is_recorded_owner(owner):
        return f"unrecorded (run_state={run_state})", False
    pid = owner.get("pid")
    if owner_is_gone(owner):
        return f"exited (pid={pid}, run_state={run_state})", False
    return f"alive (pid={pid}, run_state={run_state})", True


def _ledger_path(project: Path, run_id: str) -> str:
    return str(
        gate_evidence_path_for_preflight(
            continuation_path(project, run_id).with_name("preflight.json")
        )
    )


def _owner_changed_error(
    project: Path, run_id: str, record: dict[str, Any]
) -> ContinuationPacketError:
    owner_state, is_live = _owner_state_summary(record)
    ledger_path = _ledger_path(project, run_id)
    next_action = (
        "wait for the live owner to finish or start a fresh run in a separate worktree"
        if is_live
        else f"start a fresh run with --continue-from {run_id}"
    )
    item = {
        **failure("owner_changed", "/run_id"),
        "owner_state": owner_state,
        "ledger_path": ledger_path,
        "next_action": next_action,
    }
    error = ContinuationPacketError([item])
    error.args = (
        f"owner_changed at /run_id; owner_state={owner_state}; "
        f"ledger_path={ledger_path}; next_action={next_action}",
    )
    return error


def _reconcile_refusal(
    project: Path,
    run_id: str,
    record: dict[str, Any],
    reason: str,
    next_action: str,
) -> ValueError:
    owner_state, _ = _owner_state_summary(record)
    ledger_path = _ledger_path(project, run_id)
    return ValueError(
        f"{reason}; owner_state={owner_state}; ledger_path={ledger_path}; "
        f"next_action={next_action}"
    )


def _native_reconcile_guard(
    *,
    run_id: str,
    state: str,
    has_pending: bool,
    session_matches: bool,
    owner_is_live: bool,
    has_objective: bool,
    verification_empty: bool,
    phase: str,
    pending_paths: list[str],
    previous_changed_paths: list[str],
    work_changed_paths: list[str],
    required_docs_changed: bool,
    preflight_path: str,
) -> tuple[bool, str, str] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "hook-checkpoint-policy",
        {
            "kind": "reconcile_guard",
            "run": {
                "run_id": run_id,
                "state": state,
                "has_pending": has_pending,
                "session_matches": session_matches,
                "owner_is_live": owner_is_live,
            },
            "work": {
                "has_objective": has_objective,
                "verification_empty": verification_empty,
                "phase": phase,
                "pending_paths": pending_paths,
                "previous_changed_paths": previous_changed_paths,
                "work_changed_paths": work_changed_paths,
            },
            "drift": {
                "required_docs_changed": required_docs_changed,
                "preflight_path": preflight_path,
            },
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"ok", "reason", "next_action"}
        or type(reply["ok"]) is not bool
        or not isinstance(reply["reason"], str)
        or not isinstance(reply["next_action"], str)
    ):
        return None
    if reply["ok"]:
        # Fail closed against forged ok=True when session/work/drift guards fail.
        if (
            not session_matches
            or not has_objective
            or not verification_empty
            or phase not in {"acting", "blocked"}
            or required_docs_changed
        ):
            return None
        return True, "", ""
    if not reply["reason"] or not reply["next_action"]:
        return None
    return False, reply["reason"], reply["next_action"]


def _native_pending_transition(
    *,
    checkpoint_kind: str,
    previous_pending: dict[str, Any] | None,
    mutation: dict[str, Any] | None,
    project_unchanged: bool,
    previous_in_flight: bool,
    drift: dict[str, Any],
    now_iso: str,
) -> dict[str, Any] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "hook-checkpoint-policy",
        {
            "kind": "pending_transition",
            "checkpoint_kind": checkpoint_kind,
            "previous_pending": previous_pending,
            "mutation": mutation,
            "project_unchanged": project_unchanged,
            "previous_in_flight": previous_in_flight,
            "meta": {
                "drift_project": drift["project"],
                "drift_rules": drift["rules"],
                "now_iso": now_iso,
            },
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"ok", "action", "pending", "error_rule", "error_pointer"}
        or type(reply["ok"]) is not bool
        or reply["action"] not in {"keep", "set", "clear", "noop_duplicate", "error"}
        or not isinstance(reply["error_rule"], str)
        or not isinstance(reply["error_pointer"], str)
    ):
        return None
    if not reply["ok"]:
        if not reply["error_rule"]:
            return None
        return reply
    if reply["action"] in {"clear"} and reply["pending"] is not None:
        return None
    if reply["action"] == "set" and not isinstance(reply["pending"], dict):
        return None
    return reply


def _try_native_reconciliation(
    project: Path,
    rules: Path,
    record: dict[str, Any],
    binding: dict[str, Any],
    base: dict[str, Any],
    work: dict[str, Any],
    phase: str | None,
    *,
    run_id: str,
    pending: dict[str, Any] | None,
    session_matches: bool,
    owner_is_live: bool,
) -> bool:
    pending_paths = [str(p) for p in ((pending or {}).get("paths") or [])]
    prev_paths = list(MutationCheckpointState._scope_paths((base.get("work") or {}).get("changed_scope")))
    work_paths = list(MutationCheckpointState._scope_paths(work.get("changed_scope")))
    preflight_path = str(continuation_path(project, run_id).with_name("preflight.json"))
    common = dict(
        run_id=run_id,
        state=str(record.get("state") or ""),
        has_pending=bool(pending),
        session_matches=session_matches,
        owner_is_live=owner_is_live,
        has_objective=bool(work.get("objective")),
        verification_empty=work.get("verification") == [],
        phase=str(phase or ""),
        pending_paths=pending_paths,
        previous_changed_paths=prev_paths,
        work_changed_paths=work_paths,
        preflight_path=preflight_path,
    )
    guard = _native_reconcile_guard(required_docs_changed=False, **common)
    if guard is None:
        return False
    ok, reason, next_action = guard
    if not ok:
        raise _reconcile_refusal(project, run_id, record, reason, next_action)
    drift = verify_drift(project, rules, base, required_doc_records=binding_required_docs(binding))
    if "required_docs" in drift.get("changed_signals", []):
        drift_guard = _native_reconcile_guard(required_docs_changed=True, **common)
        if drift_guard is not None and not drift_guard[0]:
            raise _reconcile_refusal(project, run_id, record, drift_guard[1], drift_guard[2])
        raise _reconcile_refusal(
            project,
            run_id,
            record,
            "required guidance changed: refresh the same action with start --evidence before reconciliation",
            f"run start --evidence {preflight_path} before rerunning checkpoint --checkpoint-kind reconcile",
        )
    return True


def _validate_reconciliation(project, rules, record, binding, base, work, phase):
    """Explicit recovery acknowledges observed state; it never grants authority."""
    identity = runtime_session()
    pending = (base.get("checkpoint") or {}).get("mutation_pending")
    run_id = str(record.get("run_id") or base.get("run_id") or "")
    _, is_live = _owner_state_summary(record)
    session_matches = bool(
        identity.get("session_id")
        and same_runtime_session(
            binding.get("runtime_session"),
            identity,
            resume_generation=int(record.get("resume_generation") or 0),
        )
    )
    if _try_native_reconciliation(
        project,
        rules,
        record,
        binding,
        base,
        work,
        phase,
        run_id=run_id,
        pending=pending,
        session_matches=session_matches,
        owner_is_live=is_live,
    ):
        return
    allowed_state = record.get("state") in (
        {"reconcile_required"}
        | (ACTIVE_CHECKPOINT_STATES | PAUSED_RECONCILE_STATES if pending else set())
    )
    if not allowed_state or not session_matches:
        if not session_matches:
            next_action = (
                "wait for the live owner to finish or start a fresh run in a separate worktree"
                if is_live
                else f"start a fresh run with --continue-from {run_id}"
            )
        elif record.get("state") in {"completed", "cancelled"}:
            next_action = f"start a fresh run with --continue-from {run_id}"
        else:
            next_action = (
                "no pending mutation needs reconciliation; continue with "
                "checkpoint --checkpoint-kind decision or the next required gate"
            )
        raise _reconcile_refusal(
            project,
            run_id,
            record,
            "reconcile requires this session's exact reconcile_required run or pending mutation",
            next_action,
        )
    if not work.get("objective") or work.get("verification") != [] or phase not in {"acting", "blocked"}:
        raise _reconcile_refusal(
            project,
            run_id,
            record,
            "reconcile requires observed work via --work-file or --work-stdin, verification: [], and phase acting or blocked",
            "rerun checkpoint --checkpoint-kind reconcile with --phase acting, a non-empty objective, and verification: []",
        )
    if pending:
        required = set(pending.get("paths") or []) | set(MutationCheckpointState._scope_paths(
            (base.get("work") or {}).get("changed_scope")))
        missing = sorted(required - set(MutationCheckpointState._scope_paths(work.get("changed_scope"))))
        if missing:
            raise _reconcile_refusal(
                project,
                run_id,
                record,
                "reconcile requires changed_scope acknowledging every pending and previously changed path",
                f"rerun checkpoint --checkpoint-kind reconcile with changed_scope including {', '.join(missing)}",
            )
    drift = verify_drift(project, rules, base, required_doc_records=binding_required_docs(binding))
    if "required_docs" in drift.get("changed_signals", []):
        preflight_path = continuation_path(project, run_id).with_name("preflight.json")
        raise _reconcile_refusal(
            project,
            run_id,
            record,
            "required guidance changed: refresh the same action with start --evidence before reconciliation",
            f"run start --evidence {preflight_path} before rerunning checkpoint --checkpoint-kind reconcile",
        )


def first_unfinished_checkpoint(binding_path: Path, *, run_state: str = "") -> str | None:
    """Recompute the resumable checkpoint from the route and the gate ledger.

    The packet's cached value is display state only. Authority is the ordered
    gate manifest of the bound trust record plus the parent-owned ledger, so
    packet prose can never move a checkpoint, and an already recorded failure
    stays the checkpoint even when later dependent evidence exists.
    """

    payload = read_json_object(binding_path)
    route = payload.get("route") or {}
    gates = [str(gate) for gate in route.get("gates") or []]
    statuses = _latest_gate_statuses(binding_path, route)
    for gate in gates:
        if statuses.get(gate) != "SUCCESS":
            return gate
    return None if run_state == "completed" else "finish"


def binding_required_docs(binding_payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the content-free required-document trust record of a binding."""

    snapshot = binding_payload.get("execution_snapshot")
    if isinstance(snapshot, dict) and isinstance(snapshot.get("required_docs"), list):
        return list(snapshot["required_docs"])
    if isinstance(binding_payload.get("required_docs"), list):
        return list(binding_payload["required_docs"])
    return []


def _base_packet(project: Path, run_id: str, kind: str) -> dict[str, Any]:
    """Return the packet this checkpoint rewrites, or nothing for the first one.

    Only the initial checkpoint may start from no packet. Every later kind
    requires a valid predecessor, so a corrupted or foreign packet cannot be
    silently replaced by a fresh one that claims the same run.
    """

    if kind == "initial":
        return {}
    result = read_continuation_packet(project, continuation_path(project, run_id))
    if result["status"] != "ok":
        raise ContinuationPacketError(
            result["failures"] or [failure("missing_packet", "")]
        )
    return result["packet"]


def _owned_run(project: Path, run_id: str) -> dict[str, Any]:
    """Refuse a rewrite from anything but the registry's current owner.

    An old owner that outlived its session, or a session whose run was taken
    over after its grace ceiling, must not overwrite the newer owner's packet.
    Ownership lives on the run record; the packet deliberately carries no owner
    field of its own.
    """

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = read_registry_state(path)
        record = next(
            (run for run in payload["runs"] if run.get("run_id") == run_id),
            None,
        )
    if record is None:
        raise ContinuationPacketError([failure("unknown_run", "/run_id")])
    if (record.get("owner") or {}) != (process_owner() or {}):
        raise _owner_changed_error(project, run_id, record)
    return dict(record)


def _write_owned_checkpoint(
    project: Path,
    run_id: str,
    expected: dict[str, Any],
    packet: dict[str, Any],
    *,
    baseline: dict[str, str] | None,
    expected_packet_generation: int | None,
    finalize_completed: bool,
    reconcile: bool = False,
) -> None:
    """Compare owner/generation and replace the packet under one registry lock."""

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = read_registry_state(path)
        current = next((run for run in payload["runs"] if run.get("run_id") == run_id), None)
        if current is None:
            raise ContinuationPacketError([failure("unknown_run", "/run_id")])
        allowed_states = (
            {"completed"} if finalize_completed else {"reconcile_required", *ACTIVE_CHECKPOINT_STATES, *PAUSED_RECONCILE_STATES} if reconcile else ACTIVE_CHECKPOINT_STATES
        )
        if current.get("state") not in allowed_states:
            raise ContinuationPacketError([failure("run_not_active", "/run_id")])
        if (current.get("owner") or {}) != (expected.get("owner") or {}):
            raise _owner_changed_error(project, run_id, current)
        if int(current.get("resume_generation") or 0) != int(
            expected.get("resume_generation") or 0
        ):
            raise ContinuationPacketError([failure("resume_generation_changed", "/run_id")])
        existing = read_continuation_packet(project, continuation_path(project, run_id))
        if expected_packet_generation is None:
            if existing["status"] == "ok":
                raise ContinuationPacketError(
                    [failure("checkpoint_generation_changed", "/generation")]
                )
        elif (
            existing["status"] != "ok"
            or int(existing["packet"].get("generation") or 0)
            != expected_packet_generation
        ):
            raise ContinuationPacketError(
                [failure("checkpoint_generation_changed", "/generation")]
            )
        baseline_path = MutationCheckpointState.path(project, run_id)
        failures = validate_continuation_packet(packet)
        if failures:
            raise ContinuationPacketError(failures)
        if baseline is not None and not MutationCheckpointState.is_local(
            project, baseline_path
        ):
            raise ContinuationPacketError(
                [failure("mutation_baseline_not_git_ignored", "/checkpoint/mutation_pending")]
            )
        if baseline is not None:
            atomic_write_json(
                baseline_path,
                {"packet_generation": packet["generation"], **baseline},
            )
        # Publish a pending packet only after its baseline exists. A crash may
        # leave a newer sidecar, which reconciliation handles without trusting it.
        write_continuation_packet(project, packet)
        if (packet.get("checkpoint") or {}).get("mutation_pending") is None:
            baseline_path.unlink(missing_ok=True)
        if reconcile:
            current["state"] = "running"
            current["updated_at"] = packet["updated_at"]
            atomic_write_json(path, payload)


def _binding_payload(project: Path, run_id: str, binding_path: Path) -> dict[str, Any]:
    if binding_path.resolve().parent != continuation_path(project, run_id).parent:
        raise ContinuationPacketError([failure("binding_outside_run", "/binding/filename")])
    payload = read_json_object(binding_path)
    if not payload or payload.get("invalid_json"):
        raise ContinuationPacketError([failure("unreadable_binding", "/binding")])
    return payload


def binding_record(
    binding_path: Path, payload: dict[str, Any], *, content_sha256: str | None = None,
) -> dict[str, Any]:
    """Reference the content-free trust state one way, and only one way.

    The packet may point at the capsule or preflight snapshot so a moved
    binding can invalidate a resume. It never copies the route, request
    fingerprint, required-doc manifest, or gate order those records own.
    """

    if binding_path.name.endswith(CAPSULE_FILENAME):
        kind = "execution_capsule"
        fingerprint = execution_capsule_binding_fingerprint(payload)
    else:
        kind = "preflight_snapshot"
        fingerprint = preflight_snapshot_binding_fingerprint(payload.get("execution_snapshot") or {})
    if not fingerprint:
        raise ContinuationPacketError([failure("unbound_trust_record", "/binding/binding_sha256")])
    return {
        "kind": kind,
        "filename": binding_path.name,
        "file_sha256": content_sha256 if content_sha256 is not None else sha256_file(binding_path),
        "binding_sha256": fingerprint,
    }


def _nothing_written_since(previous: dict[str, Any], drift: dict[str, Any]) -> bool:
    """True when the pending mutation's tool never reached the filesystem.

    A pending record is cleared by the post-mutation checkpoint, so anything
    that stops the tool between the two -- a declined permission prompt above
    all, but equally an aborted turn -- leaves it in place. Refusing every later
    mutation for that would make one declined prompt lock the session out of
    editing, with no in-band way back.

    The pending record carries the project state it was written against, so
    "the tool never ran" is checkable rather than assumed: identical project
    state means no bytes moved and this pending describes a mutation that did
    not happen. Superseding it is then the same conclusion resume already draws
    from the same evidence. Changed project state is the opposite case and still
    raises, because those bytes need reconciliation, not a fresh pending on top.

    Only the project is compared. The pending mutation names project-relative
    paths, so it can only have written the project; the rules checkout moving
    -- the operator editing the shared rules, another task landing on main --
    says nothing about whether this tool ran, and comparing it locked every
    later edit out with no in-band way back.
    """
    return previous.get("project") == drift["project"]


def _in_flight(previous: dict[str, Any]) -> bool:
    """Whether a pending mutation is a sibling still running, not an abandoned one.

    Claude runs the tool calls of one response together: the second Edit's
    pre-mutation arrives after the first wrote its bytes and before its
    post-mutation closed the bracket. Refusing that as "already pending" denied
    37 of 67 such edits in a week of transcripts. A pending this young is that
    sibling; an older one is a mutation whose close never came, which still
    needs reconciliation rather than a new bracket on top.
    """

    try:
        started = datetime.fromisoformat(str(previous.get("started_at") or ""))
    except ValueError:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - started).total_seconds()
    return 0 <= age <= PARALLEL_MUTATION_WINDOW_SECONDS


def _merged_pending(previous: dict[str, Any], mutation: dict[str, Any]) -> dict[str, Any]:
    """One bracket for parallel siblings: every path, closed by the last post."""

    paths = list(dict.fromkeys([*(previous.get("paths") or []), *(mutation.get("paths") or [])]))
    kinds = {str(previous.get("kind") or ""), str(mutation.get("kind") or "")}
    return {
        **previous,
        "kind": next(iter(kinds)) if len(kinds) == 1 else "update",
        "paths": paths,
        "outstanding": int(previous.get("outstanding") or 1) + 1,
        **({"tool_use_ids": [*(previous.get("tool_use_ids") or []), mutation["tool_use_id"]]}
           if mutation.get("tool_use_id") else {}),
    }


def _pending(
    kind: str,
    base: dict[str, Any],
    mutation: dict[str, Any] | None,
    drift: dict[str, Any],
) -> dict[str, Any] | None:
    previous = (base.get("checkpoint") or {}).get("mutation_pending")
    now_iso = datetime.now(timezone.utc).isoformat()
    proj_unchanged = _nothing_written_since(previous, drift) if isinstance(previous, dict) else True
    prev_in_flight = _in_flight(previous) if isinstance(previous, dict) else False
    native = _native_pending_transition(
        checkpoint_kind=kind,
        previous_pending=previous if isinstance(previous, dict) else None,
        mutation=mutation if isinstance(mutation, dict) else None,
        project_unchanged=proj_unchanged,
        previous_in_flight=prev_in_flight,
        drift=drift,
        now_iso=now_iso,
    )
    if native is not None:
        if not native["ok"]:
            raise ContinuationPacketError(
                [failure(native["error_rule"], native["error_pointer"])]
            )
        return native["pending"]
    if kind == "reconcile":
        return None
    if kind == "post_mutation":
        if previous is None:
            raise ContinuationPacketError([failure("no_pending_mutation", "/checkpoint")])
        previous = dict(previous)
        if "tool_use_ids" in previous:
            previous["tool_use_ids"] = [item for item in previous["tool_use_ids"]
                                        if item != (mutation or {}).get("tool_use_id")]
        remaining = int(previous.get("outstanding") or 1) - 1
        if remaining <= 0:
            return None
        if remaining == 1:
            return {key: value for key, value in previous.items() if key != "outstanding"}
        return {**previous, "outstanding": remaining}
    if kind != "pre_mutation":
        return previous
    if previous is not None:
        if isinstance(mutation, dict) and (mutation.get("tool_use_id") or "tool_use_ids" in previous):
            return _merged_pending(previous, mutation)
        if not _nothing_written_since(previous, drift) and isinstance(mutation, dict) and _in_flight(previous):
            return _merged_pending(previous, mutation)
        if not _nothing_written_since(previous, drift):
            raise ContinuationPacketError(
                [failure("mutation_already_pending", "/checkpoint/mutation_pending")]
            )
    if not isinstance(mutation, dict):
        raise ContinuationPacketError([failure("missing_mutation", "/checkpoint/mutation_pending")])
    return {
        "kind": str(mutation.get("kind") or ""),
        "paths": list(mutation.get("paths") or []),
        "project": drift["project"],
        "rules": drift["rules"],
        "started_at": datetime.now(timezone.utc).isoformat(),
        **({"tool_use_ids": [mutation["tool_use_id"]]} if mutation.get("tool_use_id") else {}),
    }


def _latest_gate_statuses(binding_path: Path, route: dict[str, Any]) -> dict[str, str]:
    ledger = read_gate_evidence_ledger(gate_evidence_path_for_preflight(binding_path))
    if ledger.get("route_fingerprint") != route_fingerprint(route):
        # Evidence recorded against another route manifest proves nothing about
        # this one, so every gate reads as unfinished rather than inherited.
        return {}
    statuses: dict[str, str] = {}
    for entry in ledger.get("entries") or []:
        if isinstance(entry, dict) and entry.get("gate"):
            statuses[str(entry["gate"])] = str(entry.get("status") or "")
    return statuses
