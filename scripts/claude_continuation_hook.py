#!/usr/bin/env python3
"""Thin Claude lifecycle adapter for Moru continuation checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_delegation_plan import delegation_plan_path
from agent_continuation_packet import ContinuationPacketError
from agent_continuation_resume import resume_last, session_resume_summaries
from agent_runtime_session import (
    bind_resumed_runtime_session,
    is_run_local_continuation_evidence,
    resolve_runtime_evidence,
)
from support.global_state import is_project_state_dir, prefer_git_root, project_state_dir_target
from support.native_probe_transport import NativeProbe


EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
OPT_IN_FILES = ("AGENTS.md", "CLAUDE.md", "CODEX.md")

# Continuation storage that cannot exist here yet, as opposed to a packet this
# adapter built wrongly. Blocking an edit is how the protocol stops a mutation
# from running against a checkpoint that claims a pre-mutation state it never
# recorded. That reasoning needs a packet to be stale about; where no packet can
# be written at all there is nothing to protect, and the lifecycle already says
# so out loud rather than failing ("checkpoint: skipped; no packet is
# reachable"). Denying every edit for a setup condition is stricter at the tool
# boundary than the same feature is at its own gates, and it costs the user the
# editor to fix the setup with.
UNAVAILABLE_RULES = frozenset({"not_git_ignored", "local_boundary_unavailable"})


def _is_delegation_plan(target: Path, root: Path) -> bool:
    """True only for the project's ``agent-delegation-plan.json``, the file
    ``agent_delegation_plan.delegation_plan_path`` reads; both sides are
    resolved like the sprawl acknowledgement so no other state is reachable."""
    try:
        return target.resolve() == delegation_plan_path(root).resolve()
    except OSError:
        return False


def _is_own_sprawl_ack(target: Path, root: Path, session_id: str) -> bool:
    """True only for this session's proportionality-gate acknowledgement file.

    Mirrors ``claude_pretool_gate.sprawl_ack_file`` (a test pins the two
    together); importing the gate here would re-run it, since it loads this
    module lazily. Both sides are resolved so a symlink or ``..`` cannot
    reach other project state through the exemption.
    """
    cleaned = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
    ack = project_state_dir_target(root) / "claude-pretool-gate" / f"{cleaned or 'unknown-session'}.sprawl-ack"
    try:
        return target.resolve() == ack.resolve()
    except OSError:
        return False


class ClaudeContinuationAdapter:
    """Map Claude session/tool events onto the common continuation contract."""

    @staticmethod
    def pre_mutation(
        payload: dict[str, Any],
        *,
        root: Path,
        cwd: Path,
        session_id: str,
    ) -> str | None:
        evidence = _session_evidence(root, session_id)
        target = _target_path(payload, cwd)
        if evidence is None or target is None:
            return (
                "Moru continuation checkpoint could not bind this edit to an exact "
                "run-local evidence path and declared file."
            )
        try:
            relative = target.resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError):
            # Outside the project the packet records nothing: changed scope is
            # project-local by definition, so there is no checkpoint for this
            # edit to contradict. Refusing here blocked every scratch file,
            # runtime config, and sibling checkout an agent legitimately edits
            # while a project run is open -- a scope this adapter never owned.
            return None
        if any(name in Path(relative).parts for name in (".moru",)):
            if _is_own_sprawl_ack(target, root, session_id) or _is_delegation_plan(target, root):
                # The two state files agents are told to write: the proportionality
                # gate's acknowledgement (a session marker) and the plan the
                # split-decision gate reads. No packet records either.
                return None
            return "Moru continuation checkpoint refuses mutations inside project state."
        kind = (
            "create"
            if payload.get("tool_name") == "Write" and not target.exists()
            else "update"
        )
        return _checkpoint(
            root,
            evidence,
            "pre_mutation",
            mutation={"kind": kind, "paths": [relative],
                      **_edit_operation(payload, relative)},
        )

    @staticmethod
    def post_mutation(payload: dict[str, Any]) -> str | None:
        """Close only this tool id's bracket. Never block: the write already ran.

        Failed closes leave pending state for explicit reconciliation. A skipped
        pre hook (outside the project or unavailable storage) has nothing to
        close, and an unrelated tool's post event cannot settle an edit.
        """
        tool_name = payload.get("tool_name")
        if tool_name not in EDIT_TOOLS and tool_name != "Bash":
            return None
        session_id = str(payload.get("session_id") or "")
        if not session_id:
            return None
        if tool_name in EDIT_TOOLS:
            _observe_edit_post_tool(payload, session_id)
            return None
        root = _event_project(payload)
        if root is None:
            return None
        evidence = _session_evidence(root, session_id)
        if not is_run_local_continuation_evidence(root, evidence):
            return None
        _observe_bash_post_tool(payload, root, evidence)
        return None

    @staticmethod
    def session_start(payload: dict[str, Any]) -> dict[str, Any] | None:
        if payload.get("source") == "compact":
            # The next edit or closeout checks which documents are still owed.
            return None
        root = _event_project(payload)
        session_id = str(payload.get("session_id") or "")
        if root is None or not session_id:
            return None
        target, listed = _resume_target(root, session_id)
        if not target:
            return _unresumed_context(listed)
        result = resume_last(root, run_id=target)
        if result["result"] == "not_found":
            return None
        if result["result"] != "ready":
            return _context(
                f"Moru continuation was not resumed: {result['result']}. "
                "Resolve the named refusal before continuing this run."
            )
        try:
            bind_resumed_runtime_session(
                project=root,
                evidence_path=Path(result["evidence_path"]),
                run_id=result["run_id"],
                resume_generation=int(result["resume_generation"]),
                runtime="claude",
                session_id=session_id,
            )
        except (OSError, RuntimeError, ValueError):
            return _context(
                "Moru continuation claimed the run but could not bind this exact "
                "Claude session. Resolve the session binding before continuing."
            )
        return _context(_resume_brief(result))

    @staticmethod
    def run(payload: dict[str, Any]) -> dict[str, Any] | None:
        event = str(payload.get("hook_event_name") or "")
        if event == "SessionStart":
            return ClaudeContinuationAdapter.session_start(payload)
        if event in {"PostToolUse", "PostToolUseFailure"}:
            reason = ClaudeContinuationAdapter.post_mutation(payload)
            return {"decision": "block", "reason": reason} if reason else None
        return None


def _edit_operation(payload: dict[str, Any], relative: str) -> dict[str, str]:
    tool_id = payload.get("tool_use_id")
    if not isinstance(tool_id, str) or not tool_id:
        return {}
    # Each pending edit owns its own target, even when sibling edits share
    # the same baseline and their declared paths are merged.
    key = json.dumps([tool_id, payload.get("tool_name"), relative])
    return {"tool_use_id": hashlib.sha256(key.encode("ascii")).hexdigest()}


def _observe_edit_post_tool(payload: dict[str, Any], session_id: str) -> None:
    # Use the gate's lexical and resolved target ownership. A cwd fallback
    # could look up a different run when this edit crosses project boundaries.
    from claude_pretool_gate import _edit_target_roots

    try:
        cwd = Path(str(payload.get("cwd") or os.getcwd())).resolve()
        target = _target_path(payload, cwd)
        if target is None:
            return
        roots = _edit_target_roots([(target, True)])
        if not roots:
            return
        root = roots[0]
        relative = target.resolve().relative_to(root).as_posix()
    except (OSError, ValueError, RuntimeError):
        return
    operation = _edit_operation(payload, relative)
    if not operation:
        return
    # Keep binding and reconciliation in the Python observer that owns the edit.
    local = payload.get("tool_name") in ("Edit", "Write")
    with NativeProbe.python_only() if local else nullcontext():
        evidence = _session_evidence(root, session_id)
        if is_run_local_continuation_evidence(root, evidence):
            _checkpoint(root, evidence, "post_mutation", mutation=operation)


def _observe_bash_post_tool(payload: dict[str, Any], root: Path, evidence: Path) -> None:
    try:
        from agent_observed_tests import record_claude_post_tool

        record_claude_post_tool(payload, root=root, evidence=evidence)
    except Exception:  # noqa: BLE001 - observer must never block PostToolUse
        pass


def _checkpoint(
    root: Path,
    evidence: Path,
    kind: str,
    *,
    mutation: dict[str, Any] | None = None,
) -> str | None:
    bound = False
    try:
        binding = json.loads(evidence.read_text(encoding="utf-8"))
        rules = Path(str(binding.get("rules") or root)).resolve()
        bound = True
        write_continuation_checkpoint(
            project=root,
            rules=rules,
            run_id=evidence.parent.name,
            kind=kind,
            binding_path=evidence,
            mutation=mutation,
        )
    except ContinuationPacketError as error:
        rules = [item["rule"] for item in error.failures]
        if all(rule in UNAVAILABLE_RULES for rule in rules):
            return None
        return (f"Moru continuation {kind} checkpoint was refused: {', '.join(rules)}. "
                "For an abandoned tool, use checkpoint --checkpoint-kind reconcile "
                "with observed changed_scope, objective, verification: [], and --phase acting.")
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        if kind == "pre_mutation" and bound:
            return ("Moru continuation pre_mutation checkpoint could not be recorded "
                    f"({type(error).__name__}). Repair local checkpoint storage and retry this tool.")
        # The binding evidence is missing or unreadable, so no checkpoint exists
        # to be wrong about this mutation. Same class as the rules above.
        return None
    return None


def _session_evidence(root: Path, session_id: str) -> Path | None:
    return resolve_runtime_evidence(
        root, {"runtime": "claude", "session_id": session_id}
    )


def _resume_target(root: Path, session_id: str) -> tuple[str, list[dict[str, Any]]]:
    """The one run this session may claim, and the listing that decided it.

    The listing is returned rather than recomputed because it is not cheap:
    it verifies drift for every packet in the checkout, which is seconds of
    Git work where unfinished runs have accumulated. Session start runs this
    before the session can do anything, so paying for it twice is time the
    user waits at every startup.

    Its own bound run first: a restart keeps its session id, so the run bound
    to it is exactly the work this session left behind. Falling back to the
    newest packet is safe only where one session works a checkout at a time.
    Where several do, the newest slot belongs to whichever session wrote last,
    and claiming it hands this session another session's task -- the silent
    substitution `resume` refuses when asked directly, arriving through the
    automatic path instead. The owner check does not save it either: it refuses
    a live owner, and two sessions that both stopped leave two free packets.

    With no binding, the only unfinished packet is still not a guess, because
    there is nothing to choose between. Several are, so this returns nothing
    and the caller says so rather than picking one.
    """

    evidence = _session_evidence(root, session_id)
    if evidence is not None and is_run_local_continuation_evidence(root, evidence):
        # The claim below lists again, so this path never pays for a listing
        # it would only use to reach the run it has already identified.
        return evidence.parent.name, []
    entries = session_resume_summaries(root)
    return (str(entries[0]["run_id"]) if len(entries) == 1 else ""), entries


LISTED_RUN_LIMIT = 8
STALE_RUN_DAYS = 7


def _unresumed_context(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Report the unclaimed packets by opaque id and claim none of them.

    Only ids and route commands are rendered. The listing exposes bounded
    objectives, but those belong to sessions that are not this one, and an
    objective injected into a session's opening context reads as its own brief.
    """

    if not entries:
        return None
    # Ids of week-old runs went into every session's opening context (35 of
    # them, most abandoned bugfix runs), where none was ever the work at hand.
    # They are counted, not named; `--list` still reports them all.
    recent = [entry for entry in entries if not _stale(entry)]
    older = len(entries) - len(recent)
    tail = f"; {older} older than {STALE_RUN_DAYS} days" if older else ""
    if not recent:
        return _context(
            f"Moru continuation: {older} unfinished runs in this checkout, all older than "
            f"{STALE_RUN_DAYS} days; none was resumed. `moru-hook resume --list` reports them."
        )
    listed = ", ".join(
        f"{entry['run_id']}({entry['route_command'] or 'unknown'})"
        for entry in recent[:LISTED_RUN_LIMIT]
    )
    # A truncated list that does not say it was truncated reads as the whole
    # set, and the run the caller wants is then one it appears not to have.
    dropped = len(recent) - LISTED_RUN_LIMIT
    if dropped > 0:
        listed += f", and {dropped} more that `--list` reports"
    return _context(
        f"Moru continuation found {len(entries)} unfinished runs in this checkout and none "
        f"bound to this session, so none was resumed: {listed}{tail}. Resume one by name with "
        "`moru-hook resume --last --run-id <run-id>`; `moru-hook resume --list` reports what "
        "each one was doing."
    )


def _stale(entry: dict[str, Any]) -> bool:
    try:
        updated = datetime.fromisoformat(str(entry.get("updated_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - updated > timedelta(days=STALE_RUN_DAYS)


# NotebookEdit names its target `notebook_path`; every other edit tool uses
# `file_path`. Reading only the latter makes a notebook edit look like a
# mutation with no declared file, which this adapter refuses.
TARGET_KEYS = ("file_path", "notebook_path")


def _target_path(payload: dict[str, Any], cwd: Path) -> Path | None:
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    raw = next(
        (tool_input[key] for key in TARGET_KEYS if isinstance(tool_input.get(key), str)),
        None,
    )
    if not isinstance(raw, str) or not raw.strip():
        return None
    target = Path(raw)
    return target if target.is_absolute() else cwd / target


def _event_project(payload: dict[str, Any]) -> Path | None:
    try:
        cwd = Path(str(payload.get("cwd") or os.getcwd())).resolve()
    except OSError:
        return None
    target = _target_path(payload, cwd)
    for start in (target.parent if target is not None else cwd, cwd):
        # Same choice as the pre-tool gate's find_project_root: every opt-in
        # ancestor, then the nearest Git root. Taking the nearest opt-in alone
        # read a subdirectory with its own AGENTS.md (a writing workspace
        # inside a vault repository) as the project, so the close looked for
        # the run there, found none, and left the pre_mutation the gate had
        # opened in the repository root pending forever -- finish then refused
        # the run for an unresolved operation that had completed.
        found = prefer_git_root(
            [candidate for candidate in (start, *start.parents) if _opts_in(candidate)]
        )
        if found is not None:
            return found
    return None


def _opts_in(path: Path) -> bool:
    if any(is_project_state_dir(path / name) for name in (".moru",)):
        return True
    for name in OPT_IN_FILES:
        try:
            head = (path / name).read_text(encoding="utf-8", errors="ignore")[:8192]
        except OSError:
            continue
        if any(token in head.lower() for token in ("moru",)):
            return True
    return False


def _resume_brief(result: dict[str, Any]) -> str:
    work = result.get("work") or {}
    reuse = result.get("reuse") or {}
    lines = [
        "Moru continuation resumed this unfinished project-local run.",
        f"Objective: {work.get('objective', '')}",
        f"First unfinished checkpoint: {result.get('checkpoint') or 'unknown'}",
    ]
    lines.extend(
        f"Decision [{item.get('status')}]: {item.get('text')}"
        for item in work.get("decisions") or []
    )
    lines.extend(
        f"Remaining [{item.get('checkpoint')}]: {item.get('action')}"
        for item in work.get("remaining_work") or []
    )
    lines.extend(f"Blocker: {item}" for item in work.get("blockers") or [])
    if reuse.get("decision") == "reuse_unchanged_evidence":
        accepted = reuse.get("accepted_decisions") or []
        successful = reuse.get("successful_verification") or []
        lines.extend(
            [
                f"Reuse [{reuse['decision']}]: required_docs={reuse.get('required_docs')}; "
                f"inspected_scope_count={reuse.get('inspected_scope_count')}; "
                f"accepted_decisions={len(accepted)}; successful_checks={len(successful)}.",
                "Recorded analysis, accepted decisions, and successful checks are reusable; "
                "do not rerun identical checks merely to rebuild context.",
                "Rerun evidence only when: "
                + ", ".join(item.replace("_", " ") for item in reuse.get("rerun_when") or []),
            ]
        )
        if reuse.get("required_docs") == "reuse":
            lines.append("Unchanged required docs are reusable.")
        elif reuse.get("required_docs") == "not_recorded":
            lines.append("Required-doc reading is not recorded reusable; complete that gate before continuing.")
        inspected = work.get("inspected_scope") or []
        lines.extend(
            f"Inspected [{item.get('role')}]: "
            f"{item.get('path') or item.get('to') or item.get('from')}"
            for item in inspected[:8]
        )
        lines.extend(
            f"Accepted [{item.get('status')}]: {item.get('id')}"
            for item in accepted[:8]
        )
        lines.extend(
            f"Verified [{item.get('kind')}]: {item.get('id')}"
            for item in successful[:8]
        )
        omitted = len(inspected) - 8
        if omitted > 0:
            lines.append(f"Inspected: {omitted} additional bounded records omitted.")
        omitted = len(accepted) - 8
        if omitted > 0:
            lines.append(f"Accepted: {omitted} additional accepted records omitted.")
        omitted = len(successful) - 8
        if omitted > 0:
            lines.append(f"Verified: {omitted} additional successful records omitted.")
    return "\n".join(lines)


def _context(text: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        }
    }


def _main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            return 0
        output = ClaudeContinuationAdapter.run(payload)
        if output is not None:
            print(json.dumps(output, ensure_ascii=False))
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
