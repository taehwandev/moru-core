"""Inside the Moru app, delegated agents open as visible agent terminals instead of hidden processes.

owner: VisibleWorkers; allowed imports: Python stdlib and guarded native JSON probe;
forbidden imports: workflow mutators, subprocess execution, network;
callers/tests: claude_pretool_gate.decide (Claude and Codex), agy_hook_adapter.pre_tool,
tests/test_moru_visible_workers.py;
verification: python3 -m unittest tests.test_moru_visible_workers.

A session the Moru app started carries MORU_SESSION_ID and MORU_ADE_BIN. There, an in-process subagent
(Claude's Agent/Task/Workflow tools, Codex's spawn_agent family, AGY's invoke_subagent/run_subagent) or an agent CLI sent to the background (`agy -p … &`, `nohup codex exec …`,
Bash run_in_background) would run where the user cannot see it, so the gate refuses it and names
`moru-hook worker start`, which opens the same work as an agent terminal in the session's own Task (or gives it to an idle one it opened).
The same holds when the agent CLI sits inside a script the backgrounded command runs (`zsh run.sh neon &`,
`./write.sh brief.md` with run_in_background): the script file is read and checked the same way.
MORU_ALLOW_BACKGROUND_AGENTS=1 lifts the rule for a run the user asked to keep hidden.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

try:
    from agent_raw_agents_grant import RAW_AGENTS_GRANT_ENV, has_raw_agents_grant
    from support.native_probe_transport import NativeProbe
    from claude_bash_syntax import without_passive_heredocs
except ImportError:
    from scripts.agent_raw_agents_grant import RAW_AGENTS_GRANT_ENV, has_raw_agents_grant
    from scripts.support.native_probe_transport import NativeProbe
    from scripts.claude_bash_syntax import without_passive_heredocs

# Tools that start or hand work to an in-process subagent the Moru app cannot show, per runtime:
# Claude Code (Agent/Task, and Workflow, which fans out many hidden subagents), Codex's native multi-agent
# tools (spawn_agent starts one; resume_agent, followup_task and send_input give one new work), and AGY's
# invoke_subagent/run_subagent. Waiting on, listing or closing an agent stays allowed, and AGY's
# browser_subagent (browser automation, not a delegated worker) is not one of these.
CLAUDE_SUBAGENT_TOOLS = frozenset({"Agent", "Task", "Workflow"})
CODEX_SUBAGENT_TOOLS = frozenset({"spawn_agent", "resume_agent", "followup_task", "send_input"})
AGY_SUBAGENT_TOOLS = frozenset({"invoke_subagent", "run_subagent"})
# AGY built-in capability subagents (/browser, image generation) cannot run as Moru Labs.
AGY_ALLOWED_SUBAGENT_TYPES = frozenset({"browser", "image-generator"})
SUBAGENT_TOOLS = CLAUDE_SUBAGENT_TOOLS | CODEX_SUBAGENT_TOOLS | AGY_SUBAGENT_TOOLS
# An agent CLI asked for a non-interactive turn: `agy|claude|gemini … -p/--print`, `grok … -p/--single/--prompt-file`
# or `codex exec`.
_AGENT_TURN = re.compile(
    r"(?:^|[\s;(&|/`])(?:agy|claude|gemini)\b[^;&|\n]*?\s(?:-p|--print)\b"
    r"|(?:^|[\s;(&|/`])grok\b[^;&|\n]*?\s(?:-p|--single|--prompt-file|--prompt-json)\b"
    r"|(?:^|[\s;(&|/`])codex\s+exec\b"
)
_RAW_AGENT = re.compile(
    r"(?:^|[;|&()\n])\s*(?:(?:exec|nohup|setsid|env|command|time|then|do)\s+"
    r"|timeout\s+\S+\s+|[A-Za-z_]\w*=[^\s;&|]*\s+)*"
    r"(?:[^\s;&|()'\"/]+/|/)*(claude|codex|agy(?:-real)?|grok)(?=\s|$|[;&|)])"
    r"(?!\s+(?:--help|-h|--version|-V|execpolicy)(?:\s|$|[;&|)]))"
)
_MANAGED_CLI = frozenset({"claude", "codex", "agy", "agy-real", "grok"})
_COMMAND_PREFIX = frozenset({"exec", "nohup", "setsid", "env", "command", "time", "timeout", "then", "do"})
# Sent to the background: nohup/setsid/disown, or a single `&` (not `&&`) ending a command.
_BACKGROUND = re.compile(r"\b(?:nohup|setsid|disown)\b|(?<!&)&(?!&)\s*(?:$|[);\n]|\s)")
# Quoted text and here-document bodies are data (a script, a message, a file being written), not commands -- unless
# a shell is handed them as its script (`bash -c "…"`, `… | sh`, `sh <<EOF`).
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\s*(?:\n|$)", re.S)
# A script file the command runs: `sh|bash|zsh <file>`, `source <file>`, or a path in command position
# (optionally after nohup/setsid/exec/time/timeout/env), never a script merely passed to another command (`cat run.sh`).
_SCRIPT_RUN = re.compile(
    r"(?:^|[\s;(&|`])(?:(?:ba|z|da)?sh|source|\.)\s+([^\s;&|<>()`'\"]+)"
    r"|(?:^|[;(&|`])\s*(?:(?:nohup|setsid|exec|time|timeout\s+\S+|env(?:\s+\w+=\S*)*)\s+)*"
    r"((?:~|\.{1,2})?/[^\s;&|<>()`'\"]+|[^\s;&|<>()`'\"/]+\.(?:sh|zsh|bash))(?=\s|$|[;&|)])"
)
_SCRIPT_READ_LIMIT = 64 * 1024
_SHELL_SCRIPT = re.compile(r"(?:^|[\s;(&|/])(?:ba|z|da)?sh\b(?:\s+-[a-z]*c\b|\s*<<|\s*$)|\|\s*(?:ba|z|da)?sh\b")


def _shell_text(command: str) -> str:
    """The command as the shell runs it: data blanked out unless a shell is handed it as a script."""

    command = without_passive_heredocs(command)
    syntax = _QUOTED.sub("''", command)
    if _SHELL_SCRIPT.search(syntax):
        return command
    return _QUOTED.sub("''", _HEREDOC.sub("<<DATA\n", command))


def _scripts_run_agents(command: str, cwd: Path, pattern: re.Pattern = _AGENT_TURN) -> bool:
    """True when a script file this command runs contains an agent CLI turn (read up to 64 KiB, text only)."""

    for match in _SCRIPT_RUN.finditer(command):
        raw = match.group(1) or match.group(2)
        path = Path(raw).expanduser()
        path = path if path.is_absolute() else cwd / path
        try:
            if not path.is_file():
                continue
            with path.open("rb") as handle:
                data = handle.read(_SCRIPT_READ_LIMIT)
        except OSError:
            continue
        if b"\0" in data:
            continue
        if pattern.search(_shell_text(data.decode("utf-8", "replace"))):
            return True
    return False


def _raw_agent_command(command: str) -> bool:
    # The common direct form can use Rust. Shell chains and script inspection
    # retain the compatibility path, as do older installations.
    words = command.split(None, 1)
    if words and len(command) <= 4096:
        head = words[0]
        wrapped = head in _COMMAND_PREFIX or "=" in head
        if Path(head).name in _MANAGED_CLI or (wrapped and any(name in command for name in _MANAGED_CLI)):
            reply = NativeProbe.request("--completion-probe", "managed-worker-raw-cli", {"command": command})
            if isinstance(reply, dict) and reply.get("raw") is True:
                return True
    return _RAW_AGENT.search(command) is not None


def _worker() -> str:
    """The worker as a command that runs with any installed launcher (``moru-hook worker`` needs a fresh one)."""

    return f"python3 {Path(__file__).resolve().parent / 'agent_lab_worker.py'}"


def _message(what: str) -> str:
    run = _worker()
    return (
        f"{what} would run untracked and hidden from Moru. Use the tracked background worker instead: "
        f"`{run} start --runtime <claude|codex|agy|grok> --prompt-file <file|-> [--folder <dir>] [--once]` "
        "(a claude worker runs tracked in the background; codex/agy/grok, or `--visible`, open a terminal in this "
        "Task). "
        f"It prints its runId; `{run} status --run <runId>` shows progress and conversationId; "
        f"`{run} wait --run <runId>` returns its whole answer; until the work is fully done, give the "
        f"same worker its follow-ups with `{run} send --run <runId> --prompt-file <file|->` (resumes the same "
        "conversation). "
        "If the user authorizes a hidden run, set MORU_ALLOW_BACKGROUND_AGENTS=1 in the environment "
        "that launches this Moru session so its tool hooks inherit it. An inline Bash prefix only "
        "reaches the Bash command."
    )


def applies(environ: Mapping[str, str]) -> bool:
    """True inside a Moru app session that can open worker terminals, unless the user lifted the rule."""

    return (bool(environ.get("MORU_SESSION_ID", "").strip()) and bool(environ.get("MORU_ADE_BIN", "").strip())
            and environ.get("MORU_ALLOW_BACKGROUND_AGENTS") != "1")


def denial(
    tool_name: str,
    tool_input: Mapping[str, object],
    environ: Mapping[str, str],
    cwd: Path | None = None,
    *,
    session_id: str | None = None,
) -> str | None:
    """The reason to refuse this call, or None when it may run as asked."""

    working_dir = cwd or Path.cwd()
    command = _shell_text(str(tool_input.get("command") or "")) if tool_name == "Bash" else ""
    if command and environ.get("MORU_HARNESS_MODE") == "injected" and (
        _raw_agent_command(command) or _scripts_run_agents(command, working_dir, _RAW_AGENT)
    ) and not has_raw_agents_grant(environ, working_dir, session_id):
        return (
            "Start the agent through the Moru launcher in the target checkout: "
            "`moru <claude|codex|agy|grok> --harness -- <runtime args>`. "
            "Use the existing Moru session handoff when continuing an open worker."
        )
    if not applies(environ):
        return None
    if tool_name in AGY_SUBAGENT_TOOLS:
        subagent_type = str(
            tool_input.get("TypeName")
            or tool_input.get("typeName")
            or tool_input.get("type_name")
            or tool_input.get("subagent_type")
            or ""
        ).strip().lower()
        if subagent_type in AGY_ALLOWED_SUBAGENT_TYPES:
            return None
    if tool_name in SUBAGENT_TOOLS:
        return _message("A Workflow run of subagents" if tool_name == "Workflow" else f"A {tool_name} subagent")
    if tool_name != "Bash":
        return None
    if not (tool_input.get("run_in_background") is True or _BACKGROUND.search(command)):
        return None
    if _AGENT_TURN.search(command):
        return _message("A background agent CLI run")
    if _scripts_run_agents(command, working_dir):
        return _message("A background script that runs an agent CLI")
    return None
