"""Content-free local registry for Moru Core run lifecycle state."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from agent_execution_capsule_state import atomic_write_json, read_json_object
from agent_route_state import request_fingerprint, route_fingerprint
from agent_ipc import emit_event
from agent_run_owner import (
    LIVE_OWNER_GRACE_MULTIPLIER,
    is_recorded_owner,
    owner_death_is_proven,
    owner_is_gone,
    process_owner,
)
from agent_state_lock import project_state_lock, state_lock
from support.global_state import project_state_dir_target
from agent_state_read import REGISTRY_FILENAME, registry_path, evidence_binding_key as _binding_key
from agent_run_states import (
    ACTIVE_RUN_STATES, CLAIMING_RUN_STATE, CLAIM_HOLDING_RUN_STATES,
    RUN_STATES, TRANSFER_CANCELLABLE_RUN_STATES, SUPERSEDABLE_RUN_STATES,
    LEDGER_WRITABLE_RUN_STATES, SETTLED_RUN_STATES,
)


SCHEMA_VERSION = 1
RUNS_DIR = "runs"
RUN_DIRECTORY_RE = re.compile(r"^[0-9a-f]{32}$")
# The registry's shared stale window, repeated here as a name so the owner-less
# compatibility path is bounded by the same number the sweep uses.
DEFAULT_STALE_AFTER_SECONDS = 3600
# A minute against an hour-wide staleness window: sixty refreshes of headroom
# before a run could be swept, and one registry write per minute instead of one
# per lifecycle hook.
HEARTBEAT_MIN_INTERVAL_SECONDS = 60
MAX_RUNS = 100
HQ_RUN_ID_ENV = "MORU_HQ_ATTEMPT_RUN_ID"
HQ_RUN_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def _hq_run_id_from_env() -> str | None:
    raw = os.environ.get(HQ_RUN_ID_ENV, "")
    if raw and HQ_RUN_ID_RE.fullmatch(raw):
        return raw
    return None


def register_run(
    project: Path,
    evidence_path: Path,
    route: dict[str, Any],
    request_intake: dict[str, Any] | None,
    *,
    reuse_run_id: str | None = None,
) -> dict[str, Any]:
    """Register a new run without persisting request text or local paths.

    ``reuse_run_id`` is the only way to promote a transient claim. Request
    identity does not prove caller identity, so promotion requires both the
    opaque id and current-process owner recorded by that exact claim.
    """

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        run, started = _register_locked(
            payload,
            project,
            evidence_path,
            route,
            request_intake,
            reuse_run_id=reuse_run_id,
        )
        _write_registry(path, payload)
    if started:
        _safe_event(project, "run.started", run_id=run["run_id"], state="running")
    return run


def claim_run(
    project: Path,
    evidence_path: Path,
    route: dict[str, Any],
    request_intake: dict[str, Any] | None,
    *,
    stale_after_seconds: int = 3600,
) -> dict[str, Any]:
    """Sweep, check and take an evidence path in one indivisible transaction.

    The old multi-lock sequence let concurrent starts both observe a free path.
    This transaction makes the decision and registration exclusive. The result
    includes the claimant, conflict, recovered runs, and preserved live holders.
    """

    if stale_after_seconds < 1:
        raise ValueError("stale_after_seconds must be positive")
    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        recovered, held = _sweep_stale_runs(
            payload,
            project,
            stale_after_seconds=stale_after_seconds,
            evidence_path=evidence_path,
            sweep_dead_owners=True,
        )
        refresh = _refreshable_active_run(
            payload,
            project,
            evidence_path,
            command=str(route.get("command") or "task"),
            expected_request=request_fingerprint(request_intake),
        )
        conflict = refresh is None and _has_active_binding(
            payload,
            project,
            evidence_path,
        )
        run: dict[str, Any] | None = None
        is_new = False
        if refresh is not None:
            run = _claim_active_run_for_refresh(refresh)
            is_new = True
        elif not conflict:
            run, is_new = _register_locked(
                payload,
                project,
                evidence_path,
                route,
                request_intake,
                reuse_run_id=None,
                initial_state=CLAIMING_RUN_STATE,
            )
        if recovered or run is not None:
            _write_registry(path, payload)
    for item in recovered:
        _safe_event(project, "run.recovered", run_id=str(item["run_id"]), state="failed")
    if is_new and run is not None:
        _safe_event(project, "run.claimed", run_id=run["run_id"], state=CLAIMING_RUN_STATE)
    return {"run": run, "conflict": conflict, "recovered": recovered, "held": held}


def release_run_claim(
    project: Path,
    evidence_path: Path,
    run_id: str,
    *,
    restore_refresh: bool = True,
) -> dict[str, Any] | None:
    """Release a failed start claim, restoring a preflight refresh owner."""

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        target = _reusable_run(payload, project, evidence_path, run_id)
        if target is None:
            return None
        _require_current_process_claim_owner(target)
        previous_state = str(target.pop("refresh_previous_state", "") or "")
        previous_owner = target.pop("refresh_previous_owner", None)
        target.pop("claim_owner", None)
        if (
            restore_refresh
            and previous_state in ACTIVE_RUN_STATES
            and is_recorded_owner(previous_owner)
        ):
            target["state"] = previous_state
            target["owner"] = previous_owner
        else:
            target["state"] = "cancelled"
            target.pop("owner", None)
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_registry(path, payload)
    _safe_event(project, "run.transitioned", run_id=target["run_id"], state=target["state"])
    return target


def transition_run(
    project: Path,
    evidence_path: Path,
    state: str,
    *,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """Transition a run by opaque ID, falling back to newest evidence binding."""

    if state not in RUN_STATES:
        raise ValueError(f"unsupported run state: {state}")
    if state == CLAIMING_RUN_STATE:
        raise ValueError("claiming is a creation-only run state")
    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        candidates = [
            run for run in payload["runs"] if _matches_evidence(run, project, evidence_path)
        ]
        if run_id:
            candidates = [run for run in candidates if run.get("run_id") == run_id]
        if not candidates:
            return None
        target = candidates[-1]
        current_state = str(target.get("state") or "")
        if current_state in SETTLED_RUN_STATES:
            # A completed or cancelled run is historical evidence. A late
            # lifecycle hook may still hold its preflight path, but replaying
            # that hook must not rewrite the terminal outcome.
            return target if current_state == state else None
        if target.get("state") == CLAIMING_RUN_STATE:
            _require_current_process_claim_owner(target)
            if state in ACTIVE_RUN_STATES:
                raise ValueError(
                    "a transient claim can become runtime-active only through atomic promotion"
                )
        target["state"] = state
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_registry(path, payload)
    _safe_event(project, "run.transitioned", run_id=target["run_id"], state=state)
    return target


def cancel_run(
    project: Path,
    evidence_path: Path,
    *,
    run_id: str,
    precondition: Callable[[], str | None] | None = None,
    cancellation: dict[str, Any] | None = None,
    require_owner: bool = True,
    run_precondition: Callable[[dict[str, Any]], str | None] | None = None,
) -> dict[str, Any] | None:
    """Atomically settle one still-owned, non-terminal transferred run.

    ``require_owner=False`` is for a no-change close of a run whose live
    foreign owner has gone idle or whose recorded owner is provably dead. Its
    run-aware precondition must revalidate current activity or owner death,
    identity and empty recorded scope under these locks.

    ``precondition`` is evaluated inside the registry lock and immediately
    before the state write. A caller that checked the world first and then
    asked for the transition left a window between the two, and a file created
    in it produced a cancelled run vouching for a checkout that was no longer
    clean. Returning a reason from here refuses the transition instead.

    ``cancellation`` is stored on the run itself, so the settled state and the
    reason for it become one write. The separate receipt file can then be
    rebuilt from the registry rather than being the only place the outcome
    exists.
    """

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        candidates = [
            run
            for run in payload["runs"]
            if run.get("run_id") == run_id
            and _matches_evidence(run, project, evidence_path)
        ]
        if not candidates:
            return None
        target = candidates[-1]
        stranded_claim = (
            target.get("state") == CLAIMING_RUN_STATE
            and (cancellation or {}).get("reason") == "abandoned_without_completion"
            and not require_owner
            and owner_death_is_proven(target.get("claim_owner"))
        )
        if (
            (target.get("state") not in TRANSFER_CANCELLABLE_RUN_STATES and not stranded_claim)
            or (require_owner and not _closeout_owner_matches(target))
            or (not require_owner and run_precondition is None)
        ):
            return None
        observed_run = dict(target)
        if precondition is not None and precondition() is not None:
            return None
        if run_precondition is not None and run_precondition(observed_run) is not None:
            return None
        # Staged first, settled second, and the staged state is deliberately
        # not terminal.
        #
        # A precondition that observes the filesystem cannot be made
        # simultaneous with a registry write: the observation is already past
        # when its subprocess returns, so the gap is not removable by ordering
        # however tight. Writing `cancelled` into that gap made the first write
        # a claim that could already be false, and a crash then froze the lie.
        # Writing `reconcile_required` instead makes the first write true
        # whatever happens next -- it says the run needs reconciling, which is
        # exactly what an unfinished cancellation is. A crash at any point
        # leaves the run non-terminal and owing work, never settled on a
        # checkout that was not clean.
        previous_state = target.get("state")
        previous_updated = target.get("updated_at")
        target["state"] = "reconcile_required"
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        if cancellation is not None:
            target["cancellation"] = {**cancellation, "pending": True}
        _write_registry(path, payload)
        # The second reading is what the settlement rests on, and it is the one
        # the staged state is there to survive.
        if ((precondition is not None and precondition() is not None)
                or (run_precondition is not None
                    and run_precondition(observed_run) is not None)):
            target["state"] = previous_state
            target["updated_at"] = previous_updated
            target.pop("cancellation", None)
            _write_registry(path, payload)
            return None
        target["state"] = "cancelled"
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        if stranded_claim:
            target.pop("claim_owner", None)
            target.pop("refresh_previous_state", None)
            target.pop("refresh_previous_owner", None)
        if cancellation is not None:
            target["cancellation"] = cancellation
        _write_registry(path, payload)
    _safe_event(project, "run.transitioned", run_id=run_id, state="cancelled")
    return target


def cancel_active_run_if_current(
    project: Path,
    evidence_path: Path,
    *,
    run_id: str,
    expected_resume_generation: int,
    expected_started_at: str,
    states: "frozenset[str]" = ACTIVE_RUN_STATES,
    superseded_by: str = "",
) -> dict[str, Any] | None:
    """Cancel one exact unfinished generation without overwriting a newer result.

    Session-level supersession first discovers candidates from a registry
    snapshot, then reads their evidence files. The run can finish or be rebound
    before that caller asks to cancel it, or a new run can adopt the terminal
    id. Another process can also share a runtime session id. Ownership,
    run-instance, state, and generation checks therefore belong
    in the same registry transaction as the write.

    ``states`` widens the default active set only for a caller that settles
    turn-paused or failed runs. Such a run's recorded owner is the process that
    last held it (a failed finish does not change it); when that process is
    proven dead nobody else can still be working it, so its death counts as
    ownership there. An active run keeps the strict owner match, which is what
    protects a live peer sharing the session id.
    ``superseded_by`` names the run that replaced it, a content-free run id;
    the state it was settled from is kept as ``superseded_from_state``.
    """

    if not run_id or not expected_started_at or not states <= SUPERSEDABLE_RUN_STATES:
        return None
    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        target = next(
            (
                run
                for run in payload["runs"]
                if run.get("run_id") == run_id
                and _matches_evidence(run, project, evidence_path)
            ),
            None,
        )
        if target is None:
            return None
        if target.get("state") not in states:
            return None
        if int(target.get("resume_generation") or 0) != expected_resume_generation:
            return None
        if target.get("started_at") != expected_started_at:
            return None
        same_original_owner = (
            bool(superseded_by)
            and expected_resume_generation == 0
            and _darwin_owner_predates_registration(target)
        )
        if not same_original_owner and not _closeout_owner_matches(target) and not (
            target.get("state") not in ACTIVE_RUN_STATES
            and owner_death_is_proven(target.get("owner"))
        ):
            return None
        prior_state = str(target.get("state") or "")
        target["state"] = "cancelled"
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        if superseded_by:
            target["superseded_by"] = superseded_by
            target["superseded_from_state"] = prior_state
        _write_registry(path, payload)
    _safe_event(project, "run.transitioned", run_id=run_id, state="cancelled")
    return target


# A pending closeout may revive the run that owes the work, and nothing else.
# Reviving from a settled state would resurrect a run that already reported its
# outcome, so only a run that is still active or that failed with work owed can
# come back. `claiming` is excluded because a transient claim becomes active
# only through atomic promotion.
RESUMABLE_FOR_CLOSEOUT_RUN_STATES = frozenset({*ACTIVE_RUN_STATES, "failed"})


def resume_run_for_closeout(
    project: Path,
    evidence_path: Path,
    *,
    run_id: str | None = None,
    same_runtime_session: bool = False,
) -> dict[str, Any] | None:
    """Return an unsettled run to an active state so it can finish owed work.

    Unlike ``transition_run`` this refuses a settled run and a run owned by
    another live process, so a late or replayed closeout cannot resurrect a run
    that already completed or hand one session's work to another. A runtime
    process may be replaced while its stable session id survives; that exact
    session may reclaim a proven-dead owner without turning packet-less runs
    into public continuation candidates.
    """

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        candidates = [
            run for run in payload["runs"] if _matches_evidence(run, project, evidence_path)
        ]
        if run_id:
            candidates = [run for run in candidates if run.get("run_id") == run_id]
        if not candidates:
            return None
        target = candidates[-1]
        if target.get("state") not in RESUMABLE_FOR_CLOSEOUT_RUN_STATES:
            return None
        if not _canonical_evidence_available(project, target):
            return None
        owner = target.get("owner")
        owner_matches = _closeout_owner_matches(target)
        recover_unowned = (
            not is_recorded_owner(owner)
            and same_runtime_session
            and bool(process_owner())
            and _matches_unowned_closeout_session(project, evidence_path, target)
        )
        if not owner_matches or recover_unowned:
            if not recover_unowned and not (same_runtime_session and owner_death_is_proven(owner)):
                return None
            new_owner = process_owner()
            if not new_owner:
                return None
            target["owner"] = new_owner
            target["resume_generation"] = int(target.get("resume_generation") or 0) + 1
        elif target.get("state") in ACTIVE_RUN_STATES:
            return target
        target["state"] = "resuming"
        target["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_registry(path, payload)
    _safe_event(project, "run.transitioned", run_id=target["run_id"], state="resuming")
    return target


def _matches_unowned_closeout_session(project: Path, evidence: Path, run: dict[str, Any]) -> bool:
    """Recover an absent process owner only from the exact current runtime binding."""
    from agent_runtime_session import runtime_session, same_runtime_session

    expected = project_state_dir_target(project) / "runs" / run["run_id"] / "preflight.json"
    if evidence.resolve() != expected.resolve():
        return False
    payload = read_json_object(evidence)
    return (
        payload.get("agent_run_id") == run["run_id"]
        and payload.get("project") == str(project.resolve())
        and same_runtime_session(
            payload.get("runtime_session"), runtime_session(),
            resume_generation=int(run.get("resume_generation") or 0),
        )
    )


def adopt_sub_run_owner(
    project: Path, evidence: Path, run_id: str, generation: int, *, retry_only: bool = False,
) -> int | None:
    """Advance the exact active claim authorized by the HQ handoff."""
    owner = process_owner()
    if not is_recorded_owner(owner):
        return None
    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        for run in reversed(payload["runs"]):
            if run["run_id"] != run_id or not _matches_evidence(run, project, evidence):
                continue
            current = int(run.get("resume_generation") or 0)
            if run.get("state") not in ACTIVE_RUN_STATES:
                return None
            if run.get("owner") == owner and current in (generation, generation + 1):
                return current
            if retry_only or current != generation:
                return None
            run["owner"] = owner
            run["resume_generation"] = current + 1
            run["updated_at"] = datetime.now(timezone.utc).isoformat()
            _write_registry(path, payload)
            return current + 1
    return None


def paused_run_is_owned(run: dict[str, Any]) -> bool:
    """Whether the caller holds a run a turn boundary paused.

    A paused run is outside the ledger-writable set, so the ledger ownership
    check refuses it however its owner reads -- and `blocked`/`interrupted` are
    exactly the states a stranded transfer source is found in. Owning one is
    the same question `cancel_run` asks before it settles it.
    """

    return run.get("state") in {"blocked", "interrupted"} and _closeout_owner_matches(run)


def _darwin_owner_predates_registration(run: dict[str, Any]) -> bool:
    """Recover a missing birth token only if this PID already existed at registration."""
    if sys.platform != "darwin":
        return False
    owner = run.get("owner")
    if not is_recorded_owner(owner) or owner.get("start_token") != "":
        return False
    current = process_owner()
    if current.get("pid") != owner["pid"]:
        return False
    token = re.fullmatch(r"([1-9][0-9]{0,10})-([0-9]{1,6})", current.get("start_token") or "")
    if token is None:
        return False
    try:
        birth = datetime.fromtimestamp(int(token[1]), timezone.utc).replace(microsecond=int(token[2]))
        registered = datetime.fromisoformat(run["started_at"])
        return registered.tzinfo is not None and birth < registered
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False


def _closeout_owner_matches(run: dict[str, Any]) -> bool:
    """Allow the ordinary revive only for the process that holds the run.

    Stable runtime-session recovery is handled explicitly by
    ``resume_run_for_closeout`` after proving the recorded process died.
    An unrecorded owner is treated as a match so runs written before the field
    existed stay recoverable.
    """

    owner = run.get("owner")
    if not is_recorded_owner(owner):
        return True
    return owner == process_owner()


def _registry_unreadable(path: Path) -> bool:
    """True when no state directory exists for this project.

    Acquiring the locks creates ``.moru/`` plus two lock files as a side
    effect, so a read against a directory that merely carries an opt-in
    marker planted dead runtime state in checkouts that never ran a
    lifecycle -- and that state made the directory opt in as a project
    forever. A read has nothing to serialize against when nothing exists.
    """

    return not path.parent.is_dir()


def active_runs(project: Path) -> list[dict[str, Any]]:
    path = registry_path(project)
    if _registry_unreadable(path):
        return []
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        return [run for run in payload["runs"] if run.get("state") in ACTIVE_RUN_STATES]


def active_run_bindings(
    project: Path, states: "frozenset[str]" = ACTIVE_RUN_STATES
) -> dict[str, dict[str, Any]]:
    """Return the latest run in ``states`` for each content-free evidence key.

    Runtime evidence discovery may inspect several candidate files, but it must
    not reopen and rescan the registry once per candidate.  Build the exact
    latest-binding view under the registry lock once instead.  A newer terminal
    record suppresses an older active record for the same evidence path, which
    preserves ``latest_run_id`` semantics without exposing or persisting paths.
    A transient ``claiming`` record is intentionally absent: preflight has not
    committed its evidence yet, so publishing it as a runtime binding would let
    an interrupted start create a false active session or an ambiguous match.

    ``states`` defaults to the active set, which is what a session binding means
    everywhere else.  A caller asking about a settled run passes its own set;
    the latest-record-wins selection above is what makes that answer exact
    rather than a match against some older record for the same evidence.
    """

    path = registry_path(project)
    if _registry_unreadable(path):
        return {}
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        latest: dict[str, dict[str, Any]] = {}
        legacy_default = project_state_dir_target(project.resolve()) / "preflight.json"
        legacy_key = _evidence_key(project, legacy_default)
        for run in payload["runs"]:
            key = str(run.get("evidence_key") or "")
            if not key and run.get("evidence_name") == legacy_default.name:
                key = legacy_key
            if key:
                latest[key] = run
        return {
            key: run
            for key, run in latest.items()
            if run.get("state") in states
        }


def evidence_binding_key(project: Path, evidence_path: Path) -> str:
    """Return the content-free registry key for one evidence candidate."""

    return _evidence_key(project, evidence_path)


def ledger_writable_run_claim_is_owned(
    project: Path,
    evidence_path: Path,
    run_id: str,
    *,
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
) -> bool:
    """Return whether the caller still owns an evidence claim it may append to.

    A preflight hash proves which bytes a ledger entry describes; it does not
    prove which live session may append the entry. When process-owner evidence
    exists, require the same launcher-anchored owner that won start's claim.

    Legacy or non-POSIX runs record no owner, and for them the only identity
    left is recency, so their compatibility path is bounded by the registry's
    shared stale window. That bound has to be applied, not merely described:
    admitting every owner-less run let a run silent for hours keep accepting
    ledger writes, which is the same unbounded hold the sweep exists to end. A
    run whose timestamp is missing or unparsable offers no recency evidence
    either, so it is treated as stale rather than trusted.

    Ownership, not liveness, is what this decides, so the writable set is wider
    than the active set. A failing finish transitions the run to ``failed`` and
    a repair cycle parks it at ``reconcile_required``, yet both states exist
    precisely so the owner can record the missing gate facts and rerun finish.
    Requiring an active state closed that door and left the documented recovery
    unreachable. ``completed`` and ``cancelled`` stay closed because a settled
    run must not gain new evidence.
    """

    path = registry_path(project)
    current_owner = process_owner()
    current_claim_owner = process_owner(current_process=True)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        return _ledger_writable_run_claim_is_owned_locked(
            payload,
            project,
            evidence_path,
            run_id,
            current_owner=current_owner,
            current_claim_owner=current_claim_owner,
            stale_after_seconds=stale_after_seconds,
        )


@contextmanager
def ledger_writable_run_claim_transaction(
    project: Path,
    evidence_path: Path,
    run_id: str,
    ledger_path: Path,
    *,
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
) -> Iterator[bool]:
    """Hold one claim decision stable through its ledger mutation.

    The global lock order for claimed gate evidence is:

    1. project state lock,
    2. run-registry file lock,
    3. gate-ledger file lock.

    Every registry mutation already uses the first two locks in that order.
    Taking the ledger lock last makes the ownership decision and the ledger
    write one transaction: a transition cannot settle or replace the run after
    validation but before its evidence bytes are durable. Registry-free ledger
    callers retain their ledger-only compatibility path in the caller.
    """

    path = registry_path(project)
    current_owner = process_owner()
    current_claim_owner = process_owner(current_process=True)
    with project_state_lock(project), state_lock(path), state_lock(ledger_path):
        payload = _read_registry(path)
        matches = [
            run
            for run in payload["runs"]
            if _matches_evidence(run, project, evidence_path)
        ]
        selected_run_id = run_id or (
            str(matches[-1].get("run_id") or "") if matches else ""
        )
        yield _ledger_writable_run_claim_is_owned_locked(
            payload,
            project,
            evidence_path,
            selected_run_id,
            current_owner=current_owner,
            current_claim_owner=current_claim_owner,
            stale_after_seconds=stale_after_seconds,
        )


def _ledger_writable_run_claim_is_owned_locked(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
    run_id: str,
    *,
    current_owner: dict[str, Any] | None,
    current_claim_owner: dict[str, Any] | None,
    stale_after_seconds: int,
) -> bool:
    """Validate one ledger claim while the caller holds the registry lock."""

    matches = [
        run
        for run in payload["runs"]
        if _matches_evidence(run, project, evidence_path)
    ]
    if not matches:
        return False
    target = matches[-1]
    if (
        target.get("run_id") != run_id
        or target.get("state") not in LEDGER_WRITABLE_RUN_STATES
    ):
        return False
    if target.get("state") == CLAIMING_RUN_STATE:
        recorded_owner = target.get("claim_owner")
        expected_owner = current_claim_owner
    else:
        recorded_owner = target.get("owner")
        expected_owner = current_owner
    if not isinstance(recorded_owner, dict) or not recorded_owner:
        return not _claim_recency_expired(
            target, stale_after_seconds=stale_after_seconds
        )
    return bool(expected_owner) and recorded_owner == expected_owner


def _claim_recency_expired(
    run: dict[str, Any],
    *,
    stale_after_seconds: int,
) -> bool:
    """Return whether an owner-less claim has outlived its compatibility window."""

    try:
        updated = datetime.fromisoformat(str(run.get("updated_at")))
    except (TypeError, ValueError):
        return True
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    expired = updated < now - timedelta(seconds=stale_after_seconds)
    if type(stale_after_seconds) is not int or stale_after_seconds < 0:
        return expired
    try:
        from support.native_probe_transport import NativeProbe

        if NativeProbe.available():
            reply = NativeProbe.request("--completion-probe", "maintenance-claim-expiry", {
                "updated": updated.isoformat(), "now": now.isoformat(), "seconds": stale_after_seconds,
            })
            if type(reply) is dict and set(reply) == {"expired"} and reply["expired"] is expired:
                return reply["expired"]
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        pass
    return expired


def evidence_claim_snapshot(project: Path, evidence_path: Path) -> bool:
    """Discover a candidate owner without writing outside the target project.

    Registry writers replace JSON atomically, so one read sees a whole snapshot.
    This is discovery only: ledger mutation must revalidate the selected claim
    under ledger_writable_run_claim_transaction. The read applies the same
    normalisation ``_read_registry`` applies, without taking a lock or writing:
    a file that cannot be read as a current-schema registry at all -- absent,
    unreadable bytes, invalid JSON, or an older/unknown document shape -- holds
    no claim on this evidence, which is the answer the locking probe gave before
    discovery became a snapshot. An ancestor checkout carrying a legacy registry
    must not abort a legitimate project's ledger write.

    A current-schema registry whose own run records are damaged still refuses,
    because there the state that would carry the claim is the broken part, and
    treating it as unclaimed would turn claimed evidence into a registry-free
    write.
    """
    payload = _normalized_registry(read_json_object(registry_path(project)))
    if any(not isinstance(run, dict) for run in payload["runs"]):
        raise ValueError("invalid registry snapshot during evidence discovery")
    matches = [run for run in payload["runs"]
               if _matches_evidence(run, project, evidence_path)]
    return bool(matches and matches[-1].get("run_id"))


def latest_run_id(project: Path, evidence_path: Path) -> str | None:
    path = registry_path(project)
    if _registry_unreadable(path):
        return None
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        matches = [
            run for run in payload["runs"] if _matches_evidence(run, project, evidence_path)
        ]
        return str(matches[-1]["run_id"]) if matches and matches[-1].get("run_id") else None


def registered_run(
    project: Path,
    evidence_path: Path,
    *,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """Return a copy of one exact registry binding under the registry lock."""

    path = registry_path(project)
    if _registry_unreadable(path):
        return None
    with project_state_lock(project), state_lock(path):
        matches = [
            run
            for run in _read_registry(path)["runs"]
            if _matches_evidence(run, project, evidence_path)
            and (not run_id or run.get("run_id") == run_id)
        ]
        return dict(matches[-1]) if matches else None


def active_run_conflict(
    project: Path,
    evidence_path: Path,
    *,
    command: str,
    request_intake: dict[str, Any] | None,
) -> bool:
    """Reject overwriting active evidence that belongs to another request."""

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        return _has_active_conflict(
            _read_registry(path),
            project,
            evidence_path,
            command=command,
            expected_request=request_fingerprint(request_intake),
        )


def touch_run(
    project: Path,
    evidence_path: Path,
    *,
    run_id: str | None = None,
    min_interval_seconds: int = HEARTBEAT_MIN_INTERVAL_SECONDS,
) -> dict[str, Any] | None:
    """Refresh an active run's heartbeat without changing its state.

    ``updated_at`` was only written when a run was registered or transitioned,
    so a genuinely alive task that spent longer than the staleness window
    between those two points looked abandoned. Every lifecycle hook a working
    agent calls is proof of life and refreshes the timestamp here.

    A heartbeat younger than ``min_interval_seconds`` is left alone. Every
    post-start hook calls this, and each call rewrote the whole registry --
    74 KB and a hundred records on the reference machine -- under two locks, to
    move a timestamp that only has to stay inside an hour-wide staleness
    window. The run is still found and returned; only the write is skipped, so
    a caller reading the result sees no difference.
    """

    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        candidates = [
            run
            for run in payload["runs"]
            if run.get("state") in ACTIVE_RUN_STATES
            and _matches_evidence(run, project, evidence_path)
            and (not run_id or run.get("run_id") == run_id)
        ]
        if not candidates:
            return None
        target = candidates[-1]
        recorded_owner = target.get("owner")
        if is_recorded_owner(recorded_owner) and recorded_owner != process_owner():
            return None
        now = datetime.now(timezone.utc)
        if _heartbeat_age_seconds(target, now) < max(0, int(min_interval_seconds)):
            return target
        target["updated_at"] = now.isoformat()
        _write_registry(path, payload)
    return target


def _heartbeat_age_seconds(run: dict[str, Any], now: datetime) -> float:
    """How long since this run was last marked alive, or forever.

    An unreadable or absent timestamp has to read as old: skipping the write
    would then be skipping the only thing keeping the run out of the staleness
    sweep.
    """

    try:
        recorded = datetime.fromisoformat(str(run.get("updated_at") or ""))
    except ValueError:
        return float("inf")
    if recorded.tzinfo is None:
        recorded = recorded.replace(tzinfo=timezone.utc)
    return (now - recorded).total_seconds()


def recover_stale_runs(
    project: Path,
    *,
    stale_after_seconds: int = 3600,
    evidence_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Fail abandoned active runs so a later invocation can recover them.

    ``evidence_path`` narrows the sweep to runs bound to that one evidence
    file. Start passes it so releasing the path it needs can never fail an
    unrelated concurrent run that simply has not reached its next hook yet.

    An old timestamp alone is not abandonment: a single long build legitimately
    outlives the window without reaching a hook. A run whose owning process is
    provably gone is failed at the normal window, and one that still looks
    owned only at the far longer grace ceiling, so slow work survives while an
    abandoned path always frees itself without anyone intervening.
    """

    if stale_after_seconds < 1:
        raise ValueError("stale_after_seconds must be positive")
    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        recovered, _held = _sweep_stale_runs(
            payload,
            project,
            stale_after_seconds=stale_after_seconds,
            evidence_path=evidence_path,
        )
        if recovered:
            _write_registry(path, payload)
    for run in recovered:
        _safe_event(project, "run.recovered", run_id=str(run["run_id"]), state="failed")
    return recovered


# The unfinished states a run is left in once nothing holds it. Resume lists
# every one of them, so without an end they accumulate as work nobody will take
# up: a checkout that ran for a month showed two dozen of them.
RETENTION_SETTLEABLE_RUN_STATES = RUN_STATES - CLAIM_HOLDING_RUN_STATES - SETTLED_RUN_STATES
# Retention never settles or removes a run whose owner is alive and was active
# this recently, whatever state its record is in.
RETENTION_LIVE_OWNER_WINDOW_SECONDS = 30 * 60
RETENTION_SETTLED_REASON = "retention_expired"


def _same_json_value(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json_value(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same_json_value(a, b) for a, b in zip(left, right)
        )
    return left == right


def _exact_registry_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "maintenance-registry-policy", payload)
    return reply if isinstance(reply, dict) and _same_json_value(reply, fallback) else fallback


def _plan_settle_checkout_runs(
    runs: list[dict[str, Any]], hq_attempts: dict[str, str], cwd_in_project: bool,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    candidates: list[tuple[int, str, bool]] = []
    projectable = all(type(k) is str and type(v) is str for k, v in hq_attempts.items())
    for idx, row in enumerate(runs):
        state = row.get("state")
        hq_id = row.get("hq_run_id")
        is_cand = state not in SETTLED_RUN_STATES and hq_id in hq_attempts
        owners_gone = (
            all(owner_is_gone(row.get(k)) for k in ("owner", "claim_owner")) if is_cand else True
        )
        if projectable and (state is None or type(state) is str) and (hq_id is None or type(hq_id) is str):
            rows.append({"state": state, "hq_run_id": hq_id, "owners_gone": owners_gone})
        else:
            projectable = False
        if is_cand:
            candidates.append((idx, hq_attempts[hq_id], owners_gone))
    if not candidates:
        expected: dict[str, Any] = {"status": "noop", "error": "", "updates": []}
    elif cwd_in_project or any(not gone for _, _, gone in candidates):
        expected = {"status": "error", "error": "a live process is using this worktree", "updates": []}
    else:
        updates = []
        expected = {"status": "ok", "error": "", "updates": updates}
        for idx, outcome, _ in candidates:
            if outcome not in {"done", "failed", "stopped", "superseded", "cancelled"}:
                expected = {"status": "error", "error": "HQ attempt is not terminal", "updates": []}
                break
            updates.append({
                "index": idx,
                "state": "completed" if outcome == "done" else "cancelled",
                "hq_terminal_state": outcome,
                "settled_reason": "hq_closeout",
            })
    if not projectable or not candidates:
        return expected
    return _exact_registry_policy(
        {"kind": "settle_checkout_runs", "runs": rows, "hq_attempts": dict(hq_attempts),
         "cwd_in_project": cwd_in_project},
        expected,
    )


def settle_checkout_runs(project: Path, hq_attempts: dict[str, str]) -> None:
    """Settle local records for exact terminal HQ attempts whose processes exited."""
    from agent_aux_worktrees import _cwd_paths

    path = registry_path(project)
    if not path.exists():
        return
    if path.resolve() != path:
        raise ValueError("unsafe run registry path")
    with project_state_lock(project), state_lock(path):
        payload = read_json_object(path)
        runs = payload.get("runs")
        if not isinstance(runs, list) or any(not isinstance(row, dict) for row in runs):
            raise ValueError("unreadable run registry")
        has_candidates = any(
            row.get("state") not in SETTLED_RUN_STATES and row.get("hq_run_id") in hq_attempts
            for row in runs
        )
        if not has_candidates:
            return
        cwd_in_project = any(cwd.is_relative_to(project) for cwd in _cwd_paths())
        plan = _plan_settle_checkout_runs(runs, hq_attempts, cwd_in_project)
        if plan["status"] == "error":
            raise ValueError(plan["error"])
        if plan["status"] != "ok":
            return
        now = datetime.now(timezone.utc).isoformat()
        for upd in plan["updates"]:
            runs[upd["index"]].update(
                state=upd["state"],
                hq_terminal_state=upd["hq_terminal_state"],
                settled_reason=upd["settled_reason"],
                updated_at=now,
                settled_at=now,
            )
        _write_registry(path, payload)


def settle_expired_runs(
    project: Path,
    *,
    retention_seconds: int,
    apply: bool = True,
    now: datetime | None = None,
) -> list[str]:
    """Settle unfinished runs left untouched for the retention window.

    A settled record is ``cancelled`` with ``settled_reason`` naming retention.
    Its ``updated_at`` is kept, so the same maintenance pass prunes it on the
    same window as every other old record, and the directory it pointed at is
    then an orphan the run-evidence policy removes. Active and claiming runs
    are never settled here: the stale sweep fails them first, with its own
    owner-liveness rules. With ``apply`` false nothing is written, and no lock
    is taken, so a report creates nothing in the checkout it inspects.
    """

    if retention_seconds < 1:
        raise ValueError("retention_seconds must be positive")
    path = registry_path(project)
    if not path.is_file():
        return []
    moment = now or datetime.now(timezone.utc)
    cutoff = moment - timedelta(seconds=retention_seconds)
    if not apply:
        return _expired_run_ids(_read_registry(path), cutoff, moment)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        settled = _expired_run_ids(payload, cutoff, moment)
        if settled:
            chosen = set(settled)
            for run in payload["runs"]:
                if isinstance(run, dict) and str(run.get("run_id") or "") in chosen:
                    run["state"] = "cancelled"
                    run["settled_reason"] = RETENTION_SETTLED_REASON
                    run["settled_at"] = moment.isoformat()
            _write_registry(path, payload)
    for run_id in settled:
        _safe_event(project, "run.settled", run_id=run_id, state="cancelled")
    return settled


def retention_protected_run_ids(
    project: Path, *, now: datetime | None = None
) -> set[str]:
    """Run ids no retention pass may remove: held, or owned and recently active."""

    path = registry_path(project)
    if not path.is_file():
        return set()
    moment = now or datetime.now(timezone.utc)
    runs = _read_registry(path)["runs"]
    native = _native_retention_run_ids(
        "maintenance-protected-runs", runs, moment, holding=sorted(CLAIM_HOLDING_RUN_STATES),
    )
    return set(native) if native is not None else _protected_run_ids_reference(runs, moment)


def _protected_run_ids_reference(runs: list, moment: datetime) -> set[str]:
    protected: set[str] = set()
    for run in runs:
        if not isinstance(run, dict) or not run.get("run_id"):
            continue
        if run.get("state") in CLAIM_HOLDING_RUN_STATES or _owner_recently_live(
            run, moment
        ):
            protected.add(str(run["run_id"]))
    return protected


def _expired_run_ids(
    payload: dict[str, Any], cutoff: datetime, moment: datetime
) -> list[str]:
    runs = payload["runs"]
    if cutoff.tzinfo is timezone.utc:
        native = _native_retention_run_ids(
            "maintenance-settlement", runs, moment, cutoff=cutoff.isoformat(),
            settleable=sorted(RETENTION_SETTLEABLE_RUN_STATES),
        )
        if native is not None:
            return native
    return _expired_run_ids_reference(runs, cutoff, moment)


def _maintenance_run_rows(runs: list, operation: str) -> list[dict] | None:
    """Keep original positions for native indexes, without sending unrelated registry data."""
    recovering = operation == "maintenance-recover-runs"
    settling = operation == "maintenance-settlement"
    rows = []
    for run in runs:
        if not isinstance(run, dict) or type(run.get("state")) is not str:
            return None
        state = run["state"]
        if ((recovering and state not in CLAIM_HOLDING_RUN_STATES)
                or (settling and state not in RETENTION_SETTLEABLE_RUN_STATES)):
            rows.append({})
            continue
        row: dict[str, Any] = {"state": state}
        if not recovering:
            if type(run.get("run_id")) is not str or not run["run_id"]:
                return None
            row["run_id"] = run["run_id"]
            # Holding runs are unconditionally protected, independent of their heartbeat.
            if state in CLAIM_HOLDING_RUN_STATES:
                rows.append(row)
                continue
        if type(run.get("updated_at")) is not str:
            return None
        row["updated_at"] = run["updated_at"]
        key = "claim_owner" if state == CLAIMING_RUN_STATE else "owner"
        owner = run.get(key)
        if owner is not None:
            if not isinstance(owner, dict):
                return None
            pid, token = owner.get("pid"), owner.get("start_token")
            if pid is not None and (type(pid) is not int or not -(2**31) <= pid < 2**31):
                return None
            if token is not None and type(token) is not str:
                return None
            row[key] = {field: owner[field] for field in ("pid", "start_token") if field in owner}
        rows.append(row)
    return rows


def _valid_maintenance_indexes(indexes: Any, rows: list[dict]) -> bool:
    return (type(indexes) is list
            and all(type(i) is int and 0 <= i < len(rows) and rows[i] for i in indexes)
            and indexes == sorted(set(indexes)))


def _native_retention_run_ids(operation: str, runs: list, moment: datetime, **fields) -> list[str] | None:
    from support.native_probe_transport import NativeProbe

    if not runs or moment.tzinfo is not timezone.utc or not NativeProbe.available():
        return None
    rows = _maintenance_run_rows(runs, operation)
    if rows is None:
        return None
    if not any(rows):
        return []
    result = NativeProbe.request("--completion-probe", operation, {
        "records": rows, "moment": moment.isoformat(),
        "owner_window": RETENTION_LIVE_OWNER_WINDOW_SECONDS, **fields,
    })
    if type(result) is not dict or set(result) != {"indexes"}:
        return None
    indexes = result["indexes"]
    if not _valid_maintenance_indexes(indexes, rows):
        return None
    if operation == "maintenance-protected-runs":
        selected = set(indexes)
        if any(row["state"] in CLAIM_HOLDING_RUN_STATES and i not in selected for i, row in enumerate(rows)):
            return None
    return [runs[index]["run_id"] for index in indexes]


def _expired_run_ids_reference(
    runs: list, cutoff: datetime, moment: datetime,
) -> list[str]:
    expired: list[str] = []
    for run in runs:
        if not isinstance(run, dict) or not run.get("run_id"):
            continue
        if run.get("state") not in RETENTION_SETTLEABLE_RUN_STATES:
            continue
        age = _heartbeat_age_seconds(run, moment)
        # An unreadable timestamp reads as infinitely old to the heartbeat, but
        # retention fails towards keeping what it cannot date.
        if age == float("inf") or moment - timedelta(seconds=age) >= cutoff:
            continue
        if _owner_recently_live(run, moment):
            continue
        expired.append(str(run["run_id"]))
    return expired


def _owner_recently_live(run: dict[str, Any], moment: datetime) -> bool:
    if _heartbeat_age_seconds(run, moment) > RETENTION_LIVE_OWNER_WINDOW_SECONDS:
        return False
    owner = (
        run.get("claim_owner")
        if run.get("state") == CLAIMING_RUN_STATE
        else run.get("owner")
    )
    return not owner_is_gone(owner)


def _canonical_evidence_available(project: Path, run: dict[str, Any]) -> bool:
    """Retention can remove canonical evidence; legacy bindings stay compatible."""
    evidence = project_state_dir_target(project) / "runs" / str(run["run_id"]) / str(run.get("evidence_name") or "")
    return not _matches_evidence(run, project, evidence) or evidence.is_file()


def resume_run(project: Path, run_id: str) -> dict[str, Any] | None:
    path = registry_path(project)
    with project_state_lock(project), state_lock(path):
        payload = _read_registry(path)
        for run in payload["runs"]:
            if run.get("run_id") == run_id and run.get("state") in {"failed", "paused"}:
                if not _canonical_evidence_available(project, run):
                    return None
                run["state"] = "running"
                run["updated_at"] = datetime.now(timezone.utc).isoformat()
                _write_registry(path, payload)
                break
        else:
            return None
    _safe_event(project, "run.resumed", run_id=run_id, state="running")
    return run


def read_registry_state(path: Path) -> dict[str, Any]:
    """Read registry state for a caller already holding the registry locks.

    ``state_lock`` is not reentrant, so the continuation resume transaction --
    which must decide ownership and record it without releasing the lock in
    between -- cannot reach the registry through the public functions above.
    """

    return _read_registry(path)


def _classify_holder_reference(
    updated_raw: Any,
    moment: datetime,
    stale_after_seconds: int,
    death_proven: bool,
    gone: bool,
) -> str:
    if death_proven:
        return "dead_proven"
    try:
        updated = datetime.fromisoformat(str(updated_raw))
    except (TypeError, ValueError):
        return "live" if not gone else "unproven_wait"
    if updated >= moment - timedelta(seconds=stale_after_seconds):
        return "unproven_wait" if gone else "live"
    ceiling = moment - timedelta(
        seconds=stale_after_seconds * LIVE_OWNER_GRACE_MULTIPLIER
    )
    return "live" if updated >= ceiling and not gone else "unproven_expired"


def _resume_holder_state_reference(
    run: dict[str, Any],
    *,
    stale_after_seconds: int = 3600,
    now: datetime | None = None,
) -> str:
    owner = (
        run.get("claim_owner")
        if run.get("state") == CLAIMING_RUN_STATE
        else run.get("owner")
    )
    death_proven = owner_death_is_proven(owner)
    gone = True if death_proven else owner_is_gone(owner)
    moment = now or datetime.now(timezone.utc)
    return _classify_holder_reference(
        run.get("updated_at"), moment, stale_after_seconds, death_proven, gone
    )


def resume_holder_state(
    run: dict[str, Any],
    *,
    stale_after_seconds: int = 3600,
    now: datetime | None = None,
) -> str:
    """Classify a resume holder with the registry's shared stale-owner policy."""

    owner = (
        run.get("claim_owner")
        if run.get("state") == CLAIMING_RUN_STATE
        else run.get("owner")
    )
    death_proven = owner_death_is_proven(owner)
    gone = True if death_proven else owner_is_gone(owner)
    moment = now or datetime.now(timezone.utc)
    updated_raw = run.get("updated_at")
    expected = _classify_holder_reference(
        updated_raw, moment, stale_after_seconds, death_proven, gone
    )
    return _exact_registry_policy(
        {
            "kind": "resume_holder_state",
            "now": moment.isoformat(),
            "stale_after_seconds": int(stale_after_seconds),
            "grace_multiplier": LIVE_OWNER_GRACE_MULTIPLIER,
            "updated_at": updated_raw if updated_raw is None or type(updated_raw) is str else str(updated_raw),
            "owner_death_proven": death_proven,
            "owner_gone": gone,
        },
        {"holder": expected},
    )["holder"]


def _register_locked(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
    route: dict[str, Any],
    request_intake: dict[str, Any] | None,
    *,
    reuse_run_id: str | None,
    initial_state: str = "running",
) -> tuple[dict[str, Any], bool]:
    """Add or rebind a run inside a lock the caller already holds.

    ``state_lock`` is not reentrant, so every step of a claim has to reach the
    registry through helpers like this one instead of calling the public
    functions that take the lock themselves.
    """

    if reuse_run_id:
        existing = _reusable_run(payload, project, evidence_path, reuse_run_id)
        if existing is None:
            raise ValueError("reuse_run_id does not identify the active transient claim")
        _require_current_process_claim_owner(existing)
    elif initial_state != CLAIMING_RUN_STATE and _has_transient_claim(
        payload, project, evidence_path
    ):
        raise ValueError("an active transient claim requires its reuse_run_id")

    run = _new_run(
        project,
        evidence_path,
        route,
        request_intake,
        run_id=_run_id_for(payload, project, evidence_path),
        state=initial_state,
    )
    if reuse_run_id:
        existing["command"] = run["command"]
        existing["route_fingerprint"] = run["route_fingerprint"]
        existing["request_fingerprint"] = run["request_fingerprint"]
        existing["state"] = "running"
        existing["owner"] = process_owner()
        existing.pop("claim_owner", None)
        existing.pop("refresh_previous_state", None)
        existing.pop("refresh_previous_owner", None)
        existing["updated_at"] = run["updated_at"]
        if "hq_run_id" in run:
            existing["hq_run_id"] = run["hq_run_id"]
        return existing, True
    # An adopted id can only come from a terminal record for the same isolated
    # evidence directory: that record's evidence file is about to be overwritten
    # in place, so it would describe a run whose evidence no longer exists.
    # Replacing it here keeps one record per id without deleting anything a
    # resolver still needs while the id is being chosen.
    payload["runs"] = [
        item for item in payload["runs"] if item.get("run_id") != run["run_id"]
    ]
    payload["runs"].append(run)
    payload["runs"] = _bounded_history(payload["runs"])
    return run, True


def _bounded_history(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the history bounded, dropping settled records before open ones.

    Age alone was the rule, and age is the wrong one: a record is what the
    claim and checkpoint paths compare an owner and a generation against, so
    evicting a run that is still open strands it. Its session's next checkpoint
    raises ``unknown_run``, its packet can never be claimed, and nothing says
    so -- the work simply stops being reachable. One checkout working ten
    sessions at once reaches a hundred registrations quickly, which is exactly
    where several runs are open at the same time.

    A settled record is finished evidence and losing it costs nothing a claim
    needs. Open runs are dropped only when they alone exceed the bound, which
    keeps the file bounded no matter what a checkout does.
    """

    excess = len(runs) - MAX_RUNS
    if excess <= 0:
        return runs
    keep_indexes: list[int] = []
    for idx, item in enumerate(runs):
        if excess > 0 and str(item.get("state")) in SETTLED_RUN_STATES:
            excess -= 1
            continue
        keep_indexes.append(idx)
    keep_indexes = keep_indexes[-MAX_RUNS:]
    states = [
        item.get("state") if item.get("state") is None or type(item.get("state")) is str
        else str(item.get("state"))
        for item in runs
    ]
    res = _exact_registry_policy(
        {"kind": "bounded_history", "states": states, "max_runs": MAX_RUNS},
        {"keep_indexes": keep_indexes},
    )
    return [runs[idx] for idx in res["keep_indexes"]]


def _require_current_process_claim_owner(run: dict[str, Any]) -> None:
    """Reject mutation of a transient claim by any process but its creator."""

    if run.get("claim_owner") != process_owner(current_process=True):
        raise ValueError("transient claim is owned by another process")


def _has_transient_claim(
    payload: dict[str, Any], project: Path, evidence_path: Path
) -> bool:
    return any(
        item.get("state") == CLAIMING_RUN_STATE
        and _matches_evidence(item, project, evidence_path)
        for item in payload["runs"]
    )


def _run_id_for(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
) -> str:
    """Adopt an isolated-run evidence directory as this run's opaque id.

    A continuation packet lives at ``.moru/runs/<run-id>/continuation.json``,
    beside the trust record it binds to, so a run only has a reachable packet
    when the opaque directory the agent was told to isolate its evidence in *is*
    the run id. Adopting it costs nothing -- the directory name is already an
    opaque 32-hex token chosen per lifecycle -- and any other evidence path
    keeps a freshly minted id and simply has no packet.

    Only an *active* run blocks adoption. Two live records sharing one opaque id
    would make "the run" ambiguous for every later lookup, so that case still
    mints a fresh id. A terminal record must not block it: a ``start`` rejected
    after registering -- an unclear request, a failed route -- leaves its id
    behind, and refusing to adopt it again meant the obvious retry with the same
    isolated path silently minted a different id. The evidence then sat in the
    directory the agent chose while the registry pointed at one that was never
    written, so no lookup could resolve the run and every later edit was denied.

    The terminal record is left in place rather than dropped. Deleting it would
    also delete the record a later resolver traverses to account for this id,
    and the resolvers already read active state, so a superseded duplicate is
    inert where a missing record is not.
    """

    directory = evidence_path.resolve().parent
    name = directory.name
    if not (
        RUN_DIRECTORY_RE.match(name)
        and directory.parent == project_state_dir_target(project.resolve()) / RUNS_DIR
    ):
        return uuid.uuid4().hex
    if any(
        run.get("run_id") == name and run.get("state") in ACTIVE_RUN_STATES
        for run in payload["runs"]
    ):
        return uuid.uuid4().hex
    return name


def _new_run(
    project: Path,
    evidence_path: Path,
    route: dict[str, Any],
    request_intake: dict[str, Any] | None,
    *,
    run_id: str = "",
    state: str = "running",
) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    run = {
        "run_id": run_id or uuid.uuid4().hex,
        "project_id": _opaque_project_id(project),
        "evidence_name": evidence_path.name,
        "evidence_key": _evidence_key(project, evidence_path),
        "command": str(route.get("command") or "task"),
        "route_fingerprint": route_fingerprint(route),
        "request_fingerprint": request_fingerprint(request_intake),
        "state": state,
        "resume_generation": 0,
        "started_at": now,
        "updated_at": now,
    }
    hq_run_id = _hq_run_id_from_env()
    if hq_run_id is not None:
        run["hq_run_id"] = hq_run_id
    if state == CLAIMING_RUN_STATE:
        run["claim_owner"] = process_owner(current_process=True)
    else:
        run["owner"] = process_owner()
    return run


def _reusable_run(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
    reuse_run_id: str,
) -> dict[str, Any] | None:
    return next(
        (
            item
            for item in reversed(payload["runs"])
            if item.get("state") == CLAIMING_RUN_STATE
            and _matches_evidence(item, project, evidence_path)
            and item.get("run_id") == reuse_run_id
        ),
        None,
    )


def _has_active_conflict(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
    *,
    command: str,
    expected_request: str,
) -> bool:
    return any(
        run.get("state") in CLAIM_HOLDING_RUN_STATES
        and _matches_evidence(run, project, evidence_path)
        and (
            run.get("command") != command
            or run.get("request_fingerprint") != expected_request
        )
        for run in payload["runs"]
    )


def _has_active_binding(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
) -> bool:
    """Return whether any active run already owns this exact evidence path.

    Fingerprints describe work identity, not claimant identity. Two independent
    starts for the same request still have separate processes that would race on
    one preflight file, so only an explicit opaque run-id rebind may reuse an
    active record.
    """

    return any(
        run.get("state") in CLAIM_HOLDING_RUN_STATES
        and _matches_evidence(run, project, evidence_path)
        for run in payload["runs"]
    )


def _refreshable_active_run(
    payload: dict[str, Any],
    project: Path,
    evidence_path: Path,
    *,
    command: str,
    expected_request: str,
) -> dict[str, Any] | None:
    """Return the current owner's exact active run for preflight refresh."""

    owner = process_owner()
    if not is_recorded_owner(owner):
        return None
    return next(
        (
            run
            for run in reversed(payload["runs"])
            if run.get("state") in ACTIVE_RUN_STATES
            and _matches_evidence(run, project, evidence_path)
            and run.get("command") == command
            and run.get("request_fingerprint") == expected_request
            and run.get("owner") == owner
        ),
        None,
    )


def _claim_active_run_for_refresh(run: dict[str, Any]) -> dict[str, Any]:
    run["refresh_previous_state"] = run["state"]
    run["refresh_previous_owner"] = run["owner"]
    run["state"] = CLAIMING_RUN_STATE
    run["claim_owner"] = process_owner(current_process=True)
    run.pop("owner", None)
    run["updated_at"] = datetime.now(timezone.utc).isoformat()
    return run


def _sweep_stale_runs(
    payload: dict[str, Any],
    project: Path,
    *,
    stale_after_seconds: int,
    evidence_path: Path | None,
    sweep_dead_owners: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split silent runs into abandoned ones and ones a live owner still holds.

    A living owner extends the window it takes to declare a run abandoned; it
    never removes it. Past the grace ceiling the run is failed regardless, so a
    crashed agent whose owning process happens to outlive it cannot hold the
    shared evidence path forever. Proof of a dead owner needs no window at all;
    exclusive claims would otherwise strand an agent retrying its own request.
    When ``sweep_dead_owners`` is true, runs on other isolated evidence paths
    whose recorded owner process is provably dead are also marked ``failed``
    while live and ownerless peers remain untouched.
    """

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=stale_after_seconds)
    if evidence_path is None and not sweep_dead_owners:
        native = _native_stale_run_plan(payload["runs"], now, cutoff, stale_after_seconds)
        if native is not None:
            recovered, held = native
            for run in recovered:
                run["state"], run["updated_at"] = "failed", now.isoformat()
            return recovered, held
        return _sweep_stale_runs_reference(
            payload, project, stale_after_seconds, evidence_path, sweep_dead_owners, now, cutoff,
        )
    return _sweep_scoped_stale_runs(
        payload, project, stale_after_seconds, evidence_path, sweep_dead_owners, now, cutoff,
    )


def _native_stale_run_plan(
    runs: list[dict[str, Any]], now: datetime, cutoff: datetime, stale_after_seconds: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    from support.native_probe_transport import NativeProbe

    if not runs or not NativeProbe.available():
        return None
    try:
        ceiling = now - timedelta(seconds=stale_after_seconds * LIVE_OWNER_GRACE_MULTIPLIER)
    except OverflowError:
        return None
    rows = _maintenance_run_rows(runs, "maintenance-recover-runs")
    if rows is None:
        return None
    if not any(rows):
        return [], []
    result = NativeProbe.request("--completion-probe", "maintenance-recover-runs", {
        "records": rows, "holding": sorted(CLAIM_HOLDING_RUN_STATES), "claiming": CLAIMING_RUN_STATE,
        "cutoff": cutoff.isoformat(), "ceiling": ceiling.isoformat(),
    })
    if type(result) is not dict or set(result) != {"recovered", "held"}:
        return None
    recovered, held = result["recovered"], result["held"]
    if not all(_valid_maintenance_indexes(group, rows) for group in (recovered, held)):
        return None
    if set(recovered).intersection(held):
        return None
    return [runs[index] for index in recovered], [runs[index] for index in held]


def _sweep_scoped_stale_runs(
    payload: dict[str, Any], project: Path, stale_after_seconds: int, evidence_path: Path | None,
    sweep_dead_owners: bool, now: datetime, cutoff: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    runs = payload["runs"]
    rows: list[dict[str, Any]] = []
    recovered_idx: list[int] = []
    held_idx: list[int] = []
    has_eligible = False
    for idx, run in enumerate(runs):
        state = run.get("state")
        if state not in CLAIM_HOLDING_RUN_STATES:
            rows.append({"state": state if state is None or type(state) is str else None,
                         "same_path": False, "updated_at": None,
                         "owner_death_proven": False, "owner_gone": False})
            continue
        same_path = evidence_path is None or _matches_evidence(run, project, evidence_path)
        if not same_path and not sweep_dead_owners:
            rows.append({"state": state, "same_path": False, "updated_at": None,
                         "owner_death_proven": False, "owner_gone": False})
            continue
        has_eligible = True
        owner = run.get("claim_owner") if state == CLAIMING_RUN_STATE else run.get("owner")
        death_proven = owner_death_is_proven(owner)
        gone = True if death_proven else owner_is_gone(owner)
        updated_raw = run.get("updated_at")
        rows.append({
            "state": state, "same_path": same_path,
            "updated_at": updated_raw if updated_raw is None or type(updated_raw) is str else str(updated_raw),
            "owner_death_proven": death_proven, "owner_gone": gone,
        })
        holder = _classify_holder_reference(
            updated_raw, now, stale_after_seconds, death_proven, gone
        )
        if not same_path:
            if holder != "dead_proven":
                continue
        elif holder not in {"dead_proven", "unproven_expired"}:
            try:
                updated = datetime.fromisoformat(str(run["updated_at"]))
            except (KeyError, TypeError, ValueError):
                continue
            if holder == "live" and updated < cutoff:
                held_idx.append(idx)
            continue
        recovered_idx.append(idx)
    expected = {"recovered": recovered_idx, "held": held_idx}
    plan = (
        _exact_registry_policy(
            {
                "kind": "scoped_stale_sweep",
                "sweep_dead_owners": bool(sweep_dead_owners),
                "now": now.isoformat(),
                "stale_after_seconds": int(stale_after_seconds),
                "grace_multiplier": LIVE_OWNER_GRACE_MULTIPLIER,
                "runs": rows,
            },
            expected,
        )
        if has_eligible else expected
    )
    recovered: list[dict[str, Any]] = []
    for idx in plan["recovered"]:
        runs[idx]["state"] = "failed"
        runs[idx]["updated_at"] = now.isoformat()
        recovered.append(runs[idx])
    return recovered, [runs[idx] for idx in plan["held"]]


def _sweep_stale_runs_reference(
    payload: dict[str, Any], project: Path, stale_after_seconds: int, evidence_path: Path | None,
    sweep_dead_owners: bool, now: datetime, cutoff: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    recovered: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    for run in payload["runs"]:
        if run.get("state") not in CLAIM_HOLDING_RUN_STATES:
            continue
        same_path = evidence_path is None or _matches_evidence(
            run, project, evidence_path
        )
        if not same_path and not sweep_dead_owners:
            continue
        holder = _resume_holder_state_reference(
            run,
            stale_after_seconds=stale_after_seconds,
            now=now,
        )
        if not same_path:
            if holder != "dead_proven":
                continue
        elif holder not in {"dead_proven", "unproven_expired"}:
            try:
                updated = datetime.fromisoformat(str(run["updated_at"]))
            except (KeyError, TypeError, ValueError):
                continue
            if holder == "live" and updated < cutoff:
                held.append(run)
            continue
        run["state"] = "failed"
        run["updated_at"] = now.isoformat()
        recovered.append(run)
    return recovered, held


def _normalized_registry(payload: dict[str, Any]) -> dict[str, Any]:
    """Read-side normalisation shared by the locking read and the snapshot read."""

    if payload.get("schema_version") != SCHEMA_VERSION or not isinstance(payload.get("runs"), list):
        return {"schema_version": SCHEMA_VERSION, "runs": []}
    return payload


def _read_registry(path: Path) -> dict[str, Any]:
    payload = _normalized_registry(read_json_object(path))
    for run in payload["runs"]:
        if isinstance(run, dict):
            run.setdefault("resume_generation", 0)
    return payload


def _write_registry(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_json(path, payload)


def _opaque_project_id(project: Path) -> str:
    return hashlib.sha256(str(project.resolve()).encode("utf-8")).hexdigest()


def _evidence_key(project: Path, evidence_path: Path) -> str:
    return _binding_key(project, evidence_path)


def _matches_evidence(run: dict[str, Any], project: Path, evidence_path: Path) -> bool:
    key = str(run.get("evidence_key") or "")
    if key:
        return key == _evidence_key(project, evidence_path)
    legacy_default = project_state_dir_target(project.resolve()) / "preflight.json"
    return (
        evidence_path.resolve() == legacy_default
        and run.get("evidence_name") == evidence_path.name
    )


def _safe_event(project: Path, event_type: str, *, run_id: str, state: str) -> None:
    try:
        emit_event(project, event_type, run_id=run_id, state=state)
    except (OSError, ValueError):
        return
