"""Inside the Moru app, delegated agents open as visible Labs instead of hidden processes.

owner: VisibleWorkers; allowed imports: Python stdlib only;
forbidden imports: workflow mutators, subprocess execution, network;
callers/tests: claude_pretool_gate.decide, tests/test_moru_visible_workers.py;
verification: python3 -m unittest tests.test_moru_visible_workers.

A session the Moru app started carries MORU_SESSION_ID and MORU_ADE_BIN. There, an in-process subagent
(Claude's Agent/Task tool) or an agent CLI sent to the background (`agy -p … &`, `nohup codex exec …`,
Bash run_in_background) would run where the user cannot see it, so the gate refuses it and names
`moru-hook worker start`, which opens the same work as a Lab window in the session's own Task.
MORU_ALLOW_BACKGROUND_AGENTS=1 lifts the rule for a run the user asked to keep hidden.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

SUBAGENT_TOOLS = frozenset({"Agent", "Task"})
# An agent CLI asked for a non-interactive turn: `agy|claude|gemini … -p/--print` or `codex exec`.
_AGENT_TURN = re.compile(
    r"(?:^|[\s;(&|/`])(?:agy|claude|gemini)\b[^;&|\n]*?\s(?:-p|--print)\b"
    r"|(?:^|[\s;(&|/`])codex\s+exec\b"
)
# Sent to the background: nohup/setsid/disown, or a single `&` (not `&&`) ending a command.
_BACKGROUND = re.compile(r"\b(?:nohup|setsid|disown)\b|(?<!&)&(?!&)\s*(?:$|[);\n]|\s)")
# Quoted text and here-document bodies are data (a script, a message, a file being written), not commands -- unless
# a shell is handed them as its script (`bash -c "…"`, `… | sh`, `sh <<EOF`).
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\s*(?:\n|$)", re.S)
_SHELL_SCRIPT = re.compile(r"(?:^|[\s;(&|/])(?:ba|z|da)?sh\b(?:\s+-[a-z]*c\b|\s*<<|\s*$)|\|\s*(?:ba|z|da)?sh\b")


def _shell_text(command: str) -> str:
    """The command as the shell runs it: data blanked out unless a shell is handed it as a script."""

    if _SHELL_SCRIPT.search(command):
        return command
    return _QUOTED.sub("''", _HEREDOC.sub("<<DATA\n", command))


def _worker() -> str:
    """The Lab worker as a command that runs with any installed launcher (``moru-hook worker`` needs a fresh one)."""

    return f"python3 {Path(__file__).resolve().parent / 'agent_lab_worker.py'}"


def _message(what: str) -> str:
    run = _worker()
    return (
        f"{what} would run hidden from the Moru app. Open it as a visible Lab in this Task instead: "
        f"`{run} start --runtime <claude|codex|agy> --prompt-file <file|-> [--folder <dir>] [--once]` "
        f"prints its runId; `{run} wait --run <runId>` returns its whole answer (and closes a `--once` Lab: use "
        "`--once` for a one-off check or analysis that gets no follow-up); until the work is fully done, give the "
        f"same Lab its follow-ups with `{run} send --run <runId> --prompt-file <file|->` (a continued session costs "
        "less than a new one). "
        "Use MORU_ALLOW_BACKGROUND_AGENTS=1 only when the user asks for a hidden run."
    )


def applies(environ: Mapping[str, str]) -> bool:
    """True inside a Moru app session that can open Labs, unless the user lifted the rule."""

    return (bool(environ.get("MORU_SESSION_ID", "").strip()) and bool(environ.get("MORU_ADE_BIN", "").strip())
            and environ.get("MORU_ALLOW_BACKGROUND_AGENTS") != "1")


def denial(tool_name: str, tool_input: Mapping[str, object], environ: Mapping[str, str]) -> str | None:
    """The reason to refuse this call, or None when it may run as asked."""

    if not applies(environ):
        return None
    if tool_name in SUBAGENT_TOOLS:
        return _message(f"A {tool_name} subagent")
    if tool_name != "Bash":
        return None
    command = _shell_text(str(tool_input.get("command") or ""))
    if not _AGENT_TURN.search(command):
        return None
    if tool_input.get("run_in_background") is True or _BACKGROUND.search(command):
        return _message("A background agent CLI run")
    return None
