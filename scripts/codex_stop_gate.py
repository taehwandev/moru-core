#!/usr/bin/env python3
"""Versioned Codex Stop handling for an exact Moru runtime session.

Version 2 retains unknown/blocked work without claiming completion. Explicitly
recorded executable work in an admitted scope gets one bounded continuation;
absence of recorded activity alone is never evidence to continue. Enrolled
mailbox tasks and legacy closeout retain their existing bounded behavior.

The gate deliberately does not inspect prompts, transcripts, diffs, or the last
assistant message. Retrospective and reusable-skill decisions remain owned by
the structured finish ledger and its skill follow-up validators.
"""

from __future__ import annotations


import json
import os
import sys
from pathlib import Path

try:
    from agent_project_search import instruction_files, project_markers
    from agent_runtime_session import resolve_runtime_evidence
    from agent_run_interruption import record_turn_boundary
    from support.global_state import prefer_git_root
    from support.setup_config_files import read_json
    from support.stable_launcher import stable_launcher_path
except ImportError:  # pragma: no cover - only a broken installation reaches this
    instruction_files = None
    project_markers = None
    prefer_git_root = None
    resolve_runtime_evidence = None
    record_turn_boundary = None
    read_json = None
    stable_launcher_path = None


def allow() -> int:
    return 0


def continue_closeout(reason: str) -> int:
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


def stop_incomplete(reason: str) -> int:
    print(json.dumps({"continue": False, "stopReason": reason}))
    return 0


def gate_enabled() -> bool:
    return os.environ.get("MORU_CODEX_STOP_GATE", "").strip() != "0"


def find_project_root(cwd: Path) -> Path | None:
    if instruction_files is None or project_markers is None or prefer_git_root is None:
        return None
    candidates = [
        candidate
        for candidate in (cwd, *cwd.parents)
        if instruction_files(candidate) or project_markers(candidate)
    ]
    return prefer_git_root(candidates)


def _stop_context(root: Path, identity: dict):
    """Prepare this Stop's run and approval facts together, or None to read them separately."""
    try:
        from agent_mailbox_task_binding import stop_context
        from agent_runtime_session import _REAL_RESOLVE_RUNTIME_EVIDENCE

        if resolve_runtime_evidence is not _REAL_RESOLVE_RUNTIME_EVIDENCE:
            return None
        return stop_context(root, identity)
    except (ImportError, OSError, ValueError, RuntimeError, TypeError):
        return None


def _retry_policy(active: bool, publication: bool) -> dict[str, str]:
    prefix = ""
    if active:
        if not publication:
            prefix = "Moru Core closeout is still incomplete after one continuation. "
        prefix += "The turn was stopped without reporting completion. "
    expected = {"action": "incomplete" if active else "block", "prefix": prefix}
    try:
        from support.native_probe_transport import NativeProbe

        if not NativeProbe.available():
            return expected
        reply = NativeProbe.request("--completion-probe", "codex-stop-retry", {
            "active": active, "publication": publication,
        })
    except (ImportError, OSError, ValueError, RuntimeError):
        return expected
    return reply if type(reply) is dict and reply == expected else expected


def _report_pending(payload: dict, reason: str, *, publication: bool) -> int:
    policy = _retry_policy(bool(payload.get("stop_hook_active")), publication)
    if policy["action"] == "incomplete":
        return stop_incomplete(policy["prefix"] + reason)
    return continue_closeout(reason)


def _unresolved_stop(source: str, active: bool, reason: str) -> int:
    """A repeated Stop must not issue another block. Verify the wire before printing once."""
    if type(reason) is not str or not 0 < len(reason) <= 32768:
        return _report_pending({"stop_hook_active": active}, reason, publication=source == "publication")
    message = reason
    if active:
        prefix = "Moru Core closeout is still incomplete after one continuation. " if source == "legacy" else ""
        message = prefix + "The turn was stopped without reporting completion. " + reason
    try:
        from support.native_probe_transport import NativeProbe
        reply = NativeProbe.request("--completion-probe", "codex-stop-verdict", {
            "source": source, "active": active, "reason": reason})
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        reply = None
    if type(reply) is dict and set(reply) == {"output"}:
        expected = ({"continue": False, "stopReason": message} if active
                    else {"decision": "block", "reason": reason})
        if reply["output"] == json.dumps(expected):
            print(reply["output"])
            return 0
    return stop_incomplete(message) if active else continue_closeout(reason)


def pending_publication_stop(root: Path, session_id: str, payload: dict, context=None) -> int:
    """A finished run's declared, unobserved publication outlives its Stop."""
    from agent_pending_publication import pending_session_reason
    from agent_mailbox_task_binding import stop_signal_ready

    identity = {"runtime": "codex", "session_id": session_id}
    # A user stop or approval wait outranks a resumed turn; stop_hook_active alone does not.
    if not stop_signal_ready({**payload, "stop_hook_active": False}, identity, context):
        return allow()
    reason = pending_session_reason(root, identity)
    if not reason:
        return allow()
    return _unresolved_stop("publication", bool(payload.get("stop_hook_active")), reason)


def closeout_reason(root: Path, evidence: Path) -> str:
    preflight = read_json(evidence) if read_json is not None else {}
    rules = Path(str(preflight.get("rules") or root))
    launcher = stable_launcher_path() if stable_launcher_path is not None else Path(
        "moru-hook"
    )
    expected = (
        "Moru Core closeout is incomplete for this Codex session. "
        "Complete every missing route gate, review, and verification, then run "
        f"`{launcher} finish --project {root} --rules {rules} --evidence {evidence}`. "
        "Do not call finish while a route gate or fresh user authority is still "
        "pending; continue the task or obtain that authority first, then complete "
        "the work and gate evidence. "
        "Before acting on this continuation, confirm the evidence still owns an "
        "active run for this session. If a later start superseded and cancelled "
        "it so it no longer owns an active run, do not revive it or call finish; "
        "continue the current active run instead. "
        "If the retrospective outcome is reusable_gap, complete skill-draft, "
        "skill-curate, skill-review, and skill-maintenance in this same closeout "
        "before retrying finish."
    )
    paths = {"launcher": str(launcher), "root": str(root), "rules": str(rules), "evidence": str(evidence)}
    try:
        from support.native_probe_transport import NativeProbe

        if any(not 0 < len(path.encode()) <= 4096 or "\0" in path for path in paths.values()):
            return expected
        if not NativeProbe.available():
            return expected
        reply = NativeProbe.request("--completion-probe", "codex-stop-closeout", paths)
    except (ImportError, OSError, ValueError, RuntimeError, TypeError):
        return expected
    if type(reply) is dict and type(reply.get("reason")) is str and reply == {"reason": expected}:
        return reply["reason"]
    return expected


def _targeted_mailbox_reason(payload: dict) -> str:
    """Deliver session-targeted mailbox packets once at turn end; always fails open."""
    if not os.environ.get("MORU_SESSION_ID", "").strip():
        return ""
    try:
        from agent_mailbox_hook import deliver_targeted_for_stop

        return deliver_targeted_for_stop(payload, "codex")
    except Exception:  # noqa: BLE001 - stop mailbox delivery must fail open
        return ""


def decide(payload: dict) -> int:
    if not gate_enabled() or resolve_runtime_evidence is None:
        return allow()
    session_id = str(payload.get("session_id") or "").strip()
    if not session_id:
        return allow()
    if reason := _targeted_mailbox_reason(payload):
        return continue_closeout(reason)
    try:
        cwd = Path(str(payload.get("cwd") or os.getcwd())).resolve()
        root = find_project_root(cwd)
    except (OSError, ValueError):
        return allow()
    if root is None:
        return allow()
    identity = {"runtime": "codex", "session_id": session_id}
    context = _stop_context(root, identity)
    evidence = resolve_runtime_evidence(root, identity) if context is None else context.evidence
    if evidence is None:
        return pending_publication_stop(root, session_id, payload, context)

    from agent_mailbox_task import continuation_reason
    reason = continuation_reason(payload, "codex")
    if reason:
        return continue_closeout(reason)
    from agent_stop_continuation import continuation_reason as work_continuation

    if reason := work_continuation(payload, "codex", root, evidence, context):
        return continue_closeout(reason)
    from agent_mailbox_task_binding import stop_signal_ready
    from claude_stop_gate import has_unreported_edits, record_block, session_closed
    if (
        not payload.get("stop_hook_active")
        and stop_signal_ready(payload, identity, context)
        and not session_closed(root, session_id)
        and has_unreported_edits(root, session_id)
    ):
        record_block(root, session_id)
        return continue_closeout(closeout_reason(root, evidence))
    if record_turn_boundary is not None and record_turn_boundary(root, "codex", session_id, evidence):
        return allow()

    if not stop_signal_ready({**payload, "stop_hook_active": False}, identity, context):
        return allow()
    return _unresolved_stop("legacy", bool(payload.get("stop_hook_active")), closeout_reason(root, evidence))


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return allow()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return allow()
        _acknowledge_mailbox(payload)
        return decide(payload)
    except Exception:
        return allow()


def _acknowledge_mailbox(payload: dict) -> None:
    """Commit mailbox messages this turn was shown; never affects the verdict."""
    try:
        from agent_mailbox_hook import acknowledge

        acknowledge(payload, "codex")
    except Exception:  # noqa: BLE001 - an unacknowledged message is offered again
        pass


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--block-publication":
        from agent_pending_publication import record_external_block
        from agent_runtime_session import completed_session_evidence, runtime_session

        project = Path.cwd().resolve()
        identity = runtime_session()
        evidence = next((path for path in completed_session_evidence(project, identity)
                         if path.parent.name == sys.argv[2]), None)
        failure = (record_external_block(project, evidence, identity, sys.argv[3])
                   if evidence else "run is not completed in this checkout and session")
        print(f"FAIL publication blocker: {failure}" if failure else "External publication remains pending; blocker recorded.")
        sys.exit(2 if failure else 0)
    sys.exit(main())
