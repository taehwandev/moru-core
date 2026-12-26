"""Choose a recorded task and navigate to its exact Codex conversation.

Owner: task-to-session navigation. Imports: work-card reads, shared moru launcher resolver, subprocess.
Forbidden: session-file edits, work authorization, run resume, or auto-selection.
Caller: work-cards resume; tests: test_agent_work_card_resume.
"""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import run as _run
from uuid import UUID

from agent_work_cards import WORK_ID_RE, list_cards
from support.bg_worker_protocol import require_moru_launcher
from support.global_state import project_state_dir_target
from support.native_cards import NativeCards
from support.native_probe_transport import NativeProbe


def _exact_resume_reply(reply: object, expected: dict) -> dict:
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[k]) is type(expected[k]) for k in expected)
    ):
        return reply
    return expected


def _is_canonical_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except (ValueError, AttributeError, TypeError):
        return False


def _session_id(card: dict, *, use_native: bool = True) -> str:
    card_runtime = card.get("runtime") or ""
    card_session = card.get("session_id") or ""
    card_work_id = str(card.get("work_id") or "")
    card_run_id = str(card.get("run_id") or "")
    has_evidence = False
    ev_work_id = ev_runtime = ev_session = None
    expected_sid, source = "", "rejected"
    if card_runtime or card_session:
        if card_runtime == "codex" and _is_canonical_uuid(card_session):
            expected_sid, source = card_session, "direct"
    else:
        # Older cards can use their own retained evidence; never guess latest.
        run_id = card_run_id or card_work_id
        if not WORK_ID_RE.fullmatch(run_id):
            source = "invalid_run_id"
        else:
            try:
                evidence = project_state_dir_target(Path(card["project"])) / "runs" / run_id / "preflight.json"
                payload = json.loads(evidence.read_text(encoding="utf-8"))
                has_evidence = True
                raw_wid = (payload.get("work") or {}).get("id") if isinstance(payload, dict) else None
                ev_work_id = raw_wid if isinstance(raw_wid, str) else None
                binding = payload.get("runtime_session") or {} if isinstance(payload, dict) else {}
                if isinstance(binding, dict):
                    ev_runtime = binding.get("runtime") if isinstance(binding.get("runtime"), str) else None
                    ev_session = binding.get("session_id") if isinstance(binding.get("session_id"), str) else None
                if ev_work_id != card_work_id:
                    source = "work_id_mismatch"
                elif ev_runtime == "codex" and _is_canonical_uuid(ev_session):
                    expected_sid, source = str(ev_session), "legacy"
            except (OSError, ValueError, AttributeError):
                source = "missing_evidence"
    if use_native and isinstance(card_runtime, str) and isinstance(card_session, str):
        verdict = _exact_resume_reply(
            NativeProbe.request("--completion-probe", "work-cards-resume-policy", {
                "kind": "resolve_session_binding",
                "card_runtime": card_runtime, "card_session_id": card_session,
                "card_work_id": card_work_id, "card_run_id": card_run_id,
                "has_evidence": has_evidence, "evidence_work_id": ev_work_id,
                "evidence_runtime": ev_runtime, "evidence_session_id": ev_session,
            }),
            {"session_id": expected_sid, "source": source},
        )
        return verdict["session_id"]
    return expected_sid


def _format_resume_menu(bindings: list[tuple[dict, str]], *, use_native: bool = True) -> list[list[str]]:
    menu = [
        [f"{number}. {card['summary']} [{card['state']}, {card['updated_at'][:10]}]", session]
        for number, (card, session) in enumerate(
            ((c, s) for c, s in bindings if _is_canonical_uuid(s)), 1
        )
    ]
    expected = (
        {"valid": True, "error": "", "menu": menu}
        if menu else {"valid": False, "error": "no tasks with a recorded Codex session in this repository", "menu": []}
    )
    if use_native and len(bindings) <= 256:
        entries = [
            {"summary": str(c.get("summary") or ""), "state": str(c.get("state") or ""),
             "updated_at": str(c.get("updated_at") or ""), "session_id": str(s or "")}
            for c, s in bindings
        ]
        verdict = _exact_resume_reply(
            NativeProbe.request("--completion-probe", "work-cards-resume-policy", {
                "kind": "format_menu", "entries": entries,
            }),
            expected,
        )
    else:
        verdict = expected
    if not verdict["valid"]:
        raise ValueError(verdict["error"])
    return verdict["menu"]


def _parse_resume_selection(raw_selection: str, sessions: list[str], *, use_native: bool = True) -> tuple[str, str]:
    selection = raw_selection.strip()
    if not selection:
        expected = {"action": "cancel", "index": None, "session_id": "", "error": ""}
    elif not selection.isascii() or not selection.isdecimal() or not 1 <= int(selection) <= len(sessions):
        expected = {"action": "error", "index": None, "session_id": "",
                    "error": "choose a number from the displayed task list"}
    else:
        idx = int(selection) - 1
        sid = sessions[idx]
        if not _is_canonical_uuid(sid):
            expected = {"action": "error", "index": None, "session_id": "", "error": "invalid recorded session id"}
        else:
            expected = {"action": "select", "index": idx, "session_id": sid, "error": ""}
    if use_native and len(sessions) <= 256:
        verdict = _exact_resume_reply(
            NativeProbe.request("--completion-probe", "work-cards-resume-policy", {
                "kind": "parse_selection", "raw_selection": raw_selection,
                "option_count": len(sessions), "sessions": sessions,
            }),
            expected,
        )
    else:
        verdict = expected
    if verdict["action"] == "error":
        raise ValueError(verdict["error"])
    return verdict["action"], verdict["session_id"]


def _build_resume_command(launcher: str, session: str, *, use_native: bool = True) -> list[str]:
    ok = bool(launcher) and "\x00" not in launcher and _is_canonical_uuid(session)
    expected = (
        {"valid": True, "argv": [launcher, "codex", "--harness", "--", "resume", session], "error": ""}
        if ok else {"valid": False, "argv": [], "error": "invalid resume launch arguments"}
    )
    verdict = _exact_resume_reply(
        NativeProbe.request("--completion-probe", "work-cards-resume-policy", {
            "kind": "build_launch_command", "launcher": launcher, "session_id": session,
        }),
        expected,
    ) if use_native else expected
    if not verdict["valid"]:
        raise ValueError(verdict["error"])
    return verdict["argv"]


def resume_task(project: Path) -> int:
    """Show task summaries, then run native resume only after explicit selection."""
    native_attempted = NativeProbe.available()
    use_native = not native_attempted
    options = NativeCards.resume_menu(project)
    if options is None:
        bindings = [(card, _session_id(card, use_native=use_native))
                    for card in list_cards(project, include_settled=True)]
        options = _format_resume_menu(bindings, use_native=use_native)
    if not options:
        raise ValueError("no tasks with a recorded Codex session in this repository")
    print("Codex tasks (choose a number; Enter cancels):")
    for line, _session in options:
        print(line)
    try:
        raw_selection = input("> ")
    except (EOFError, KeyboardInterrupt):
        return 0
    action, session = _parse_resume_selection(raw_selection, [s for _, s in options], use_native=use_native)
    if action == "cancel":
        return 0
    launcher = require_moru_launcher()
    # Run in the selected repository through the moru launcher so Moru Core harness applies.
    # The conversation and native permission flow decide subsequent actions.
    return _run(
        _build_resume_command(launcher, session, use_native=use_native),
        cwd=project,
        check=False,
    ).returncode
