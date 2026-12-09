"""Choose a recorded task and navigate to its exact Codex conversation.

Owner: task-to-session navigation. Imports: work-card reads and subprocess.
Forbidden: session-file edits, work authorization, run resume, or auto-selection.
Caller: work-cards resume; tests: test_agent_work_card_resume.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from subprocess import run as _run
from uuid import UUID

from agent_work_cards import WORK_ID_RE, list_cards
from support.global_state import project_state_dir_target

MORU_INSTALL_HINT = (
    "Install moru to start workers with the Moru Core harness: "
    "see https://github.com/getmoru/moru-cli (README, Quick Start)."
)


def _is_runnable(candidate: str) -> bool:
    return bool(candidate) and os.path.isfile(candidate) and os.access(candidate, os.X_OK)


def moru_launcher(environ: Mapping[str, str] | None = None) -> str | None:
    """Resolve `moru`: $MORU_CLI_BIN, else ~/.local/bin/moru, else `moru` on PATH."""
    env = os.environ if environ is None else environ
    explicit = env.get("MORU_CLI_BIN", "").strip()
    if _is_runnable(explicit):
        return str(Path(explicit).resolve())
    home = env.get("HOME", "")
    if home:
        local = str(Path(home) / ".local" / "bin" / "moru")
        if _is_runnable(local):
            return str(Path(local).resolve())
    path = env.get("PATH", "")
    found = shutil.which("moru", path=path) if path else None
    return str(Path(found).resolve()) if found else None


def _session_id(card: dict) -> str:
    binding = card
    if not card.get("runtime") and not card.get("session_id"):
        # Older cards can use their own retained evidence; never guess latest.
        run_id = card.get("run_id") or card["work_id"]
        if not WORK_ID_RE.fullmatch(run_id):
            return ""
        try:
            evidence = project_state_dir_target(Path(card["project"])) / "runs" / run_id / "preflight.json"
            payload = json.loads(evidence.read_text(encoding="utf-8"))
            if payload.get("work", {}).get("id") != card["work_id"]:
                return ""
            binding = payload.get("runtime_session") or {}
        except (OSError, ValueError, AttributeError):
            return ""
    try:
        session = binding.get("session_id", "")
        if binding.get("runtime") == "codex" and str(UUID(session)) == session:
            return session
    except (ValueError, AttributeError, TypeError):
        pass
    return ""


def resume_task(project: Path) -> int:
    """Show task summaries, then run native resume only after explicit selection."""
    options = [(card, _session_id(card)) for card in list_cards(project, include_settled=True)]
    options = [(card, session) for card, session in options if session]
    if not options:
        raise ValueError("no tasks with a recorded Codex session in this repository")
    print("Codex tasks (choose a number; Enter cancels):")
    for number, (card, _session) in enumerate(options, 1):
        print(f"{number}. {card['summary']} [{card['state']}, {card['updated_at'][:10]}]")
    try:
        selection = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        return 0
    if not selection:
        return 0
    if not selection.isascii() or not selection.isdecimal() or not 1 <= int(selection) <= len(options):
        raise ValueError("choose a number from the displayed task list")
    _card, session = options[int(selection) - 1]
    launcher = moru_launcher()
    if not launcher:
        raise FileNotFoundError(MORU_INSTALL_HINT)
    # Run in the selected repository through the moru launcher so Moru Core harness applies.
    # The conversation and native permission flow decide subsequent actions.
    return _run(
        [launcher, "codex", "--harness", "--", "resume", session],
        cwd=project,
        check=False,
    ).returncode
