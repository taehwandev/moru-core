"""Identify the runtime session that produced a piece of lifecycle evidence.

Lifecycle evidence files live in the project and are shared by every runtime, so
their presence alone never proves what happened in the session reading them. The
Claude gates need that distinction: `start` must have run in *this* session
before edits, and `finish` must have run in *this* session before it ends.
Stamping the session into the evidence keeps the hooks that write it the only
producers of that proof, and leaves the gates read-only.

A runtime that exposes no session id records nothing. Gates treat that as "not
this session", which fails closed rather than silently accepting foreign
evidence.
"""

from __future__ import annotations


import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from agent_run_owner import process_owner
from agent_runtime_identity import STRICT_SESSION_ENV_VARS, SESSION_ENV_VARS, detect_runtime
from agent_repository_checkouts import (
    checkout_keeps_unfinished_work,
    checkouts_with_run_state,
)
from agent_run_states import (
    ACTIVE_RUN_STATES,
    SUPERSEDABLE_RUN_STATES,
    TRANSFER_CANCELLABLE_RUN_STATES,
)
from agent_registry_read import (
    active_run_bindings, active_runs, claimed_evidence_path, completed_session_matches, latest_run_id,
    registered_evidence_candidates, registered_session_matches,
)
from agent_state_read import evidence_binding_key, read_json_object
from agent_worker_evidence import is_isolated_worker_evidence
from support.global_state import project_state_dir_target

RUNTIME_ALIASES = {
    "agy": "antigravity",
}
WORKER_EVIDENCE_ENV = "MORU_WORKER_EVIDENCE"
RUN_ID_LENGTH = 32
# The Claude Stop gate reads these; it keeps its own copy of the directory name
# rather than importing this module, which costs it 17.7ms it runs on every turn.
SESSION_MARKER_DIR = "claude-pretool-gate"
FINISHED_SUFFIX = ".finished"
SETTLED_SUFFIX = ".settled"

_CLI_SESSION_OVERRIDE: dict[str, str] | None = None


def cancel_active_run_if_current(*args, **kwargs):
    """Defer the transaction owner import until a session actually settles work."""
    from agent_run_registry import cancel_active_run_if_current as cancel
    return cancel(*args, **kwargs)


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_session_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "next-session-resolution-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _normalize_runtime_name(value: object) -> str:
    cleaned = str(value or "").strip().lower()
    return RUNTIME_ALIASES.get(cleaned, cleaned)


@contextmanager
def cli_runtime_session_scope(session_id: str = "", runtime: str = "") -> Iterator[None]:
    """Accept a CLI ID for this runtime when it does not have a strict native ID."""

    global _CLI_SESSION_OVERRIDE
    cleaned_session_id = str(session_id or "").strip()
    detected, native_id = detect_runtime()
    requested_runtime = _normalize_runtime_name(runtime)
    blocked = not cleaned_session_id or bool(native_id and (
        detected in {"codex", "claude"} or (requested_runtime and requested_runtime != detected)
    ))
    cleaned_runtime = "" if blocked else (requested_runtime or detected or "cli")
    admit = _exact_session_policy(
        {
            "kind": "cli_scope_admit",
            "session_id": str(session_id or ""),
            "requested_runtime": str(runtime or ""),
            "detected_runtime": detected,
            "native_session_id": native_id,
        },
        {"apply": not blocked, "runtime": cleaned_runtime, "session_id": "" if blocked else cleaned_session_id},
    )
    if not admit["apply"]:
        yield
        return
    previous = _CLI_SESSION_OVERRIDE
    _CLI_SESSION_OVERRIDE = {
        "runtime": admit["runtime"],
        "session_id": admit["session_id"],
    }
    try:
        yield
    finally:
        _CLI_SESSION_OVERRIDE = previous


def runtime_session() -> dict[str, str]:
    runtime, value = detect_runtime()
    if _CLI_SESSION_OVERRIDE is not None and not (runtime in {"claude", "codex"} and value):
        return dict(_CLI_SESSION_OVERRIDE)
    return {"runtime": runtime, "session_id": value} if value else {}


def same_runtime_session(
    bound: object,
    identity: object,
    *,
    resume_generation: int | None = None,
) -> bool:
    """Whether a recorded binding names ``identity``'s runtime session.

    A resume claim re-stamps the binding with its ``resume_generation``, so the
    recorded dict stops being equal to the bare ``runtime_session()`` identity
    even though it still names the same session. Comparing whole dicts made a
    run the session had just resumed read as "a different session" to every
    later check -- a start with ``--continue-from`` from that run was refused.
    Generation freshness is a separate question; a caller holding the registry
    record passes its generation so a stale stamp still fails.
    """

    if not isinstance(bound, dict) or not isinstance(identity, dict):
        return False
    runtime = _normalize_runtime_name(identity.get("runtime"))
    bound_runtime = _normalize_runtime_name(bound.get("runtime"))
    session_id = identity.get("session_id")
    if not runtime or not session_id:
        return False
    if bound.get("session_id") != session_id:
        return False
    if bound_runtime != runtime and "cli" not in {bound_runtime, runtime}:
        return False
    if resume_generation is None:
        return True
    return bound.get("resume_generation", 0) == resume_generation


def recorded_session_id(payload: object) -> str:
    """Read back a session id stamped by `runtime_session()`."""
    if not isinstance(payload, dict):
        return ""
    session = payload.get("runtime_session")
    if not isinstance(session, dict):
        return ""
    recorded = session.get("session_id")
    return recorded if isinstance(recorded, str) else ""


def record_session_close(project: Path, session: object, suffix: str) -> None:
    """Leave a per-session record that this session closed its work here.

    The shared lifecycle files -- `finish.json`, a run's `cancel.json` -- are one
    file per project, so a later run of any kind overwrites them and erases the
    proof that *this* session closed. Stamping the session inside them was not
    enough; the record has to be one a later run cannot clobber, which is what
    the per-session name buys.

    A malformed session, or a filesystem that refuses the write, records
    nothing. The gate reading these treats an absent marker as "not closed",
    which blocks a session that did close rather than releasing one that did
    not.
    """

    session_id = session.get("session_id") if isinstance(session, dict) else session
    if not isinstance(session_id, str):
        return
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
    marker_name = _exact_session_policy(
        {
            "kind": "continuation_path_and_marker",
            "subkind": "close_marker_name",
            "session_id": session_id,
            "suffix": suffix,
        },
        {"marker_name": (safe + suffix) if safe else ""},
    )["marker_name"]
    if not marker_name:
        return
    marker = project_state_dir_target(Path(project)) / SESSION_MARKER_DIR / marker_name
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("", encoding="utf-8")
    except OSError:
        pass


def is_run_local_continuation_evidence(
    project: Path, evidence: Path | None
) -> bool:
    """Return whether an evidence file can own a run-local continuation packet."""

    if evidence is None:
        return False
    try:
        relative = evidence.resolve().relative_to(
            project_state_dir_target(project.resolve()) / "runs"
        )
    except (OSError, ValueError):
        return False
    parts = relative.parts
    eligible = (
        len(parts) == 2
        and len(parts[0]) == RUN_ID_LENGTH
        and all(character in "0123456789abcdef" for character in parts[0])
        and bool(parts[1])
    )
    return _exact_session_policy(
        {
            "kind": "continuation_path_and_marker",
            "subkind": "continuation_rel_parts",
            "parts": list(parts),
        },
        {"eligible": eligible},
    )["eligible"]


def resolve_runtime_evidence(
    project: Path,
    session: dict[str, str] | None = None,
    states: "frozenset[str] | None" = None,
    *,
    latest_of_several: bool = False,
) -> Path | None:
    """Resolve one exact run, rebinding a Control-prepared sub-run preflight once.

    A fresh Codex, Antigravity or Grok HQ sub run picks its own session id, so
    Moru Control bound its preflight to a placeholder before start. When this
    session matches no active run, agent_sub_run_rebind may move that exact
    evidence (same project and cwd, never another repo's) to this session once;
    the lookup then runs again and still needs an exact active binding.
    """

    found = _resolve_runtime_evidence(project, session, states, latest_of_several=latest_of_several)
    if states is not None:
        return found
    identity = session or runtime_session()
    runtime = str(identity.get("runtime") or "")
    session_id = str(identity.get("session_id") or "")
    if not runtime or not session_id:
        return found
    from agent_sub_run_rebind import adopt_sub_run_owner_for_session, rebind_sub_run_evidence

    if found is None:
        if rebind_sub_run_evidence(project, runtime, session_id, normalize=_normalize_runtime_name) is None:
            return None
        return _resolve_runtime_evidence(project, session, states, latest_of_several=latest_of_several)
    if os.environ.get("MORU_SUB_RUN_EVIDENCE"):
        adopt_sub_run_owner_for_session(project, found, runtime, session_id, normalize=_normalize_runtime_name)
    return found


def _resolve_runtime_evidence(
    project: Path,
    session: dict[str, str] | None = None,
    states: "frozenset[str] | None" = None,
    *,
    latest_of_several: bool = False,
) -> Path | None:
    """Resolve one exact run in ``states`` from its runtime session binding.

    The registry intentionally stores no local path.  Continuation-capable runs
    use their opaque run id as the directory name.  Other project-local evidence
    is discovered only by the registry's safe basename below ``.moru`` and then
    verified against the exact registry evidence key.  No timestamp ordering or
    newest-file selection participates in the decision.  The launcher-issued
    worker evidence path narrows an isolated worker to its own claim.  Without
    that binding, worker evidence is outside the parent session's candidate
    scope.

    ``states`` defaults to the active set.  Resolution is otherwise identical,
    so a caller that needs a settled run's evidence gets the same exact binding
    rather than a looser scan.

    ``latest_of_several`` chooses the latest match only for settled-state
    questions. Active claims are never chosen by age: multiple matches require
    exactly one recorded owner matching this process. Multiple claims of that
    owner remain ambiguous; live peers sharing a session retain their own runs.
    """

    project = project.resolve()
    identity = session or runtime_session()
    runtime = str(identity.get("runtime") or "")
    session_id = str(identity.get("session_id") or "")
    if not runtime or not session_id:
        return None
    bindings = (
        active_run_bindings(project)
        if states is None
        else active_run_bindings(project, states)
    )
    if not bindings:
        return None
    worker_scope, worker_evidence = _worker_evidence_scope(project)
    matches = None if worker_scope else registered_session_matches(
        project, bindings, runtime=runtime, session_id=session_id,
    )
    if matches is None:
        matches = _compatible_session_matches(
            project, bindings, runtime, session_id, worker_scope, worker_evidence
        )
    if latest_of_several and matches:
        return max(matches, key=_evidence_mtime)
    if len(matches) > 1 and (states is None or states <= TRANSFER_CANCELLABLE_RUN_STATES):
        # A shared runtime session id is not process ownership. Only an exact
        # current owner can disambiguate concurrent active peers; duplicate
        # claims of that same owner remain ambiguous.
        owner = process_owner()
        owned = [candidate for candidate in matches
                 if owner and bindings[evidence_binding_key(project, candidate)].get("owner") == owner]
        if len(owned) == 1:
            return owned[0]
    return matches[0] if len(matches) == 1 else None


_REAL_RESOLVE_RUNTIME_EVIDENCE = resolve_runtime_evidence


def launcher_binding_decides_run() -> bool:
    """Worker and sub-run evidence can move a claim, so only ``resolve_runtime_evidence`` may follow those."""
    return any(os.environ.get(name) for name in (WORKER_EVIDENCE_ENV, "MORU_SUB_RUN_EVIDENCE"))


def proven_claim(project: Path, claim: object, identity: dict) -> tuple[bool, Path | None]:
    """Whether a native snapshot's active claim is proven, and the run it names if any."""
    if claim is None:
        return True, None
    evidence = claimed_evidence_path(project, claim)
    if evidence is None or not same_runtime_session(read_json_object(evidence).get("runtime_session"), identity):
        return False, None
    return True, evidence


def resolve_followup_evidence(
    project: Path,
    session: dict[str, str],
    paused_states: "frozenset[str]",
) -> tuple[str, Path | None]:
    """Single-pass followup lookup: ('blocked', None), ('completed', path), or ('none', None)."""
    project = project.resolve()
    runtime = str(session.get("runtime") or "")
    session_id = str(session.get("session_id") or "")
    if not runtime or not session_id:
        return ("none", None)
    all_states = ACTIVE_RUN_STATES | paused_states | frozenset({"completed"})
    bindings = active_run_bindings(project, all_states)
    if not bindings:
        return ("none", None)
    worker_scope, worker_evidence = _worker_evidence_scope(project)
    matches = None if worker_scope else registered_session_matches(
        project, bindings, runtime=runtime, session_id=session_id,
    )
    if matches is None:
        matches = _compatible_session_matches(
            project, bindings, runtime, session_id, worker_scope, worker_evidence
        )
    if not matches:
        return ("none", None)
    active_matches: list[Path] = []
    paused_matches: list[Path] = []
    completed_matches: list[tuple[int, Path, float]] = []
    match_rows: list[dict[str, Any]] = []
    owner_cached: dict[str, Any] | None = None
    for idx, candidate in enumerate(matches):
        run = bindings.get(evidence_binding_key(project, candidate))
        state = str((run or {}).get("state") or "")
        owner_matches = False
        if state in ACTIVE_RUN_STATES:
            active_matches.append(candidate)
            if owner_cached is None:
                owner_cached = process_owner()
            owner_matches = bool(owner_cached and (run or {}).get("owner") == owner_cached)
        elif state in paused_states:
            paused_matches.append(candidate)
        mtime = _evidence_mtime(candidate) if state == "completed" else None
        if state == "completed":
            completed_matches.append((idx, candidate, mtime if mtime is not None else float("-inf")))
        match_rows.append({
            "state": state, "owner_matches": owner_matches,
            "mtime": None if (mtime is None or mtime == float("-inf")) else mtime,
        })
    if len(active_matches) == 1 or (len(active_matches) > 1 and sum(1 for r in match_rows if r["owner_matches"]) == 1) or paused_matches:
        expected_followup: dict[str, Any] = {"status": "blocked", "selected_index": None}
    elif completed_matches:
        best_idx = max(completed_matches, key=lambda triple: triple[2])[0]
        expected_followup = {"status": "completed", "selected_index": best_idx}
    else:
        expected_followup = {"status": "none", "selected_index": None}
    verdict = _exact_session_policy(
        {"kind": "select_followup", "paused_states": sorted(paused_states), "matches": match_rows},
        expected_followup,
    )
    if verdict["status"] == "completed" and verdict["selected_index"] is not None:
        return ("completed", matches[verdict["selected_index"]])
    return (verdict["status"], None)


def _binding_coverage(bindings, parent, isolated):
    """An incomplete scan is sufficient only if every active key was seen."""
    from support.native_probe_transport import NativeProbe

    expected = {"covered": parent | isolated == set(bindings)}
    if not 1 <= len(bindings) <= 1024:
        return expected["covered"]
    try:
        if NativeProbe.available():
            # Both sets are already restricted to registered keys.
            payload = {
                "count": len(bindings),
                "parent": [i for i, key in enumerate(bindings) if key in parent],
                "isolated": [i for i, key in enumerate(bindings) if key in isolated],
            }
            reply = NativeProbe.request("--completion-probe", "next-binding-coverage", payload)
            if _same_json(reply, expected):
                return reply["covered"]
    except (OSError, RuntimeError, ValueError):
        pass
    return expected["covered"]


def _compatible_session_matches(
    project: Path, bindings: dict[str, dict], runtime: str, session_id: str,
    worker_scope: bool, worker_evidence: Path | None,
) -> tuple[Path, ...]:
    if worker_scope:
        if worker_evidence is None:
            return ()
        candidates: tuple[Path, ...] = (worker_evidence,)
        out_of_scope: tuple[Path, ...] = ()
        complete = True
    else:
        candidates, out_of_scope, complete = _parent_evidence_candidates(
            project, bindings
        )
    matches: list[Path] = []
    resolved_keys: set[str] = set()
    for candidate in candidates:
        key = evidence_binding_key(project, candidate)
        run = bindings.get(key)
        if run is None:
            continue
        resolved_keys.add(key)
        if not _session_binding_matches(
            candidate, run, runtime=runtime, session_id=session_id
        ):
            continue
        matches.append(candidate)
    # Isolated worker evidence is deliberately outside the parent's candidate
    # scope, but its claim is still accounted for here. Otherwise an active
    # worker binding could never be resolved, and the completeness rule below
    # would deny the parent for every incomplete scan.
    isolated_keys = {
        key
        for key in (evidence_binding_key(project, path) for path in out_of_scope)
        if key in bindings
    }
    # A file the scan missed can only add a match through an active binding
    # key. Once every active key already has its file, no unseen file can
    # change the decision; until then an incomplete scan must fail closed so a
    # skipped subtree cannot hide the second claim the single-match rule exists
    # to catch.
    if not complete and not _binding_coverage(bindings, resolved_keys, isolated_keys):
        return ()
    return tuple(matches)


def resolve_owned_runtime_evidence(
    project: Path,
    states: "frozenset[str] | None" = None,
    *,
    latest_of_several: bool = False,
) -> Path | None:
    """Resolve a CLI-session run owned by the current process when no session env var exists."""

    if runtime_session() or os.environ.get(WORKER_EVIDENCE_ENV, "").strip():
        return None
    owner = process_owner()
    if not owner:
        return None
    project = project.resolve()
    bindings = (
        active_run_bindings(project)
        if states is None
        else active_run_bindings(project, states)
    )
    if not bindings:
        return None
    owned_bindings = {key: run for key, run in bindings.items() if run.get("owner") == owner}
    candidates = _candidate_paths(project, owned_bindings, prefer_native=True)
    env_runtimes = {name for name, _ in STRICT_SESSION_ENV_VARS}
    matches: list[Path] = []
    for candidate in candidates:
        key = evidence_binding_key(project, candidate)
        run = bindings.get(key)
        if run is None or run.get("owner") != owner:
            continue
        payload = _read_object(candidate)
        recorded = payload.get("runtime_session")
        if not isinstance(recorded, dict):
            continue
        recorded_runtime = str(recorded.get("runtime") or "").strip()
        recorded_sid = str(recorded.get("session_id") or "").strip()
        if not recorded_runtime or not recorded_sid or recorded_runtime in env_runtimes:
            continue
        if not same_runtime_session(
            recorded,
            {"runtime": recorded_runtime, "session_id": recorded_sid},
            resume_generation=int(run.get("resume_generation") or 0),
        ):
            continue
        matches.append(candidate)
    if len(matches) < 2 or len(matches) > 1024:
        if latest_of_several and matches:
            return max(matches, key=_evidence_mtime)
        return matches[0] if len(matches) == 1 else None
    times = [_evidence_mtime(path) for path in matches] if latest_of_several else None
    index = _owned_evidence_index(len(matches), times)
    return matches[index] if index is not None else None


def _owned_evidence_index(count: int, times: list[float] | None) -> int | None:
    from support.native_probe_transport import NativeProbe

    expected = 0 if count == 1 else None
    if times:
        expected = max(range(count), key=times.__getitem__)
    if NativeProbe.available():
        # Null collection means unique-only. Null entries represent unreadable files.
        stamps = None if times is None else [None if t == float("-inf") else t for t in times]
        reply = NativeProbe.request("--completion-probe", "next-owned-evidence",
                                    {"count": count, "mtimes": stamps})
        if _same_json(reply, {"index": expected}):
            return reply["index"]
    return expected


def _evidence_mtime(path: Path) -> float:
    """Sort key for settled evidence; an unreadable file sorts oldest."""
    try:
        return path.stat().st_mtime
    except OSError:
        return float("-inf")


def same_checkout_failed_run_with_work(project: Path) -> str | None:
    """Return this session's latest failed run in ``project`` if unfinished work remains.

    A fresh unlinked ``start`` in the same dirty checkout must not silently
    supersede a failed run and adopt its diff without preserving the failure
    record or re-verifying; recovery belongs in the failed run itself or an
    explicit ``--continue-from`` continuation.
    """

    identity = runtime_session()
    runtime = str(identity.get("runtime") or "")
    session_id = str(identity.get("session_id") or "")
    if not runtime or not session_id or os.environ.get(WORKER_EVIDENCE_ENV, "").strip():
        return None
    own = project.resolve()
    matches = _session_runs_in(own, frozenset({"failed"}), runtime=runtime, session_id=session_id)
    if not matches:
        return None
    _latest_path, latest_run = max(matches, key=lambda pair: _evidence_mtime(pair[0]))
    run_id = str(latest_run.get("run_id") or "")
    if not run_id:
        return None
    return run_id if checkout_keeps_unfinished_work(own, run_id, include_untracked=True) else None


def settle_superseded_session_runs(
    project: Path,
    *,
    keep_run_id: str,
    new_request: bool = False,
    preserved: "list[str] | None" = None,
    failed: "list[str] | None" = None,
) -> list[str]:
    """Cancel this session's earlier unfinished runs so one claim stays resolvable.

    The single-match rule above returns a path only when exactly one active run
    matches the session, so every run an agent starts and then abandons denies
    the next edit: the agent blocks itself with its own leaked claims. The
    registry's stale sweep cannot clear them either, because it deliberately
    protects a run whose owning process is still alive -- and an agent's
    abandoned run is owned by the very process still working. Starting again in
    the same session is the moment that supersedes the earlier claims, so it is
    the one place their intent is known well enough to settle them.

    ``new_request`` also settles abandoned runs in sibling checkouts. A run
    the Stop hook interrupted, or one whose finish failed, may otherwise be
    reclaimed on publication there. Active sibling claims remain
    independent: a shared session can work in several checkouts concurrently,
    including from Claude subagents. Left alone, an abandoned
    run in the main checkout was reclaimed by the pre-tool gate on the
    session's next publication there and refused it as "still open", with no
    close path short of editing the registry by hand. A continuation or resume
    is not a new request: it keeps the narrower same-checkout active-claim
    settle, which still settles an active predecessor action but never a paused
    or failed run it continues. `reconcile_required` is never settled here.

    They are `cancelled` rather than `failed`: a superseded run owes no recovery
    work, and a settled state is what stops it from collecting further evidence.
    A run settled from `failed` keeps that on its record
    (``superseded_from_state``) and its id goes to ``failed`` for the caller to
    report, so the new request does not hide the earlier failure.
    Cancelling touches no file, so uncommitted changes and the continuation
    packet stay where they are; ``preserved`` receives the id of each settled
    run whose checkout still holds such work, for the caller to report.
    Cancellation is conditional under the registry lock: if the candidate has
    already finished, its resume generation changed, or a new run adopted its
    id since discovery, that newer state wins and the run is not reported as
    settled here.

    Isolated worker runs are untouched in both directions. A worker's claim is
    legitimately open while its parent's claim is too, so settling either from
    the other's start would break the handoff that worker evidence exists to
    support. Worker files already fall outside the candidate scan, and a start
    running as a worker returns before settling anything.
    """

    identity = runtime_session()
    runtime = str(identity.get("runtime") or "")
    session_id = str(identity.get("session_id") or "")
    if not runtime or not session_id or not keep_run_id:
        return []
    if os.environ.get(WORKER_EVIDENCE_ENV, "").strip():
        return []
    states = SUPERSEDABLE_RUN_STATES if new_request else ACTIVE_RUN_STATES
    own = project.resolve()
    checkouts = [own, *(checkouts_with_run_state(project) if new_request else ())]
    keep = frozenset({keep_run_id})
    # The same request in another checkout is a transfer, not a supersession:
    # `cancel --replacement-evidence` settles that run once this one completes,
    # with the receipt a bare cancellation here would not leave.
    transfer = _request_fingerprint(own, keep_run_id) if new_request else ""
    settled: list[str] = []
    for checkout in checkouts:
        checkout_states = states if checkout == own else states - ACTIVE_RUN_STATES
        for run_id, prior_state in _settle_session_runs_in(
            checkout, keep, checkout_states, runtime=runtime, session_id=session_id,
            superseded_by=keep_run_id,
            transfer_fingerprint=transfer if checkout != own else "",
            preserve_dirty_failed=(checkout == own),
        ):
            settled.append(run_id)
            if failed is not None and prior_state == "failed":
                failed.append(run_id)
            keeps_work = checkout_keeps_unfinished_work(checkout, run_id)
            if preserved is not None and keeps_work:
                preserved.append(run_id)
            # The Stop gate reads only per-session close markers. A run replaced
            # from another checkout gets neither a finish nor `cancel`, so a
            # checkout it left clean stayed armed and the gate asked for a
            # finish that could never pass there. Work left behind keeps it armed.
            if checkout != own and not keeps_work:
                record_session_close(checkout, session_id, SETTLED_SUFFIX)
    return settled


def _settle_session_runs_in(
    project: Path,
    keep: "frozenset[str]",
    states: "frozenset[str]",
    *,
    runtime: str,
    session_id: str,
    superseded_by: str,
    transfer_fingerprint: str = "",
    preserve_dirty_failed: bool = False,
) -> list[tuple[str, str]]:
    """Settle this session's runs in ``states`` recorded in one checkout.

    Returns ``(run_id, state settled from)`` for each run cancelled here.
    """

    settled: list[tuple[str, str]] = []
    for candidate, run in _session_runs_in(
        project, states, runtime=runtime, session_id=session_id
    ):
        run_id = str(run.get("run_id") or "")
        if not run_id or run_id in keep:
            continue
        if transfer_fingerprint and run.get("request_fingerprint") == transfer_fingerprint:
            continue
        if (
            preserve_dirty_failed
            and run.get("state") == "failed"
            and checkout_keeps_unfinished_work(project, run_id, include_untracked=True)
        ):
            continue
        try:
            cancelled = cancel_active_run_if_current(
                project,
                candidate,
                run_id=run_id,
                expected_resume_generation=int(run.get("resume_generation") or 0),
                expected_started_at=str(run.get("started_at") or ""),
                states=states,
                superseded_by=superseded_by,
            )
        except (OSError, RuntimeError, TypeError, ValueError):
            # One unsettleable claim must not stop the others: leaving the rest
            # active is what reproduces the block this exists to prevent.
            continue
        if cancelled is None:
            continue
        settled.append((run_id, str(cancelled.get("superseded_from_state") or "")))
    return settled


def completed_session_evidence(project: Path, identity: dict[str, str]) -> list[Path]:
    """All exactly bound completed runs, so a newer run cannot hide older debt."""
    worker_scope, _ = _worker_evidence_scope(project)
    if worker_scope:
        selected = resolve_runtime_evidence(project, identity, frozenset({"completed"}), latest_of_several=True)
        return [selected] if selected else []
    if not identity.get("runtime") or not identity.get("session_id"):
        return []
    matches = completed_session_matches(project, runtime=identity["runtime"], session_id=identity["session_id"])
    if matches is not None:
        return matches
    return [path for path, _ in _session_runs_in(
        project, frozenset({"completed"}), runtime=identity["runtime"], session_id=identity["session_id"])]


def _session_runs_in(
    project: Path,
    states: "frozenset[str]",
    *,
    runtime: str,
    session_id: str,
) -> list[tuple[Path, dict[str, Any]]]:
    """This session's runs in ``states`` recorded in one checkout, with their evidence."""

    bindings = active_run_bindings(project, states)
    candidates = _candidate_paths(project, bindings, prefer_native=states == {"completed"})
    found: list[tuple[Path, dict[str, Any]]] = []
    for candidate in candidates:
        run = bindings.get(evidence_binding_key(project, candidate))
        if run is not None and _session_binding_matches(
            candidate, run, runtime=runtime, session_id=session_id
        ):
            found.append((candidate, run))
    return found


def _candidate_paths(
    project: Path, bindings: dict[str, dict], *, prefer_native: bool,
) -> tuple[Path, ...]:
    """Use the captured claims only, replaying the original scan on a probe miss."""
    evidence_names = {
        str(run.get("evidence_name") or "")
        for run in bindings.values()
        if _safe_evidence_name(run)
    }
    if not evidence_names:
        return ()
    if prefer_native:
        candidates = registered_evidence_candidates(project, bindings)
        if candidates is not None and {
            evidence_binding_key(project, candidate) for candidate in candidates
        } == bindings.keys():
            return tuple(sorted(candidates))
    candidates, _out_of_scope, _complete = _runtime_evidence_candidates(project, evidence_names)
    return candidates


# A session's own runs the pre-tool gate would resume: paused by a turn
# boundary, or left by a failed finish. `reconcile_required` is never settled.
PAUSED_SESSION_RUN_STATES = frozenset({"interrupted", "blocked", "failed"})


def settle_paused_runs_finished_later(
    project: Path, *, runtime: str, session_id: str
) -> list[tuple[str, str]]:
    """Settle this session's paused runs in ``project`` that a later finish superseded.

    Start settles a session's paused and failed runs only when it admits a new
    request. A run left paused in the main checkout survives a continuation
    started in a linked worktree, and once that later run finished and merged,
    the session's next publication from the main checkout had the pre-tool gate
    resume the old run and refuse as "still open", with no close path short of
    editing the registry. A completed run of the same session that *started*
    after the paused run last changed shows the session moved on and finished
    later work, so the paused run is cancelled as superseded by it, through the
    same conditional registry transaction start uses (``superseded_from_state``
    is kept, ownership rules unchanged). A run updated after that finish began
    is later work in its own right and stays resumable; other sessions',
    workers' and active runs are never touched.

    Returns ``(settled run id, superseding run id)`` pairs.
    """

    if not runtime or not session_id or os.environ.get(WORKER_EVIDENCE_ENV, "").strip():
        return []
    own = project.resolve()
    paused = _session_runs_in(own, PAUSED_SESSION_RUN_STATES, runtime=runtime, session_id=session_id)
    if not paused:
        return []
    finished = [
        run
        for checkout in (own, *checkouts_with_run_state(own))
        for _candidate, run in _session_runs_in(
            checkout, frozenset({"completed"}), runtime=runtime, session_id=session_id
        )
        if _utc_time(run.get("started_at")) is not None and run.get("run_id")
    ]
    if not finished:
        return []
    latest = max(finished, key=lambda run: _utc_time(run.get("started_at")))
    latest_start = _utc_time(latest.get("started_at"))
    superseded_by_ref = str(latest["run_id"])
    paused_indexes_ref = [
        idx for idx, (_candidate, run) in enumerate(paused)
        if _utc_time(run.get("updated_at")) is not None
        and str(run.get("run_id") or "")
        and latest_start > _utc_time(run.get("updated_at"))
    ]
    plan = _exact_session_policy(
        {
            "kind": "select_superseded_paused",
            "finished": [{"run_id": str(r.get("run_id") or ""), "started_at": r.get("started_at") if isinstance(r.get("started_at"), str) else None} for r in finished],
            "paused": [{"run_id": str(r.get("run_id") or ""), "updated_at": r.get("updated_at") if isinstance(r.get("updated_at"), str) else None} for _, r in paused],
        },
        {"superseded_by": superseded_by_ref, "paused_indexes": paused_indexes_ref},
    )
    superseded_by = plan["superseded_by"]
    settled: list[tuple[str, str]] = []
    for idx in plan["paused_indexes"]:
        candidate, run = paused[idx]
        run_id = str(run.get("run_id") or "")
        try:
            cancelled = cancel_active_run_if_current(
                own,
                candidate,
                run_id=run_id,
                expected_resume_generation=int(run.get("resume_generation") or 0),
                expected_started_at=str(run.get("started_at") or ""),
                states=PAUSED_SESSION_RUN_STATES,
                superseded_by=superseded_by,
            )
        except (OSError, RuntimeError, TypeError, ValueError):
            continue
        if cancelled is not None:
            settled.append((run_id, superseded_by))
    return settled


def _utc_time(value: object) -> "datetime | None":
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _request_fingerprint(project: Path, run_id: str) -> str:
    run = next((item for item in active_runs(project) if item.get("run_id") == run_id), None)
    return str((run or {}).get("request_fingerprint") or "")


def bind_resumed_runtime_session(
    *,
    project: Path,
    evidence_path: Path,
    run_id: str,
    resume_generation: int,
    runtime: str,
    session_id: str,
) -> None:
    """Bind a completed resume claim to its new runtime session and packet."""

    if resume_generation < 1 or not runtime or not session_id:
        raise ValueError("resume runtime binding requires a claimed generation and session")
    run = next(
        (
            item
            for item in active_runs(project)
            if item.get("run_id") == run_id
            and int(item.get("resume_generation") or 0) == resume_generation
        ),
        None,
    )
    candidate = _run_evidence_candidate(project, run or {})
    if (
        run is None
        or candidate is None
        or candidate.resolve() != evidence_path.resolve()
        or latest_run_id(project, candidate) != run_id
        or (run.get("owner") or {}) != (process_owner() or {})
    ):
        raise ValueError("resume runtime binding no longer owns the exact run")
    payload = _read_object(candidate)
    if not payload:
        raise ValueError("resume runtime binding evidence is unreadable")
    previous = json.loads(json.dumps(payload))
    payload["runtime_session"] = {
        "runtime": runtime,
        "session_id": session_id,
        "resume_generation": resume_generation,
    }
    # Imported here, not at module load: binding is the only caller, and these
    # three are the head of the checkpoint, capsule-state and gate-ledger
    # chains. Every resolver that only wants to find its own run -- the
    # pre-tool gate on every single tool call, among others -- was paying for
    # those chains to answer a question it never asks.
    from agent_continuation_checkpoint import write_continuation_checkpoint
    from agent_execution_capsule_state import atomic_write_json
    from agent_gate_evidence import resync_gate_evidence_ledger, bind_gate_evidence_to_capsule
    from agent_repair_ledger import (
        CONFLICT, capture_failure_checkpoint_binding,
        rebind_failure_checkpoints_after_required_doc_refresh,
    )

    repair_binding = capture_failure_checkpoint_binding(candidate)

    try:
        atomic_write_json(candidate, payload)
        resync_gate_evidence_ledger(candidate, payload)
        bind_gate_evidence_to_capsule(evidence_path=candidate, preflight=payload)
        if rebind_failure_checkpoints_after_required_doc_refresh(
            evidence_path=candidate, preflight=payload, prior_binding=repair_binding,
            required_doc_drift=bool(repair_binding),
        ) == CONFLICT:
            raise RuntimeError("resume repair binding changed during session rebind")
        rules = Path(str(payload.get("rules") or project)).resolve()
        write_continuation_checkpoint(
            project=project,
            rules=rules,
            run_id=run_id,
            kind="lifecycle",
            binding_path=candidate,
        )
    except Exception:
        rebound_repair_binding = capture_failure_checkpoint_binding(candidate)
        atomic_write_json(candidate, previous)
        resync_gate_evidence_ledger(candidate, previous)
        bind_gate_evidence_to_capsule(evidence_path=candidate, preflight=previous)
        if rebind_failure_checkpoints_after_required_doc_refresh(
            evidence_path=candidate, preflight=previous, prior_binding=rebound_repair_binding,
            required_doc_drift=bool(rebound_repair_binding),
        ) == CONFLICT:
            raise RuntimeError("resume repair binding rollback conflicted")
        raise


def rebind_recorded_runtime_session(
    *,
    project: Path,
    evidence_path: Path,
    run_id: str,
    resume_generation: int,
) -> bool:
    """Carry the evidence's own session binding across a resume claim.

    A claim advances the registry's ``resume_generation``, while the binding
    written in the evidence still names the generation it was stamped at, and
    ``_session_binding_matches`` compares the two. ``resume --last`` without
    ``--runtime`` and ``--runtime-session-id`` advanced the first and rebound
    neither, so the run stopped resolving for every later hook and for the
    pre-tool gate -- including the post-finish publication the finished-work
    allowance exists to let through. ``finish`` then settled the run, and no
    call was left that could repair the binding.

    Leaving the generation where it was is the other way to close that gap and
    is the worse one: it is the compare-and-swap token ``claim_resume`` uses so
    two claimants cannot take one run, and freezing it lets the second claim
    succeed. Re-stamping the session already recorded keeps the token and
    hands ownership to nobody -- binding the run to a *different* session still
    requires the caller to name both flags. Returns False when the evidence
    records no session to carry, which is a binding this call never had.
    """

    session = _read_object(evidence_path).get("runtime_session")
    if not isinstance(session, dict):
        return False
    runtime = str(session.get("runtime") or "")
    session_id = str(session.get("session_id") or "")
    if not runtime or not session_id:
        return False
    bind_resumed_runtime_session(
        project=project,
        evidence_path=evidence_path,
        run_id=run_id,
        resume_generation=resume_generation,
        runtime=runtime,
        session_id=session_id,
    )
    return True


def _run_evidence_candidate(project: Path, run: dict[str, Any]) -> Path | None:
    run_id = str(run.get("run_id") or "")
    name = str(run.get("evidence_name") or "")
    if not name or Path(name).name != name:
        return None
    candidate = project_state_dir_target(project.resolve()) / "runs" / run_id / name
    return (
        candidate
        if candidate.is_file()
        and is_run_local_continuation_evidence(project, candidate)
        else None
    )


def _worker_evidence_scope(project: Path) -> tuple[bool, Path | None]:
    raw = os.environ.get(WORKER_EVIDENCE_ENV, "").strip()
    if not raw:
        return False, None
    candidate = Path(raw).expanduser().absolute()
    if not is_isolated_worker_evidence(project, candidate):
        return True, None
    return True, candidate.resolve()


def _safe_evidence_name(run: dict[str, Any]) -> bool:
    name = str(run.get("evidence_name") or "")
    return bool(name) and Path(name).name == name


def _parent_evidence_candidates(
    project: Path, bindings: dict[str, dict[str, Any]]
) -> tuple[tuple[Path, ...], tuple[Path, ...], bool]:
    candidates = registered_evidence_candidates(project, bindings)
    if candidates is None:
        candidates = _registered_evidence_candidates(project, bindings)
    if candidates is not None:
        return candidates, (), True
    evidence_names = {
        str(run.get("evidence_name") or "")
        for run in bindings.values()
        if _safe_evidence_name(run)
    }
    return _runtime_evidence_candidates(project, evidence_names)


def _registered_evidence_candidates(
    project: Path, bindings: dict[str, dict[str, Any]]
) -> tuple[Path, ...] | None:
    """Skip discovery only when every claim has its exact canonical file.

    Unknown files cannot add a match once every registry key is accounted for.
    Preserve the walk's exclusions and directory-read requirement; a readable
    known file inside an execute-only directory was not a discoverable claim.
    Custom, worker, migrated, missing or otherwise unresolved claims use the
    original complete-enumeration rules instead. No authorization is cached.
    """
    state = project_state_dir_target(project)
    runs = state / "runs"
    candidates: list[Path] = []
    try:
        if runs.is_symlink() or _is_nested_checkout(runs):
            return None
        for directory in (state, runs):
            with os.scandir(directory):
                pass
        for key, run in bindings.items():
            run_id = str(run.get("run_id") or "")
            if len(run_id) != RUN_ID_LENGTH or any(c not in "0123456789abcdef" for c in run_id):
                return None
            directory = runs / run_id
            if directory.is_symlink() or _is_nested_checkout(directory):
                return None
            with os.scandir(directory):
                pass
            candidate = _run_evidence_candidate(project, run)
            if candidate is None or candidate.is_symlink():
                return None
            if evidence_binding_key(project, candidate) != key:
                return None
            candidates.append(candidate.resolve())
    except OSError:
        return None
    # Recursive discovery sorts directories; settled timestamp ties keep that
    # same order rather than inheriting registry insertion order.
    return tuple(sorted(candidates))


def _within_worker_root(filename: object, worker_root: Path) -> bool:
    """Return whether a walk error came from the isolated worker subtree."""

    if not isinstance(filename, (str, bytes, os.PathLike)):
        return False
    try:
        path = Path(os.fsdecode(filename))
    except (TypeError, ValueError, UnicodeDecodeError):
        return False
    return path == worker_root or worker_root in path.parents


def runtime_evidence_candidates(project: Path, evidence_names: set[str]) -> tuple[tuple[Path, ...], tuple[Path, ...], bool]:
    """Read-only registered evidence discovery for runtime and retention callers."""
    return _runtime_evidence_candidates(project, evidence_names)


def _runtime_evidence_candidates(
    project: Path, evidence_names: set[str]
) -> tuple[tuple[Path, ...], tuple[Path, ...], bool]:
    """Enumerate the parent session's evidence files once.

    Returns the in-scope candidates, the isolated-worker files that were found
    but stay out of the parent's scope, and whether the enumeration saw every
    place a parent candidate could be. Worker files are reported rather than
    skipped because the caller still has to account for their registry claim;
    dropping them made an active worker binding permanently unresolvable.

    ``.moru`` also holds unrelated run, worker and worktree state that a
    concurrent run creates and removes, so one unreadable or vanishing
    directory must skip that subtree rather than discard the scan -- aborting
    denied every edit over state the decision never depended on. Completeness
    is reported instead of assumed so the caller can still fail closed when a
    file the scan could not see might have changed the decision. An error
    inside the worker root never counts against it: nothing there can become a
    parent candidate, so an unreadable worker directory is not a reason to deny
    the parent session.
    """

    if not evidence_names:
        return (), (), True
    candidates: list[Path] = []
    worker_scoped: list[Path] = []
    complete = True
    project_state = project_state_dir_target(project.resolve())
    worker_root = project_state / "workers"

    def note_error(error: OSError) -> None:
        nonlocal complete
        if not _within_worker_root(error.filename, worker_root):
            complete = False

    # A linked worktree nested under `.moru` (the usual `.moru/worktrees/<name>`)
    # is a separate project with its own registry: no file inside it can carry
    # one of this project's evidence keys. Walking it anyway scanned every
    # parallel worker's whole checkout on each lookup, and a directory a
    # worker created or removed mid-walk marked the scan incomplete, which
    # denied this project's own binding.
    scan_roots = [project_state]
    migrated_state = project.resolve() / ".moru"
    migrated_runs = migrated_state / "runs"
    linked_runs = project_state / "runs"
    if (
        (migrated_state / "state-ready").is_file()
        and not migrated_state.is_symlink()
        and migrated_runs.is_dir()
        and not migrated_runs.is_symlink()
        and linked_runs.is_symlink()
        and linked_runs.resolve() == migrated_runs.resolve()
    ):
        scan_roots.append(migrated_runs)
    for scan_root in scan_roots:
        for root, directories, filenames in os.walk(
            scan_root, topdown=True, onerror=note_error, followlinks=False
        ):
            current = Path(root)
            directories[:] = sorted(
                name for name in directories if not _is_nested_checkout(current / name)
            )
            inside_worker_root = current == worker_root or worker_root in current.parents
            for filename in sorted(filenames):
                if filename not in evidence_names:
                    continue
                candidate = current / filename
                try:
                    if not candidate.is_file() or candidate.is_symlink():
                        continue
                    resolved = candidate.resolve()
                except OSError:
                    complete = False
                    continue
                if inside_worker_root:
                    worker_scoped.append(resolved)
                else:
                    candidates.append(resolved)
    return tuple(candidates), tuple(worker_scoped), complete


def _is_nested_checkout(directory: Path) -> bool:
    """Whether a directory under `.moru` is another Git checkout's root."""

    try:
        return os.path.lexists(directory / ".git")
    except OSError:
        return False


def _session_binding_matches(
    candidate: Path,
    run: dict[str, Any],
    *,
    runtime: str,
    session_id: str,
) -> bool:
    payload = _read_object(candidate)
    return same_runtime_session(
        payload.get("runtime_session"),
        {"runtime": runtime, "session_id": session_id},
        resume_generation=int(run.get("resume_generation") or 0),
    )


def _read_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}
