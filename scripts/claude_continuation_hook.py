#!/usr/bin/env python3
"""Thin Claude lifecycle adapter for Moru continuation checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
import sys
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


def _pre_mutation_decision(
    payload: dict[str, Any],
    *,
    root: Path,
    cwd: Path,
    session_id: str,
) -> tuple[str, str | None, str | None, Path | None, str | None]:
    evidence = _session_evidence(root, session_id)
    target = _target_path(payload, cwd)
    relative: str | None = None
    inside_project = False
    if evidence is not None and target is not None:
        try:
            relative = target.resolve().relative_to(root.resolve()).as_posix()
            inside_project = True
        except (OSError, ValueError):
            inside_project = False
    in_state = bool(inside_project and relative is not None and ".moru" in Path(relative).parts)
    exempt = bool(in_state and target is not None and (_is_own_sprawl_ack(target, root, session_id) or _is_delegation_plan(target, root)))
    tool_name = str(payload.get("tool_name") or "")
    target_exists = bool(inside_project and not in_state and target is not None and target.exists())
    if evidence is None or target is None:
        exp = ("refuse", "Moru continuation checkpoint could not bind this edit to an exact run-local evidence path and declared file.", None)
    elif not inside_project or (in_state and exempt):
        exp = ("skip", None, None)
    elif in_state:
        exp = ("refuse", "Moru continuation checkpoint refuses mutations inside project state.", None)
    else:
        exp = ("checkpoint", None, "create" if tool_name == "Write" and not target_exists else "update")
    reply = NativeProbe.request("--completion-probe", "continuation-hook-event", {
        "kind": "pre_mutation_policy", "has_evidence": evidence is not None, "has_target": target is not None,
        "inside_project": inside_project, "relative_posix": relative, "is_exempt_state_file": exempt,
        "tool_name": tool_name, "target_exists": target_exists,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"action", "message", "mutation_kind"}
        and (reply["action"], reply["message"], reply["mutation_kind"]) == exp
    ):
        action, msg, kind = reply["action"], reply["message"], reply["mutation_kind"]
    else:
        action, msg, kind = exp
    return action, msg, kind, evidence, relative


def _route_hook_event(hook_event_name: str, *, source: Any, tool_name: Any, session_id: str) -> str:
    if not session_id:
        expected = "noop"
    elif hook_event_name == "SessionStart":
        expected = "noop" if source == "compact" else "session_start"
    elif hook_event_name in {"PostToolUse", "PostToolUseFailure"}:
        expected = "post_edit" if tool_name in EDIT_TOOLS else ("post_bash" if tool_name == "Bash" else "noop")
    else:
        expected = "noop"
    reply = NativeProbe.request("--completion-probe", "continuation-hook-event", {
        "kind": "route_event", "hook_event_name": hook_event_name,
        "source": source if isinstance(source, str) else None,
        "tool_name": tool_name if isinstance(tool_name, str) else None, "session_id": session_id,
    })
    return reply["action"] if isinstance(reply, dict) and set(reply) == {"action"} and reply["action"] == expected else expected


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
        action, msg, kind, evidence, relative = _pre_mutation_decision(
            payload, root=root, cwd=cwd, session_id=session_id,
        )
        if action == "refuse":
            return msg
        if action == "skip":
            return None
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
        session_id = str(payload.get("session_id") or "")
        action = _route_hook_event(
            "PostToolUse", source=None, tool_name=payload.get("tool_name"), session_id=session_id,
        )
        if action == "noop":
            return None
        if action == "post_edit":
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
        session_id = str(payload.get("session_id") or "")
        if _route_hook_event(
            "SessionStart", source=payload.get("source"), tool_name=None, session_id=session_id,
        ) != "session_start":
            return None
        root = _event_project(payload)
        if root is None:
            return None
        target, listed = _resume_target(root, session_id)
        if not target:
            return _unresumed_context(listed)
        result = resume_last(root, run_id=target)
        outcome = _resume_outcome(result["result"])
        if outcome["action"] == "ignore":
            return None
        if outcome["action"] == "refuse":
            return _context(outcome["message"])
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


def _resume_outcome(status: Any) -> dict[str, str]:
    """Only an exact ready result may proceed to live session binding."""
    if status == "not_found":
        expected = {"action": "ignore"}
    elif status == "ready":
        expected = {"action": "bind"}
    else:
        expected = {
            "action": "refuse",
            "message": (
                f"Moru continuation was not resumed: {status}. "
                "Resolve the named refusal before continuing this run."
            ),
        }
    if type(status) is str and len(status) <= 128 and status.isascii():
        reply = NativeProbe.request("--completion-probe", "continuation-resume-outcome", {
            "result": status,
        })
        if type(reply) is dict and reply == expected:
            return reply
    return expected


def _edit_operation(payload: dict[str, Any], relative: str) -> dict[str, str]:
    tool_id = payload.get("tool_use_id")
    if not isinstance(tool_id, str) or not tool_id:
        return {}
    # Each pending edit owns its own target, even when sibling edits share
    # the same baseline and their declared paths are merged.
    tool = payload.get("tool_name")
    key = json.dumps([tool_id, tool, relative])
    expected = {"tool_use_id": hashlib.sha256(key.encode("ascii")).hexdigest()}
    if (type(tool_id) is str and type(tool) is str and tool in EDIT_TOOLS
            and type(relative) is str and NativeProbe.available()):
        reply = NativeProbe.request("--completion-probe", "continuation-edit-identity", {
            "tool_use_id": tool_id, "tool_name": tool, "relative": relative,
        })
        # A plausible digest from a sibling edit must never close this bracket.
        if type(reply) is dict and reply == expected:
            return reply
    return expected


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
        exp_refuse = not all(rule in UNAVAILABLE_RULES for rule in rules)
        exp_msg = (
            f"Moru continuation {kind} checkpoint was refused: {', '.join(rules)}. "
            "For an abandoned tool, use checkpoint --checkpoint-kind reconcile "
            "with observed changed_scope, objective, verification: [], and --phase acting."
        ) if exp_refuse else None
        reply = NativeProbe.request("--completion-probe", "continuation-hook-event", {
            "kind": "checkpoint_failure", "checkpoint_kind": kind, "error_kind": "packet_error",
            "rules": rules, "bound": bound, "error_type": type(error).__name__,
        })
        if isinstance(reply, dict) and set(reply) == {"refuse", "message"} and (reply["refuse"], reply["message"]) == (exp_refuse, exp_msg):
            return reply["message"] if reply["refuse"] else None
        return exp_msg
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        exp_refuse = kind == "pre_mutation" and bound
        exp_msg = (
            "Moru continuation pre_mutation checkpoint could not be recorded "
            f"({type(error).__name__}). Repair local checkpoint storage and retry this tool."
        ) if exp_refuse else None
        reply = NativeProbe.request("--completion-probe", "continuation-hook-event", {
            "kind": "checkpoint_failure", "checkpoint_kind": kind, "error_kind": "io_error",
            "rules": [], "bound": bound, "error_type": type(error).__name__,
        })
        if isinstance(reply, dict) and set(reply) == {"refuse", "message"} and (reply["refuse"], reply["message"]) == (exp_refuse, exp_msg):
            return reply["message"] if reply["refuse"] else None
        return exp_msg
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
        bound_id = evidence.parent.name
        reply = NativeProbe.request("--completion-probe", "continuation-hook-event", {
            "kind": "resume_select", "bound_run_id": bound_id, "summary_run_ids": [],
        })
        if isinstance(reply, dict) and set(reply) == {"target_run_id", "mode"} and reply == {"target_run_id": bound_id, "mode": "bound"}:
            return reply["target_run_id"], []
        return bound_id, []
    entries = session_resume_summaries(root)
    ids = [str(entry["run_id"]) for entry in entries]
    expected = (ids[0], "sole_unfinished") if len(ids) == 1 else ("", "none" if not ids else "ambiguous")
    reply = NativeProbe.request("--completion-probe", "continuation-hook-event", {
        "kind": "resume_select", "bound_run_id": None, "summary_run_ids": ids,
    })
    if isinstance(reply, dict) and set(reply) == {"target_run_id", "mode"} and (reply["target_run_id"], reply["mode"]) == expected:
        return reply["target_run_id"], entries
    return expected[0], entries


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
    stale_flags = [_stale(entry) for entry in entries]
    recent = [entry for entry, is_stale in zip(entries, stale_flags) if not is_stale]
    older = len(entries) - len(recent)
    tail = f"; {older} older than {STALE_RUN_DAYS} days" if older else ""
    if not recent:
        expected_text = (
            f"Moru continuation: {older} unfinished runs in this checkout, all older than "
            f"{STALE_RUN_DAYS} days; none was resumed. `moru-hook resume --list` reports them."
        )
    else:
        listed = ", ".join(
            f"{entry['run_id']}({entry['route_command'] or 'unknown'})"
            for entry in recent[:LISTED_RUN_LIMIT]
        )
        dropped = len(recent) - LISTED_RUN_LIMIT
        if dropped > 0:
            listed += f", and {dropped} more that `--list` reports"
        expected_text = (
            f"Moru continuation found {len(entries)} unfinished runs in this checkout and none "
            f"bound to this session, so none was resumed: {listed}{tail}. Resume one by name with "
            "`moru-hook resume --last --run-id <run-id>`; `moru-hook resume --list` reports what "
            "each one was doing."
        )
    if len(entries) <= 512:
        reply = NativeProbe.request("--completion-probe", "continuation-unresumed-context", {
            "entries": [
                {"run_id": str(e["run_id"]), "route_command": str(e.get("route_command") or ""), "stale": s}
                for e, s in zip(entries, stale_flags)
            ],
            "limit": LISTED_RUN_LIMIT,
            "stale_days": STALE_RUN_DAYS,
        })
        if isinstance(reply, dict) and set(reply) == {"text"} and reply["text"] == expected_text:
            return _context(reply["text"])
    return _context(expected_text)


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
    expected = "\n".join(lines)
    reply = NativeProbe.request("--completion-probe", "continuation-resume-brief", {
        "checkpoint": result.get("checkpoint") if isinstance(result.get("checkpoint"), str) else None,
        "work": result.get("work") if isinstance(result.get("work"), dict) else None,
        "reuse": result.get("reuse") if isinstance(result.get("reuse"), dict) else None,
    })
    if isinstance(reply, dict) and set(reply) == {"text"} and reply["text"] == expected:
        return reply["text"]
    return expected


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
