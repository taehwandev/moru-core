#!/usr/bin/env python3
"""Claude Code Stop gate for Moru Core.

The PreToolUse gate forces `start` before the first edit, but nothing forced the
other end of the lifecycle. `review` and `finish` were enforced only by the model
remembering to run them, which is exactly the kind of rule a model skips under
load: a session could edit files all the way to a final report with no review
evidence and no gate ledger, and the work would look finished.

This gate closes that end. When a session edited files in an Moru Core
project and has no passing `finish` from that same session, stopping is blocked
once, with the commands needed to resolve it.

Contract (Claude Code Stop hook):
- Reads a JSON payload from stdin with ``session_id``, ``cwd``, and
  ``stop_hook_active``.
- Prints ``{"decision": "block", "reason": ...}`` to keep the session going, or
  nothing to let it stop.
- ``stop_hook_active`` means this gate already blocked once and the model
  continued; blocking again would loop, so that case always allows.
- Blocking is once per batch of edits, not once per stop. A session that stops
  again to ask the user something is not blocked twice for the same work, and
  any further edit re-arms the gate.
- Every unexpected error allows the stop. A gate that can trap a session is
  worse than one that misses a finish.
- Explicit mailbox task enrollment adds one separately authorized continuation
  per user turn; ordinary mailbox messages never trigger it.
"""

from __future__ import annotations


import json
import os
import sys
import time
from pathlib import Path

def recorded_session_id(payload: object) -> str:
    """Read back a session id stamped by `runtime_session()`.

    Defined here rather than imported. `agent_runtime_session` costs 17.7ms of
    this gate's 23.2ms of imports -- it pulls the run registry, the worker
    evidence, the execution capsule and the worktree fingerprints -- and this
    gate asks it for nothing else: two dictionary lookups on a payload it has
    already parsed. The module's own broken-install fallback held a
    byte-identical copy of this function, so the import was buying a tree to
    supply code the file already had.

    It stays a copy rather than moving to a shared module: this runs on every
    turn end, and a new import to share six lines would reintroduce what it
    costs. The stamp's shape is fixed by `runtime_session()`, and a change there
    that broke this would break the fallback it was copied from too.
    """

    if not isinstance(payload, dict):
        return ""
    session = payload.get("runtime_session")
    if not isinstance(session, dict):
        return ""
    recorded = session.get("session_id")
    return recorded if isinstance(recorded, str) else ""


try:  # Never fail to load; used for the message and the project lookup.
    from support.stable_launcher import stable_launcher_path
    from support.global_state import (
        global_state_dir,
        project_state_dir_target,
        is_host_config_dir,
        is_project_state_dir,
        prefer_git_root,
    )
except ImportError:  # pragma: no cover - exercised only on a broken install
    def stable_launcher_path() -> Path:
        return Path.home() / ".moru" / "bin" / "moru-hook"

    def is_project_state_dir(path: Path) -> bool:
        return path.is_dir() and path.resolve() != (Path.home() / ".moru").resolve()

    def global_state_dir() -> Path:
        import os
        override = os.environ.get("MORU_STATE_HOME", "").strip()
        return Path(override).expanduser() if override else Path.home() / ".moru"

    def project_state_dir_target(project: Path) -> Path:
        return project / ".moru"

    def is_host_config_dir(path: Path) -> bool:
        resolved = path.expanduser().resolve()
        return resolved.parent == Path.home().resolve() and resolved.name.startswith(".")

    def prefer_git_root(candidates: "list[Path]") -> "Path | None":
        for candidate in candidates:
            if (candidate / ".git").exists():
                return candidate
        return candidates[0] if candidates else None

STATE_DIR = ".moru"
FINISH_NAME = "finish.json"
SESSION_MARKER_DIR = "claude-pretool-gate"
EDIT_ACTIVITY_SUFFIX = ".edited"
BLOCKED_SUFFIX = ".stop-blocked"
# Written by the PreToolUse gate; see session_projects().
SESSION_PROJECT_DIR = "claude-session-projects"
# Written by `finish`; see session_closed() for why finish.json alone is not enough.
FINISHED_SUFFIX = ".finished"
# Written by `cancel`. A run can close without finishing -- its work was
# transferred to a linked worktree, or its honest outcome was that nothing
# needed changing -- and both are settled against a verified clean checkout.
SETTLED_SUFFIX = ".settled"
OPT_IN_FILES = ("AGENTS.md", "CLAUDE.md", "CODEX.md")
OPT_IN_TOKENS = ("moru",)


def allow() -> int:
    """No output means Claude is free to stop."""
    return 0


def block(reason: str) -> int:
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


def safe_session_id(session_id: str) -> str:
    cleaned = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
    return cleaned or "unknown-session"


def opts_in(path: Path) -> bool:
    # Must stay identical to claude_pretool_gate.opts_in; both delegate the
    # global-vs-project question to support.global_state so they cannot drift.
    if is_host_config_dir(path):
        return False
    if any(is_project_state_dir(path / name) for name in (".moru", STATE_DIR)):
        return True
    for name in OPT_IN_FILES:
        try:
            head = (path / name).read_text(encoding="utf-8", errors="ignore")[:8192]
        except OSError:
            continue
        if any(token in head.lower() for token in OPT_IN_TOKENS):
            return True
    return False


def find_project_root(cwd: Path) -> Path | None:
    """The repository that owns ``cwd``, preferring a Git root over a marker.

    Collecting every opt-in ancestor rather than returning the first one lets
    ``prefer_git_root`` reject a documentation subdirectory that opts in but is
    not the repository. Must stay identical to
    claude_pretool_gate.find_project_root.
    """
    candidates: list[Path] = []
    for candidate in (cwd, *cwd.parents):
        if opts_in(candidate):
            candidates.append(candidate)
        if candidate == candidate.parent:
            break
    return prefer_git_root(candidates)


def edit_activity_marker(root: Path, session_id: str) -> Path:
    return project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + EDIT_ACTIVITY_SUFFIX)


def blocked_marker(root: Path, session_id: str) -> Path:
    return project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + BLOCKED_SUFFIX)


def marker_mtime(marker: Path) -> float | None:
    try:
        return marker.stat().st_mtime
    except OSError:
        return None


STALE_CROSS_REPO_EDIT_SECONDS = 86_400


def has_unreported_edits(root: Path, session_id: str, *, max_age_seconds: float | None = None) -> bool:
    """True when this session edited files the gate has not blocked on yet.

    A stop is not always a completion report -- a session also stops to ask the
    user a question, and blocking that just costs a round trip without adding
    enforcement. The gate cannot read intent, but it can avoid repeating itself:
    it blocks once per batch of edits, and any further edit re-arms it.

    Recording that the gate blocked is safe in a way recording workflow entry
    was not. This marker can only ever make the gate quieter about work it has
    already reported; it can never stand in for a finish.
    """
    edited = marker_mtime(edit_activity_marker(root, session_id))
    if edited is None:
        return False
    if max_age_seconds is not None and (time.time() - edited) > max_age_seconds:
        return False
    blocked = marker_mtime(blocked_marker(root, session_id))
    return blocked is None or edited > blocked


def _edits_answered(root: Path, session_id: str, answer: str, max_age_seconds: float | None) -> bool:
    """Confirm the one marker a native Stop snapshot says already answers for these edits."""
    edited = marker_mtime(edit_activity_marker(root, session_id))
    if edited is None or answer == "none":
        return edited is None
    if answer == "stale":
        return max_age_seconds is not None and (time.time() - edited) > max_age_seconds
    if answer == "shared":
        answered = shared_finish_mtime(root, session_id)
    elif marker := {"reported": blocked_marker, "finished": finished_marker, "settled": settled_marker}.get(answer):
        answered = marker_mtime(marker(root, session_id))
    else:
        return False
    return answered is not None and edited <= answered


def edits_owe_report(root: Path, session_id: str, answer: str, *, max_age_seconds: float | None = None) -> bool:
    """True unless a close or an earlier report covers this session's edits; unconfirmed answers are re-read."""
    return (not _edits_answered(root, session_id, answer, max_age_seconds)
            and not session_closed(root, session_id)
            and has_unreported_edits(root, session_id, max_age_seconds=max_age_seconds))


def record_block(root: Path, session_id: str) -> None:
    marker = blocked_marker(root, session_id)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("", encoding="utf-8")
    except OSError:
        pass


def finished_marker(root: Path, session_id: str) -> Path:
    return project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + FINISHED_SUFFIX)


def settled_marker(root: Path, session_id: str) -> Path:
    return project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + SETTLED_SUFFIX)


def session_closed(root: Path, session_id: str) -> bool:
    """True when a passing close vouches for this session's current edits.

    `finish` writes a per-session record, and only when it found no failures, so
    a failed finish leaves this gate closed instead of counting as completion.

    The per-session record exists because `finish.json` is a single shared file:
    any later finish -- another runtime, another session, a re-verification run
    -- overwrites it and erases the proof that this session completed. Stamping
    the session inside that file was not enough; observed live when a Codex
    re-verification run replaced a passing Claude finish and this gate then
    blocked completed work. The shared file is still accepted as a fallback for
    a finish written before the per-session record existed.

    `cancel` counts too. Not every run ends in a finish: one whose work moved to
    a linked worktree, and one whose honest outcome is that nothing needed
    changing, are both closed by `cancel`, which settles them only against a
    verified clean checkout. Reading only `finish`'s marker made this gate block
    a session that had done exactly what the lifecycle asked -- and the remedy
    it printed was to finish a run that was already terminal, so there was
    nothing the reader could run. A clean checkout is the answer to this gate's
    question, whichever hook established it.

    A close can only vouch for work that already existed when it ran. Treating
    the marker as a permanent pass made the gate go silent for the rest of the
    session: one passing finish, then a whole second task's edits, and the gate
    never armed again. Observed live -- a session with `.edited` more than an
    hour after `.finished` and no `.stop-blocked` marker at all. A close older
    than the newest edit activity is stale for those edits, so the gate re-arms
    and `has_unreported_edits()` decides whether to block once for them.
    """
    closed = max(
        (
            stamp
            for stamp in (
                marker_mtime(finished_marker(root, session_id)),
                marker_mtime(settled_marker(root, session_id)),
                shared_finish_mtime(root, session_id),
            )
            if stamp is not None
        ),
        default=None,
    )
    if closed is None:
        return False
    edited = marker_mtime(edit_activity_marker(root, session_id))
    return edited is None or edited <= closed


def shared_finish_mtime(root: Path, session_id: str) -> float | None:
    """Timestamp of the shared finish record, only when it names this session."""
    path = project_state_dir_target(root) / FINISH_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if recorded_session_id(payload) != session_id:
        return None
    return marker_mtime(path)


def session_projects(session_id: str, cwd_root: Path | None) -> list[Path]:
    """Every project this session edited, not just the one it happens to sit in.

    A stop happens once, with one cwd, but a session can edit files across
    several projects. Checking only the cwd project let an edited project stop
    unverified: the cwd project had a finish, so the gate allowed the stop while
    another project's work had never been reviewed.
    """
    roots: list[Path] = []
    if cwd_root is not None:
        roots.append(cwd_root)
    index = global_state_dir() / SESSION_PROJECT_DIR / safe_session_id(session_id)
    try:
        recorded = index.read_text(encoding="utf-8").splitlines()
    except OSError:
        recorded = []
    roots.extend(Path(name) for line in recorded if (name := line.strip()))
    first: dict[Path, int] = {}
    for position, root in enumerate(roots):
        first.setdefault(root, position)
    if len(first) < 2 or len(roots) > 4096:
        return list(first)
    try:
        from support.native_probe_transport import NativeProbe

        if not NativeProbe.available():
            return list(first)
        reply = NativeProbe.request("--completion-probe", "claude-stop-projects", {
            "projects": [str(root) for root in roots],
        })
    except (ImportError, OSError, ValueError, RuntimeError):
        return list(first)
    if (type(reply) is dict and reply == {"indexes": list(first.values())}
            and all(type(index) is int for index in reply["indexes"])):
        return [roots[index] for index in reply["indexes"]]
    return list(first)


def block_reason(root: Path) -> str:
    from shlex import join
    launcher, project = str(stable_launcher_path()), str(root)
    command = join([launcher, "finish", "--project", project])
    expected = (
        f"Moru Core: unverified edits. Record tests and review, then run `{command}`. "
        "If blocked, begin your final answer with `NOT FINISHED:` and list the unverified checks."
    )
    try:
        from support.native_probe_transport import NativeProbe

        if (all(0 < len(word.encode()) <= 4096 and "\0" not in word for word in (launcher, project))
                and NativeProbe.available()):
            reply = NativeProbe.request("--completion-probe", "claude-stop-edit-reason", {
                "launcher": launcher, "root": project,
            })
            if (type(reply) is dict and type(reply.get("reason")) is str
                    and reply == {"reason": expected}):
                return reply["reason"]
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        pass
    return expected


def _stop_runtime() -> str:
    value = os.environ.get("MORU_STOP_RUNTIME", "").strip().lower()
    if value == "agy":
        return "antigravity"
    return value or "claude"


def _pending_publication(root: Path, session_id: str, runtime: str = "claude") -> str:
    """Declared publication that finish deferred and nobody has observed yet."""
    from agent_pending_publication import pending_session_reason

    return pending_session_reason(root, {"runtime": runtime, "session_id": session_id})


def _targeted_mailbox_reason(payload: dict, runtime: str) -> str:
    """Deliver session-targeted mailbox packets once at turn end; always fails open."""
    if not os.environ.get("MORU_SESSION_ID", "").strip():
        return ""
    try:
        from agent_mailbox_hook import deliver_targeted_for_stop

        return deliver_targeted_for_stop(payload, runtime)
    except Exception:  # noqa: BLE001 - stop mailbox delivery must fail open
        return ""


def _is_running_leader(cwd: Path) -> bool:
    """An HQ leader cannot edit: the pretool gate refuses it, and its sub runs review and finish their own work.

    Its activity marker comes from delegation and status commands, so asking it to finish "unverified edits" names work
    that does not exist.
    """
    try:
        from moru_project_leader import leader_project

        return leader_project(os.environ, cwd) is not None
    except Exception:  # noqa: BLE001 - unknown means an ordinary session
        return False


def _stop_contexts(limits: dict[Path, float | None], runtime: str, session_id: str) -> dict:
    """Prepare every project's Stop facts together; a project left out is read separately."""
    if not limits:
        return {}
    try:
        from agent_mailbox_task_binding import stop_contexts

        return stop_contexts(limits, {"runtime": runtime, "session_id": session_id}, safe_session_id(session_id))
    except Exception:  # noqa: BLE001 - the separate reads decide, and fail, as before
        return {}


def gate_enabled() -> bool:
    return os.environ.get("MORU_CLAUDE_STOP_GATE", "").strip() != "0"


def decide(payload: dict) -> int:
    if not gate_enabled():
        return allow()
    try:
        cwd = Path(payload.get("cwd") or os.getcwd()).resolve()
    except OSError:
        return allow()
    session_id = str(payload.get("session_id") or "")
    if not session_id:
        return allow()
    runtime = _stop_runtime()
    if reason := _targeted_mailbox_reason(payload, runtime):
        return block(reason)
    from agent_mailbox_task import continuation_reason
    reason = continuation_reason(payload, runtime)
    if reason:
        return block(reason)
    cwd_root = find_project_root(cwd)
    leader = _is_running_leader(cwd)
    limits = {root: None if (cwd_root is not None and root == cwd_root) else STALE_CROSS_REPO_EDIT_SECONDS
              for root in session_projects(session_id, cwd_root)}
    contexts = _stop_contexts(limits, runtime, session_id)
    for root, cross_repo_age in limits.items():
        context, edits = contexts.get(root, (None, ""))
        from agent_stop_continuation import continuation_reason as work_continuation

        if reason := work_continuation(payload, runtime, root, context=context):
            return block(reason)
        from agent_mailbox_task_binding import stop_signal_ready
        signal_ready = stop_signal_ready(payload, {"runtime": runtime, "session_id": session_id}, context)
        if (signal_ready
                and (reason := _pending_publication(root, session_id, runtime))):
            return block(reason)
        if (
            signal_ready
            and not leader
            and not payload.get("stop_hook_active")
            and edits_owe_report(root, session_id, edits, max_age_seconds=cross_repo_age)
        ):
            record_block(root, session_id)
            return block(block_reason(root))
        from agent_run_interruption import record_turn_boundary
        if record_turn_boundary(root, runtime, session_id, context=context):
            continue
        # Preserve the legacy once-per-stop guard after versioned handling.
        if payload.get("stop_hook_active"):
            continue
        if leader or not edits_owe_report(root, session_id, edits, max_age_seconds=cross_repo_age):
            continue
        record_block(root, session_id)
        return block(block_reason(root))
    return allow()


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return allow()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return allow()
        if payload.get("hook_event_name") == "StopFailure":
            from agent_leader_quota import rejected_until

            runtime = _stop_runtime()
            if rejected_until(payload, runtime):
                from agent_mailbox_hook import retry_rejected_turn
                retry_rejected_turn(payload, runtime)
            return allow()
        _acknowledge_mailbox(payload)
        return decide(payload)
    except Exception:
        # Any unexpected failure must let the session stop.
        return allow()


def _acknowledge_mailbox(payload: dict) -> None:
    """Commit mailbox messages this turn was shown; never affects the verdict."""
    runtime = _stop_runtime()
    if runtime not in {"claude", "codex", "antigravity"}:
        return
    try:
        from agent_mailbox_hook import acknowledge

        acknowledge(payload, runtime)
    except Exception:  # noqa: BLE001 - an unacknowledged message is offered again
        pass


if __name__ == "__main__":
    sys.exit(main())
