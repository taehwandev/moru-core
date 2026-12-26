"""Validate exact task continuation bindings; messages never supply authority.

Owner: mailbox task authorization and Stop eligibility checks.
Allowed imports: stdlib, directory reads, private native transport, existing capsule/session/packet validators.
Forbidden imports: provider clients, execution, credentials, prompt classifiers.
Callers/tests: agent_mailbox_task, Stop gates; test_agent_mailbox_task, test_codex_stop_context,
test_claude_stop_context.
Verification: stale, foreign, read-only and pending-decision cases fail closed.
"""
from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from agent_execution_capsule import capsule_path_for_evidence, read_execution_capsule, validate_execution_capsule
from agent_execution_capsule_state import read_json_object
from agent_mailbox_store import _expired, _validate_packet, _require_local_path
from agent_registry_read import active_session_fields
from agent_route_state import request_fingerprint
from agent_run_registry import ACTIVE_RUN_STATES, registered_run
from agent_runtime_session import (
    is_run_local_continuation_evidence, launcher_binding_decides_run, proven_claim, resolve_runtime_evidence,
    same_runtime_session,
)
from agent_state_read import registry_path
from support.global_state import global_state_dir, project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths
from workflow_effect_policy import route_minimum_effect

__all__ = []  # Internal predicates for the task queue, not an extension API.


def _native_task_binding(payload: dict[str, object]) -> dict[str, object] | None:
    reply = NativeProbe.request("--completion-probe", "mailbox-task-binding-policy", payload)
    return reply if isinstance(reply, dict) else None


def _admit_writable_scope(preflight: dict, route: dict, envelope: dict) -> None:
    read_only = bool((preflight.get("execution_mode") or {}).get("read_only"))
    route_min = route_minimum_effect(route.get("command", ""))
    ok = not (read_only or route_min == "read" or not envelope.get("schema_valid")
              or not envelope.get("envelope_present") or envelope.get("failures")
              or envelope.get("effective_effect") not in {"local_write", "git_write", "external_write", "destructive"})
    expected = {"ok": ok, "error": "" if ok else "task continuation needs an admitted writable scope"}
    reply = _native_task_binding({
        "kind": "admit_writable_scope", "read_only": read_only, "route_min_effect": route_min,
        "envelope_schema_valid": bool(envelope.get("schema_valid")),
        "envelope_present": bool(envelope.get("envelope_present")),
        "envelope_has_failures": bool(envelope.get("failures")),
        "effective_effect": str(envelope.get("effective_effect") or ""),
    })
    verdict = reply if (reply == expected) else expected
    if not verdict["ok"]:
        raise ValueError(str(verdict["error"]))


def task_binding(project: Path, identity: dict, evidence: Path) -> dict:
    _require_local_path(project, evidence)
    evidence = evidence.resolve()
    relative = evidence.relative_to(project_state_dir_target(project) / "runs")
    if len(relative.parts) != 2 or resolve_runtime_evidence(project, identity) != evidence:
        raise ValueError("task continuation needs this session's active run")
    preflight = read_json_object(evidence)
    route = preflight.get("route") or {}
    _admit_writable_scope(preflight, route, (route.get("request_classification") or {}).get("intent_envelope") or {})
    capsule_path = capsule_path_for_evidence(evidence)
    _require_local_path(project, capsule_path)
    if validate_execution_capsule(read_execution_capsule(capsule_path), project, Path(preflight["rules"]), evidence, route):
        raise ValueError("task continuation capsule is invalid")
    return {"evidence": relative.as_posix(), "request": request_fingerprint(preflight.get("request_intake") or {}),
            "capsule": hashlib.sha256(capsule_path.read_bytes()).hexdigest()}


def validate_task(project: Path, identity: dict, packet: dict, binding: dict) -> None:
    run_id = str(packet.get("source_run_id") or "")
    _validate_packet(packet, project, run_id, identity["runtime"], str(packet.get("message_id") or ""))
    expired, binding_req = _expired(packet, datetime.now(timezone.utc)), binding.get("request")
    if packet["kind"] != "task" or expired:
        expected_err = {"ok": False, "error": "only a live execution-bound task can continue"}
        reply = _native_task_binding({
            "kind": "validate_task_packet", "packet_kind": str(packet["kind"]), "expired": expired,
            "source_run_id": run_id, "evidence_fingerprint": str(packet.get("evidence_fingerprint") or ""),
            "packet_request_fp": "", "binding_request_fp": binding_req if isinstance(binding_req, str) else "",
        })
        raise ValueError(str((reply if reply == expected_err else expected_err)["error"]))
    source = project_state_dir_target(project) / "runs" / run_id / "preflight.json"
    _require_local_path(project, source)
    _require_local_path(project, capsule_path_for_evidence(source))
    expected = hashlib.sha256(f"{run_id}/preflight.json".encode()).hexdigest()
    preflight = read_json_object(source)
    pkt_req = request_fingerprint(preflight.get("request_intake") or {})
    ok = packet["evidence_fingerprint"] == expected and pkt_req == binding_req
    exp_reply = ({"ok": True, "error": "", "expected_evidence_fingerprint": expected} if ok
                 else {"ok": False, "error": "message is outside the current authorized request"})
    reply = _native_task_binding({
        "kind": "validate_task_packet", "packet_kind": str(packet["kind"]), "expired": False,
        "source_run_id": run_id, "evidence_fingerprint": str(packet["evidence_fingerprint"]),
        "packet_request_fp": pkt_req, "binding_request_fp": binding_req,
    }) if isinstance(binding_req, str) else None
    verdict = reply if reply == exp_reply else exp_reply
    if not verdict["ok"]:
        raise ValueError(str(verdict["error"]))
    if validate_execution_capsule(read_execution_capsule(capsule_path_for_evidence(source)), project,
                                  Path(preflight["rules"]), source, preflight["route"]):
        raise ValueError("message source capsule is invalid")


def validate_completion_binding(project: Path, identity: dict, binding: dict) -> None:
    """Validate a receipt against its enrolled run, without resuming that run."""
    ev_rel = str(binding.get("evidence") or "")
    relative = Path(ev_rel)
    evidence = project_state_dir_target(project) / "runs" / relative
    local_ok = not relative.is_absolute() and evidence.name == "preflight.json" and is_run_local_continuation_evidence(project, evidence)
    run_found = run_id_ok = proj_ok = sess_ok = False
    run_state = pf_req = run_req = err = ""
    if not local_ok:
        err = "task completion needs a valid run-local evidence binding"
    else:
        _require_local_path(project, evidence)
        run = registered_run(project, evidence)
        run_found, run_id_ok = run is not None, bool(run and run.get("run_id") == evidence.parent.name)
        raw_state = (run or {}).get("state")
        run_state = "None" if raw_state is None else str(raw_state)
        if not run_found or not run_id_ok:
            err = "task completion bound run is missing"
        elif raw_state not in {*ACTIVE_RUN_STATES, "interrupted", "completed"}:
            err = f"task completion unavailable for bound run state: {raw_state}"
        else:
            pf = read_json_object(evidence)
            proj_ok = Path(str(pf.get("project") or "")).resolve() == project.resolve()
            sess_ok = same_runtime_session(pf.get("runtime_session"), identity, resume_generation=int(run.get("resume_generation") or 0))
            pf_req, run_req = request_fingerprint(pf.get("request_intake") or {}), str(run.get("request_fingerprint") or "")
            if not proj_ok:
                err = "task completion project binding has changed"
            elif not sess_ok:
                err = "task completion session binding is missing or stale"
            elif pf_req != binding.get("request") or run.get("request_fingerprint") != binding.get("request"):
                err = "task completion request binding has changed"
    exp = {"ok": not err, "error": err}
    breq = binding.get("request")
    reply = _native_task_binding({
        "kind": "validate_completion_binding", "evidence_relative": ev_rel, "run_local_valid": local_ok,
        "run_found": run_found, "run_id_matches": run_id_ok, "run_state": run_state, "project_matches": proj_ok,
        "session_matches": sess_ok, "preflight_request_fp": pf_req, "run_request_fp": run_req,
        "binding_request_fp": breq if isinstance(breq, str) else "",
    }) if isinstance(breq, str) or err != "task completion request binding has changed" else None
    verdict = reply if reply == exp else exp
    if not verdict["ok"]:
        raise ValueError(str(verdict["error"]))


class StopContext(NamedTuple):
    """One Stop's exact active run, if any, and whether an operator approval is unanswered."""

    evidence: Path | None
    approval_pending: bool


def _review_directory() -> Path:
    return global_state_dir() / "codex-operator-review"


def _awaits_review(record: dict, session_id: str) -> bool:
    return (record.get("session_id") == session_id and record.get("status") == "pending"
            and record.get("expires_at", 0) > time.time())


def _native_stop_facts_allowed() -> bool:
    return NativeProbe.available() and not launcher_binding_decides_run()


def _approval_waits(reply: dict, reviews: Path, session_id: str) -> bool | None:
    """Replay a native approval answer; None when the records do not support it."""
    names = {name for name in os.listdir(reviews) if name.endswith(".json")} if reviews.exists() else set()
    pending = reply["pending"]
    if type(reply["reviewed"]) is not int or reply["reviewed"] != len(names) or len(names) > 128:
        return None
    if pending is not None and (type(pending) is not str or pending not in names
                                or not _awaits_review(read_json_object(reviews / pending), session_id)):
        return None
    return pending is not None


def stop_context(project: Path, identity: dict) -> StopContext | None:
    """Read both facts of one Stop in one native request; None means read them separately."""
    project = project.resolve()
    if not _native_stop_facts_allowed() or not registry_path(project).is_file():
        return None
    session_id, reviews = identity["session_id"], _review_directory()
    reply = NativeProbe.request("--completion-probe", "codex-stop-context", {
        **active_session_fields(project, runtime=identity["runtime"], session_id=session_id),
        "reviews": str(reviews), "now": time.time(),
    })
    if type(reply) is not dict or set(reply) != {"claim", "pending", "reviewed"}:
        return None
    proven, evidence = proven_claim(project, reply["claim"], identity)
    waits = _approval_waits(reply, reviews, session_id)
    return StopContext(evidence, waits) if proven and waits is not None else None


def stop_contexts(
    projects: dict[Path, float | None], identity: dict, marker: str,
) -> dict[Path, tuple[StopContext, str]]:
    """Read the Stop facts of every edited project, with its age limit, in one native request.

    The text says what already answers for the session's edits; its caller owns
    the markers and must confirm it. A project left out is read separately.
    """
    asked: dict[Path, Path] = {}
    if not _native_stop_facts_allowed():
        return {}
    for root in projects:
        if len(asked) < 8 and registry_path(root).is_file():
            asked.setdefault(root.resolve(), root)
    if not asked:
        return {}
    session_id, reviews = identity["session_id"], _review_directory()
    reply = NativeProbe.request("--completion-probe", "claude-stop-context", {
        "session": session_id, "marker": marker, "reviews": str(reviews), "now": time.time(),
        "projects": [{**active_session_fields(project, runtime=identity["runtime"], session_id=session_id),
                      "max_age": projects[root]} for project, root in asked.items()],
    })
    if type(reply) is not dict or set(reply) != {"pending", "reviewed", "projects"}:
        return {}
    waits, rows, found = _approval_waits(reply, reviews, session_id), reply["projects"], {}
    if waits is None or type(rows) is not list or len(rows) != len(asked):
        return {}
    for (project, root), row in zip(asked.items(), rows):
        if type(row) is not dict or set(row) != {"claim", "edits"} or type(row["edits"]) is not str:
            continue
        proven, evidence = proven_claim(project, row["claim"], identity)
        if proven:
            found[root] = StopContext(evidence, waits), row["edits"]
    return found


def _native_awaits_review(record: dict, session_id: str, now: float | None = None) -> bool:
    current, expires_raw = time.time() if now is None else now, record.get("expires_at", 0)
    expected = record.get("session_id") == session_id and record.get("status") == "pending" and expires_raw > current
    if isinstance(expires_raw, (int, float)) and not isinstance(expires_raw, bool):
        reply = _native_task_binding({
            "kind": "awaits_review", "record_session_id": str(record.get("session_id") or ""),
            "record_status": str(record.get("status") or ""), "expires_at": float(expires_raw),
            "session_id": session_id, "now": float(current),
        })
        if reply is not None and set(reply) == {"awaits"} and reply["awaits"] is expected:
            return reply["awaits"]
    return expected


def _stop_payload_allows(payload: dict) -> bool:
    blocked = bool(payload.get("stop_hook_active")) or any(
        payload.get(k) for k in ("user_interrupted", "interrupted", "approval_pending", "waiting_for_approval")
    )
    return not blocked and payload.get("stop_reason") in (None, "", "end_turn", "completed")


def _eval_stop_readiness(
    payload: dict, *, review_pending: bool, has_evidence: bool, independent_work: bool, packet: dict, use_native: bool,
) -> tuple[bool, bool]:
    signal_ready = _stop_payload_allows(payload) and not review_pending
    work, phase = packet.get("work") or {}, str(packet.get("phase") or "")
    has_rem, has_blk = bool(work.get("remaining_work")), bool(work.get("blockers"))
    has_mut = (packet.get("checkpoint") or {}).get("mutation_pending") is not None
    partial = independent_work and phase in {"scoped", "acting", "verifying", "reviewing"} and has_rem
    ready = signal_ready and has_evidence and not (phase == "blocked" or (has_blk and not partial) or has_mut)
    if use_native:
        fields = {k: payload.get(k) for k in ("stop_hook_active", "user_interrupted", "interrupted",
                  "approval_pending", "waiting_for_approval", "stop_reason") if k in payload}
        reply = _native_task_binding({
            "kind": "stop_readiness", "stop_payload": fields, "review_approval_pending": review_pending,
            "has_evidence": has_evidence, "independent_work": independent_work,
            "continuation": {"phase": phase, "has_remaining_work": has_rem,
                             "has_blockers": has_blk, "has_mutation_pending": has_mut},
        })
        if reply is not None and set(reply) == {"signal_ready", "ready"} and reply["signal_ready"] is signal_ready and reply["ready"] is ready:
            return reply["signal_ready"], reply["ready"]
    return signal_ready, ready


def _review_pending_for_session(identity: dict, context: StopContext | None) -> tuple[bool, bool]:
    if context is not None:
        return context.approval_pending, False
    directory = _review_directory()
    paths = ordered_paths(directory, "*.json") if directory.exists() else []
    if len(paths) > 128:
        return True, True
    return any(_native_awaits_review(read_json_object(path), identity["session_id"]) for path in paths), False


def stop_signal_ready(payload: dict, identity: dict, context: StopContext | None = None) -> bool:
    """User stops and approval waits outrank both active and finished work reminders."""
    if not _stop_payload_allows(payload):
        return _eval_stop_readiness(payload, review_pending=False, has_evidence=False, independent_work=False,
                                    packet={}, use_native=context is None)[0]
    review_pending, overflow = _review_pending_for_session(identity, context)
    if overflow:
        return False
    return _eval_stop_readiness(payload, review_pending=review_pending, has_evidence=False, independent_work=False,
                                packet={}, use_native=context is None)[0]


def stop_ready(payload: dict, identity: dict, project: Path, *, independent_work: bool = False,
               context: StopContext | None = None) -> bool:
    use_native = context is None
    if not _stop_payload_allows(payload):
        return _eval_stop_readiness(payload, review_pending=False, has_evidence=False, independent_work=independent_work,
                                    packet={}, use_native=use_native)[1]
    review_pending, overflow = _review_pending_for_session(identity, context)
    if overflow or review_pending:
        return False if overflow else _eval_stop_readiness(
            payload, review_pending=True, has_evidence=False, independent_work=independent_work,
            packet={}, use_native=use_native)[1]
    evidence = resolve_runtime_evidence(project, identity) if context is None else context.evidence
    packet = {}
    if evidence is not None:
        from agent_continuation_store import continuation_path, read_continuation_packet
        packet = read_continuation_packet(project, continuation_path(project, evidence.parent.name)).get("packet") or {}
    return _eval_stop_readiness(payload, review_pending=False, has_evidence=evidence is not None,
                                independent_work=independent_work, packet=packet, use_native=use_native)[1]
