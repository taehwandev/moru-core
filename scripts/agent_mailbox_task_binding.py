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
from agent_registry_read import active_session_fields, claimed_evidence_path
from agent_route_state import request_fingerprint
from agent_run_registry import ACTIVE_RUN_STATES, registered_run
from agent_runtime_session import (
    WORKER_EVIDENCE_ENV, is_run_local_continuation_evidence, resolve_runtime_evidence, same_runtime_session,
)
from agent_state_read import registry_path
from support.global_state import global_state_dir, project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths
from workflow_effect_policy import route_minimum_effect

__all__ = []  # Internal predicates for the task queue, not an extension API.

def task_binding(project: Path, identity: dict, evidence: Path) -> dict:
    _require_local_path(project, evidence)
    evidence = evidence.resolve()
    relative = evidence.relative_to(project_state_dir_target(project) / "runs")
    if len(relative.parts) != 2 or resolve_runtime_evidence(project, identity) != evidence:
        raise ValueError("task continuation needs this session's active run")
    preflight = read_json_object(evidence)
    route = preflight.get("route") or {}
    envelope = (route.get("request_classification") or {}).get("intent_envelope") or {}
    if (preflight.get("execution_mode", {}).get("read_only") or route_minimum_effect(route.get("command", "")) == "read"
            or not envelope.get("schema_valid") or not envelope.get("envelope_present")
            or envelope.get("failures") or envelope.get("effective_effect") not in
            {"local_write", "git_write", "external_write", "destructive"}):
        raise ValueError("task continuation needs an admitted writable scope")
    capsule_path = capsule_path_for_evidence(evidence)
    _require_local_path(project, capsule_path)
    capsule = read_execution_capsule(capsule_path)
    if validate_execution_capsule(capsule, project, Path(preflight["rules"]), evidence, route):
        raise ValueError("task continuation capsule is invalid")
    return {"evidence": relative.as_posix(), "request": request_fingerprint(preflight.get("request_intake") or {}),
            "capsule": hashlib.sha256(capsule_path.read_bytes()).hexdigest()}


def validate_task(project: Path, identity: dict, packet: dict, binding: dict) -> None:
    run_id = str(packet.get("source_run_id") or "")
    _validate_packet(packet, project, run_id, identity["runtime"], str(packet.get("message_id") or ""))
    if packet["kind"] != "task" or _expired(packet, datetime.now(timezone.utc)):
        raise ValueError("only a live execution-bound task can continue")
    source = project_state_dir_target(project) / "runs" / run_id / "preflight.json"
    _require_local_path(project, source)
    _require_local_path(project, capsule_path_for_evidence(source))
    expected = hashlib.sha256(f"{run_id}/preflight.json".encode()).hexdigest()
    preflight = read_json_object(source)
    if (packet["evidence_fingerprint"] != expected
            or request_fingerprint(preflight.get("request_intake") or {}) != binding["request"]):
        raise ValueError("message is outside the current authorized request")
    if validate_execution_capsule(read_execution_capsule(capsule_path_for_evidence(source)), project,
                                  Path(preflight["rules"]), source, preflight["route"]):
        raise ValueError("message source capsule is invalid")


def validate_completion_binding(project: Path, identity: dict, binding: dict) -> None:
    """Validate a receipt against its enrolled run, without resuming that run."""
    relative = Path(str(binding.get("evidence") or ""))
    evidence = project_state_dir_target(project) / "runs" / relative
    if (relative.is_absolute() or evidence.name != "preflight.json"
            or not is_run_local_continuation_evidence(project, evidence)):
        raise ValueError("task completion needs a valid run-local evidence binding")
    _require_local_path(project, evidence)
    run = registered_run(project, evidence)
    if run is None or run.get("run_id") != evidence.parent.name:
        raise ValueError("task completion bound run is missing")
    if run.get("state") not in {*ACTIVE_RUN_STATES, "interrupted", "completed"}:
        raise ValueError(f"task completion unavailable for bound run state: {run.get('state')}")
    preflight = read_json_object(evidence)
    if Path(str(preflight.get("project") or "")).resolve() != project.resolve():
        raise ValueError("task completion project binding has changed")
    if not same_runtime_session(preflight.get("runtime_session"), identity,
                                resume_generation=int(run.get("resume_generation") or 0)):
        raise ValueError("task completion session binding is missing or stale")
    if (request_fingerprint(preflight.get("request_intake") or {}) != binding.get("request")
            or run.get("request_fingerprint") != binding.get("request")):
        raise ValueError("task completion request binding has changed")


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
    """Worker and sub-run evidence can move a claim, so ``resolve_runtime_evidence`` keeps those."""
    return NativeProbe.available() and not any(
        os.environ.get(name) for name in (WORKER_EVIDENCE_ENV, "MORU_SUB_RUN_EVIDENCE"))


def _claimed_run(project: Path, claim: object, identity: dict) -> tuple[bool, Path | None]:
    """Whether a native claim is proven, and the run it names if any."""
    if claim is None:
        return True, None
    evidence = claimed_evidence_path(project, claim)
    if evidence is None or not same_runtime_session(read_json_object(evidence).get("runtime_session"), identity):
        return False, None
    return True, evidence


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
    proven, evidence = _claimed_run(project, reply["claim"], identity)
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
        proven, evidence = _claimed_run(project, row["claim"], identity)
        if proven:
            found[root] = StopContext(evidence, waits), row["edits"]
    return found


def stop_signal_ready(payload: dict, identity: dict, context: StopContext | None = None) -> bool:
    """User stops and approval waits outrank both active and finished work reminders."""
    if payload.get("stop_hook_active") or any(payload.get(key) for key in
            ("user_interrupted", "interrupted", "approval_pending", "waiting_for_approval")):
        return False
    if payload.get("stop_reason") not in (None, "", "end_turn", "completed"):
        return False
    if context is not None:
        return not context.approval_pending
    directory = _review_directory()
    paths = ordered_paths(directory, "*.json") if directory.exists() else []
    if len(paths) > 128:
        return False
    return not any(_awaits_review(read_json_object(path), identity["session_id"]) for path in paths)


def stop_ready(payload: dict, identity: dict, project: Path, *, independent_work: bool = False,
               context: StopContext | None = None) -> bool:
    if not stop_signal_ready(payload, identity, context):
        return False
    evidence = resolve_runtime_evidence(project, identity) if context is None else context.evidence
    if evidence is None:
        return False
    from agent_continuation_store import continuation_path, read_continuation_packet
    packet = read_continuation_packet(project, continuation_path(project, evidence.parent.name)).get("packet") or {}
    work = packet.get("work") or {}
    partial = independent_work and packet.get("phase") in {"scoped", "acting", "verifying", "reviewing"} and work.get("remaining_work")
    if (packet.get("phase") == "blocked" or (work.get("blockers") and not partial)
            or (packet.get("checkpoint") or {}).get("mutation_pending") is not None):
        return False
    return True
