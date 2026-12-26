#!/usr/bin/env python3
"""Adapt Antigravity lifecycle hooks to Moru's shared gates.

Antigravity runs a hook command with a camelCase JSON payload on stdin and reads
a JSON verdict from stdout. Moru's gates speak Claude Code's payload, so this
module only translates; every policy decision stays in the gate it calls.

Events:
- ``pre-invocation``: deliver the advisory workflow route and the request's task
  guidance once per user input, plus any unread ``required_docs`` for an active
  run (and again after a compaction ``CHECKPOINT``), as system messages.
- ``pre-tool``: run the shared pre-mutation gate for run_command/write_file/
  edit_file. A deny is enforced; an ask is passed on only when someone can answer it, otherwise it is a
  deny that names the approval needed. MORU_AGY_GATE=advisory makes both a note (adapter_gate_policy.py).
  Inside the Moru app invoke_subagent/run_subagent (and a backgrounded agent CLI)
  are always refused in favour of a visible agent terminal.
- ``stop``: run the shared Stop gate; its block becomes ``continue`` once. For a session routed
  through the web 3D skill it then runs the independent page verifier and sends failures back
  for a fix (at most twice); when the verifier cannot run it reminds once to mark unobserved
  properties as unverified.

Every failure allows: a gate that traps a session is worse than one that misses.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from agy_hook_state import (
    already_delivered,
    canonical_project_entry,
    continuations_for,
    count_continuation,
    has_any_delivered,
    has_delivered,
    has_inflight_background_task,
    record_process_session,
    release_process_session,
    session_id,
    workspace,
)
from agy_hook_verify import unverified_reminder, verify_in_session
import adapter_gate_policy
import agy_required_docs_hook
from moru_project_leader import denial as project_leader_denial
from moru_visible_workers import AGY_SUBAGENT_TOOLS, denial as hidden_worker_denial

SCRIPTS = Path(__file__).resolve().parent
RUNTIME = "antigravity"
EDIT_TOOLS = {"write_file": "Write", "edit_file": "Edit"}
READ_TOOLS = {"read_file", "view_file"}
_BINARY_READ_EXTENSIONS = frozenset({
    ".glb", ".blend", ".fbx", ".usdz", ".usd", ".stl", ".3ds",
    ".pyc", ".pyo", ".so", ".dylib", ".dll", ".exe", ".o", ".a", ".wasm", ".bin",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".jar", ".class",
    ".ttf", ".otf", ".woff", ".woff2", ".sqlite", ".sqlite3", ".db", ".icns", ".ico",
})
_MEDIA_READ_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf",
    ".wav", ".mp3", ".mp4", ".mov", ".webm", ".ogg", ".flac", ".m4a",
})
UNCHANGED_NOTE = "unchanged since this session already received it"
TIMEOUT_SECONDS = 25


def run_script(name: str, args: list[str], stdin: dict | str, cwd: str, env: dict | None = None) -> str:
    text = stdin if isinstance(stdin, str) else json.dumps(stdin)
    if os.environ.get("MORU_ADAPTER_SUBPROCESS", "").strip() != "1":
        try:
            from agent_inprocess import run_hook_script_inprocess

            return run_hook_script_inprocess(
                SCRIPTS / name, args, text, Path(cwd) if cwd else None, env
            )
        except Exception:  # noqa: BLE001 - fall back to subprocess on unexpected import issues
            pass
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        input=text, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
        cwd=cwd if Path(cwd).is_dir() else None, env={**os.environ, **(env or {})}, check=False,
    )
    return result.stdout


def parse_json(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


INDEPENDENT_CHECK_NOTICE = (
    "When you stop, an independent check opens the finished page in a real browser, uses its main action, drags and "
    "scrolls over the scene, and sends failures back. Before you finish, look at the running page yourself once, in its "
    "default view and while the main action runs, as the UI visual verification skill asks; a single pass is enough. "
    "Say in your final report what you could not verify."
)


def independent_check_available() -> bool:
    """Only promise the independent check when this session can actually run it."""

    try:
        sys.path.insert(0, str(SCRIPTS / "page_verify"))
        import verify

        return verify.can_observe()
    except Exception:  # noqa: BLE001 - a missing check just means no notice
        return False


_AUTOLOADED_OR_FOREIGN_INSTRUCTIONS = frozenset({"AGENTS.md", "GEMINI.md", "CLAUDE.md", "CODEX.md"})
_OPEN_INSTRUCTIONS_STEP = "- Open the selected project's runtime instruction files before project work."


def _compaction_count(payload: dict, known: int | None = None) -> int:
    transcript = Path(str(payload.get("transcriptPath") or ""))
    if not transcript.is_file():
        return 0
    if known is not None:
        return known
    try:
        from support.native_doc_transcript import NativeDocTranscript

        native_count = NativeDocTranscript.agy_compaction_count(transcript)
        if native_count is not None:
            return native_count
        from agent_required_doc_delivery import is_compaction

        with transcript.open(encoding="utf-8", errors="replace") as handle:
            return sum(
                1 for line in handle
                if '"CHECKPOINT"' in line and is_compaction(parse_json(line))
            )
    except Exception:  # noqa: BLE001 - transcript inspection is best-effort
        return 0


def _resolved_dir(raw: str) -> Path | None:
    try:
        return Path(raw).expanduser().resolve() if raw else None
    except (OSError, RuntimeError):
        return None


def _trim_autoloaded_workspace_entry(entry: str, payload: dict) -> str:
    """Drop redundant instruction-read prompts when AGY already auto-loaded the workspace AGENTS.md."""

    lines = entry.splitlines()
    selected = next((line[9:].strip() for line in lines if line.startswith("project: ")), "")
    selected_dir = _resolved_dir(selected)
    workspaces = {d for item in (payload.get("workspacePaths") or []) if (d := _resolved_dir(str(item)))}
    if selected_dir is None or selected_dir not in workspaces or not (selected_dir / "AGENTS.md").is_file():
        return entry
    kept: list[str] = []
    index, saw_instructions, remaining = 0, False, []
    while index < len(lines):
        if lines[index] == "instruction_files:":
            saw_instructions = True
            index += 1
            while index < len(lines) and lines[index].startswith("- "):
                if lines[index][2:].strip() not in _AUTOLOADED_OR_FOREIGN_INSTRUCTIONS:
                    remaining.append(lines[index])
                index += 1
            if remaining:
                kept.extend(["instruction_files:", *remaining])
            continue
        if saw_instructions and not remaining and lines[index] == _OPEN_INSTRUCTIONS_STEP:
            index += 1
            continue
        kept.append(lines[index])
        index += 1
    return "\n".join(kept)


def _prompt_guidance_steps(payload: dict, context: agy_required_docs_hook.InvocationContext) -> list[dict]:
    sid = session_id(payload)
    cwd = workspace(payload)
    prompt = str(payload.get("lastUserInput") or "")
    input_key = f"{cwd}\0{_compaction_count(payload, context.compactions)}\0{prompt}"
    # Antigravity fires PreInvocation before every model step in a turn, not only
    # once on UserPromptSubmit. Short-circuit before spawning subprocesses once
    # this exact (workspace, compaction-epoch, user-input) was already processed.
    if sid and prompt.strip() and has_delivered(sid, input_key, "input"):
        return []
    # The scripts below may open, settle or rebind a run, so the runs read before them no longer count.
    context.runs.clear()
    claude = {"session_id": sid, "cwd": cwd, "prompt": prompt, "hook_event_name": "UserPromptSubmit"}
    route = run_script("workflow.py", ["route", "triage", "--advisory", "--hook-stdin"], claude, cwd,
                       {"SPILL_AI_TOOL": RUNTIME, "MORU_LEAD_GUIDANCE_BY_ADAPTER": "1"}).strip()
    try:
        from agent_lead_keyword import deliver_lead_guidance

        lead_text = deliver_lead_guidance(Path(cwd), sid, prompt) if cwd else ""
    except Exception:  # noqa: BLE001 - lead guidance must never break route delivery
        lead_text = ""
    try:
        from agent_mailbox_hook import deliver_mailbox_text

        mailbox_text = deliver_mailbox_text(Path(cwd), RUNTIME, sid) if (cwd and sid) else ""
    except Exception:  # noqa: BLE001 - mailbox must never break route delivery
        mailbox_text = ""
    if not route and not lead_text and not mailbox_text:
        return []
    unchanged = UNCHANGED_NOTE in route
    if unchanged and not prompt.strip() and not lead_text and not mailbox_text:
        return []
    answer_first = "read-only answer_first" in route
    entry = "" if answer_first else run_script(
        "agent-entry.py", ["--runtime", RUNTIME, "--cwd", cwd, "--no-default-search-roots",
                           "--request", prompt], "", cwd).strip()
    if entry:
        entry = _trim_autoloaded_workspace_entry(entry, payload)
        if entry and sid and already_delivered(sid, canonical_project_entry(entry), "project_entry"):
            entry = ""
    if sid and prompt.strip():
        already_delivered(sid, input_key, "input")
    base = "" if unchanged else route
    if base and sid:
        if answer_first and has_any_delivered(sid, "advisory_route"):
            base = ""
        elif already_delivered(sid, base, "advisory_route"):
            base = ""
    parts = [part for part in (base, f"## Project entry\n{entry}" if entry else "", lead_text, mailbox_text) if part]
    text = "\n\n".join(parts).strip()
    if not text:
        return []
    if "web-3d-interaction" in entry and independent_check_available():
        text += "\n\n" + INDEPENDENT_CHECK_NOTICE
    if already_delivered(sid, text):
        return []
    return [{"systemMessage": {"systemMessage": text}}]


def _required_docs_steps(payload: dict, context: agy_required_docs_hook.InvocationContext) -> list[dict]:
    try:
        answer = agy_required_docs_hook.respond(payload, context=context)
    except Exception:  # noqa: BLE001 - required-doc delivery must never break route delivery
        return []
    steps = answer.get("injectSteps") if isinstance(answer, dict) else None
    return steps if isinstance(steps, list) else []


def pre_invocation(payload: dict) -> dict:
    record_process_session(payload)
    context = agy_required_docs_hook.invocation_context(payload)
    try:
        guidance = _prompt_guidance_steps(payload, context)
    except Exception:  # noqa: BLE001 - fail open so required-doc delivery still runs
        guidance = []
    steps = [*guidance, *_required_docs_steps(payload, context)]
    return {"injectSteps": steps} if steps else {}


def partial_read_note(args: dict, conversation: str) -> str:
    """Tell the agent once when it asks for only part of a skill document.

    A skill is guidance to be read to its end; a model that picks a round line
    range silently skips whatever follows it. Only the request and the file's
    line count are compared, never the file's meaning.
    """

    path = Path(str(args.get("Path") or args.get("AbsolutePath") or ""))
    if path.name != "SKILL.md":
        return ""
    from support.native_doc_transcript import agy_skill_read_note

    note = agy_skill_read_note(path, args.get("StartLine"), args.get("EndLine"))
    if note is None:
        note = _partial_read_note_python(path, args)
    return "" if not note or already_delivered(conversation, note, "partial-read") else note


def _partial_read_note_python(path: Path, args: dict) -> str:
    try:
        total = len(path.read_text(encoding="utf-8").splitlines())
        first, last = int(args.get("StartLine") or 1), int(args.get("EndLine") or total)
    except (OSError, ValueError):
        return ""
    if first <= 1 and last >= total:
        return ""
    return (f"{path.name} in {path.parent.name} has {total} lines and you asked for {first}-{last}. A skill is "
            f"guidance to read to its end: read lines {last + 1}-{total} (or the whole file) before relying on it.")


def _media_header_valid(suffix: str, head: bytes) -> bool:
    if suffix == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in {".jpg", ".jpeg"}:
        return head.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if suffix == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if suffix == ".pdf":
        return head.startswith(b"%PDF-")
    if suffix == ".wav":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    return True


def binary_read_denial(args: dict, cwd: str) -> str:
    """Deny read_file on binary assets or empty/malformed media that crash AGY with HTTP 400."""

    raw = str(args.get("Path") or args.get("AbsolutePath") or "").strip()
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_absolute() and cwd:
        path = Path(cwd) / path
    suffix = path.suffix.lower()
    if suffix in _BINARY_READ_EXTENSIONS:
        return (
            f"Do not open binary asset {path.name} ({suffix}) with read_file: "
            "AGY treats unsupported binary payloads as media and can abort with HTTP 400 INVALID_ARGUMENT. "
            "Inspect metadata with shell tools (ls -lh, file, python3) instead."
        )
    if suffix not in _MEDIA_READ_EXTENSIONS:
        return ""
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        if size == 0:
            return (
                f"Do not open empty media file {path.name} (0 bytes) with read_file: "
                "empty media data aborts AGY with HTTP 400 INVALID_ARGUMENT."
            )
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError:
        return ""
    if not _media_header_valid(suffix, head):
        return (
            f"Do not open malformed media file {path.name} ({suffix} header mismatch) with read_file: "
            "corrupted media data aborts AGY with HTTP 400 INVALID_ARGUMENT. Inspect it with shell tools instead."
        )
    return ""


def _native_tool_input(name: str, args: dict) -> tuple[str, dict] | None:
    """Replay selectors against the original event before passing any input to the gate."""
    command = name == "run_command"
    daemon = command and args.get("IsDaemon") is True
    has_path = not command and bool(args.get("Path"))
    try:
        from support.native_probe_transport import NativeProbe

        plan = NativeProbe.request("--completion-probe", "agy-pretool-plan", {
            "name": name, "daemon": daemon, "has_path": has_path})
    except Exception:  # noqa: BLE001 - a failed translation must still reach the Python gate
        return None
    if type(plan) is not dict or set(plan) != {"tool", "field", "source", "background"}:
        return None
    if plan["background"] is not daemon:
        return None
    if command:
        if (plan["tool"], plan["field"], plan["source"]) != ("Bash", "command", "CommandLine"):
            return None
    elif (plan["tool"] != EDIT_TOOLS[name] or plan["field"] != "file_path"
          or plan["source"] != ("Path" if has_path else "TargetFile")):
        return None
    values = {plan["field"]: str(args.get(plan["source"]) or "")}
    if plan["background"]:
        values["run_in_background"] = True
    return plan["tool"], values


def _response_plan(decision: object, specific: dict) -> dict:
    policy = decision in {"deny", "ask"}
    reason = bool(specific.get("permissionDecisionReason"))
    context = bool(specific.get("additionalContext"))
    source = "permissionDecisionReason" if reason else ("additionalContext" if context else None)
    expected = {"policy": policy, "source": source}
    if not policy and not source:
        return expected
    try:
        from support.native_probe_transport import NativeProbe

        reply = NativeProbe.request("--completion-probe", "agy-pretool-response", {
            "decision": decision if policy else "allow", "has_reason": reason, "has_context": context,
        })
    except Exception:  # A probe error must not turn a denial into the adapter's fail-open verdict.
        return expected
    if type(reply) is dict and reply == expected and reply["policy"] is policy:
        return reply
    return expected


def pre_tool(payload: dict) -> dict:
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    cwd = workspace(payload)
    record_process_session(payload)
    if name in READ_TOOLS:
        denial = binary_read_denial(args, cwd)
        if denial:
            return {"decision": "deny", "reason": denial}
        note = partial_read_note(args, session_id(payload))
        return {"decision": "allow", "reason": note} if note else {"decision": "allow"}
    if name in AGY_SUBAGENT_TOOLS:
        # A native AGY subagent runs hidden from the Moru app; enforced like a background agent CLI.
        hidden = hidden_worker_denial(name, args, os.environ, Path(cwd) if cwd else None, session_id=session_id(payload))
        return {"decision": "deny", "reason": hidden} if hidden else {"decision": "allow"}
    if name != "run_command" and name not in EDIT_TOOLS:
        return {"decision": "allow"}
    translated = _native_tool_input(name, args)
    if translated is not None:
        tool, tool_input = translated
    elif name == "run_command":
        # IsDaemon is agy's background run, the same as Claude's run_in_background.
        background = {"run_in_background": True} if args.get("IsDaemon") is True else {}
        tool, tool_input = "Bash", {"command": str(args.get("CommandLine") or ""), **background}
    else:
        path = args.get("Path") or args.get("TargetFile") or ""
        tool, tool_input = EDIT_TOOLS[name], {"file_path": str(path)}
    if name == "run_command":
        # Inside the Moru app a delegated agent opens as a visible agent terminal; this rule is enforced even when the
        # rest of the workflow gate only advises (MORU_AGY_GATE=advisory).
        hidden = hidden_worker_denial(tool, tool_input, os.environ, Path(cwd) if cwd else None, session_id=session_id(payload))
        if hidden:
            return {"decision": "deny", "reason": hidden}
    # An HQ project leader only delegates; like the hidden-agent rule this holds even when the gate only advises.
    leader = project_leader_denial(tool, tool_input, os.environ, Path(cwd) if cwd else None)
    if leader:
        return {"decision": "deny", "reason": leader}
    claude = {"session_id": session_id(payload), "cwd": cwd, "tool_name": tool, "tool_input": tool_input,
              "hook_event_name": "PreToolUse"}
    transcript = str(payload.get("transcriptPath") or "")
    if transcript:
        claude["transcript_path"] = transcript
    try:
        out = parse_json(run_script("claude_pretool_gate.py", [], claude, cwd, {"MORU_PRETOOL_RUNTIME": RUNTIME}))
    except Exception as error:  # noqa: BLE001 - a gate that could not run allows, visibly
        return {"decision": "allow", "reason": adapter_gate_policy.failure_note(error)}
    specific = out.get("hookSpecificOutput") if isinstance(out.get("hookSpecificOutput"), dict) else {}
    decision = specific.get("permissionDecision")
    plan = _response_plan(decision, specific)
    reason = str(specific[plan["source"]]) if plan["source"] else ""
    if plan["policy"]:
        decision, reason = adapter_gate_policy.apply(RUNTIME, decision, reason)
        return {"decision": decision, "reason": reason}
    verdict = {"decision": "allow"}
    if reason:
        verdict["reason"] = reason
    return verdict


def stop(payload: dict) -> dict:
    verdict = _stop_verdict(payload)
    if verdict.get("decision") != "continue" and not has_inflight_background_task(payload):
        release_process_session(payload)
    return verdict


def _stop_request_fields(execution: int, counter: dict) -> dict:
    repeated = execution >= 1
    # A repeated execution already activates Stop even with a malformed counter.
    continued = not repeated and int(counter.get("continuations", 0)) >= 1
    active = repeated or continued
    expected = {"hook_event_name": "Stop", "stop_hook_active": active}
    try:
        from support.native_probe_transport import NativeProbe

        reply = NativeProbe.request("--completion-probe", "agy-stop-request", {
            "repeated": repeated, "continued": continued,
        })
    except Exception:  # Probe failure must never skip the Stop gate.
        return expected
    if type(reply) is dict and reply == expected and reply["stop_hook_active"] is active:
        return reply
    return expected


def _stop_verdict(payload: dict) -> dict:
    if payload.get("error") == "rate_limit":
        from agent_leader_quota import rejected_until
        signal = {**payload, "cwd": workspace(payload), "session_id": session_id(payload)}
        if rejected_until(signal, "agy"):
            from agent_mailbox_hook import retry_rejected_turn
            retry_rejected_turn(signal, RUNTIME)
        return {}
    if has_inflight_background_task(payload):
        return {}
    cwd = workspace(payload)
    try:
        execution = int(payload.get("executionNum") or 0)
    except (TypeError, ValueError):
        execution = 0
    counter_path, counter = continuations_for(payload)
    claude = {"session_id": session_id(payload), "cwd": cwd, **_stop_request_fields(execution, counter)}
    out = parse_json(run_script("claude_stop_gate.py", [], claude, cwd, {"MORU_STOP_RUNTIME": RUNTIME}))
    if out.get("decision") == "block":
        count_continuation(counter_path, counter)
        return {"decision": "continue", "reason": str(out.get("reason") or "")}
    ran, verdict = verify_in_session(payload)
    if not ran:
        verdict = unverified_reminder(payload, execution)
    if verdict.get("decision") == "continue":
        count_continuation(counter_path, counter)
    return verdict


HANDLERS = {"pre-invocation": pre_invocation, "pre-tool": pre_tool, "stop": stop}
FAIL_OPEN = {"pre-invocation": {}, "pre-tool": {"decision": "allow"}, "stop": {}}


def main(argv: list[str]) -> int:
    event = argv[1] if len(argv) > 1 else ""
    if event not in HANDLERS:
        return 0
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        verdict = HANDLERS[event](payload if isinstance(payload, dict) else {})
    except Exception:  # noqa: BLE001 - a failing adapter must never trap the session
        verdict = FAIL_OPEN[event]
    print(json.dumps(verdict, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
