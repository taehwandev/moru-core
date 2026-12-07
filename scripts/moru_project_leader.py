"""A project leader delegates: it reads, answers and starts or follows up sub runs, but never changes anything itself.

owner: ProjectLeaderGate; allowed imports: Python stdlib, claude_bash_readonly, claude_bash_syntax (classification only);
forbidden imports: workflow mutators, subprocess execution, network;
callers/tests: claude_pretool_gate.decide (Claude and Codex), agy_hook_adapter.pre_tool, grok_hook_adapter.pre_tool,
tests/test_moru_project_leader.py;
verification: python3 -m unittest tests.test_moru_project_leader.

A session is a project's HQ leader when its MORU_SESSION_ID is the `sessionId` of the running leader that
`<project>/.moru/hq/owner.json` names (schema 1, `kind: "leader"`, `state: "running"`), the project being the nearest
folder at or above the session's cwd that has that file. Every other session (its sub runs, the owner's own sessions,
sessions outside HQ) is not touched by this rule.

For a leader the shape is an allowlist, not a denylist of mutating programs: a list of build tools, package managers
and file commands never ends, while what a leader needs to change state is short and known. A file edit tool is
refused outright. A shell command passes only when every part of it is one of:
- a command the read-only classifier proves writes nothing, except a test or build runner (a check is a sub run's job);
- Moru Core's sub-run CLI (`agent_sub_run.py`, proved as Moru's own script), which writes the lead's HQ files;
- a Moru lifecycle hook through the installed launcher or `agent-hook.py`;
- `$MORU_ADE_BIN session list|read`, which only reads the app's sessions.
Output redirected into a file makes any command a write. A here-document only feeds the command its text.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

LEADER_REFUSAL = "리더는 직접 바꾸지 않아요: agent_sub_run.py start(또는 followup --run <id>)로 서브런에 맡기세요."

EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit", "ApplyPatch", "apply_patch"})
SHELL_TOOLS = frozenset({"Bash"})
_OWNER_MAX_BYTES = 16 * 1024
_MAX_LEVELS = 12
_SAFE_SESSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_HEREDOC_START = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_ADE_BIN = frozenset({"$MORU_ADE_BIN", "${MORU_ADE_BIN}"})
_ADE_READS = frozenset({"list", "read"})


def _read_owner(project: Path) -> dict | None:
    """`<project>/.moru/hq/owner.json` as a dict, read without following a symlink at any level; None otherwise."""

    path = project
    for part in (".moru", "hq"):
        path = path / part
        try:
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                return None
        except OSError:
            return None
    try:
        fd = os.open(path / "owner.json", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _OWNER_MAX_BYTES:
            return None
        data = json.loads(os.read(fd, _OWNER_MAX_BYTES + 1).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    return data if isinstance(data, dict) else None


def leader_project(env: Mapping[str, str], cwd: Path | None) -> Path | None:
    """The project this session leads, or None when it is no running HQ leader."""

    session = str(env.get("MORU_SESSION_ID") or "").strip()
    if not session or not _SAFE_SESSION.match(session) or cwd is None:
        return None
    folder = cwd.expanduser()
    for _ in range(_MAX_LEVELS):
        if (folder / ".moru" / "hq" / "owner.json").exists() or (folder / ".moru" / "hq" / "owner.json").is_symlink():
            owner = _read_owner(folder)
            if (owner and owner.get("schema") == 1 and owner.get("kind") == "leader"
                    and owner.get("state") == "running" and owner.get("sessionId") == session):
                return folder
            return None
        if folder.parent == folder:
            return None
        folder = folder.parent
    return None


def _without_heredoc_bodies(command: str) -> str:
    """Each `<<WORD … WORD` here-document replaced by an input from /dev/null: its body is only text."""

    out: list[str] = []
    rest = command
    while True:
        match = _HEREDOC_START.search(rest)
        if not match:
            out.append(rest)
            return "".join(out)
        line_end = rest.find("\n", match.end())
        if line_end < 0:
            out.append(rest)
            return "".join(out)
        out.append(rest[:match.start()] + "< /dev/null" + rest[match.end():line_end + 1])
        body = rest[line_end + 1:]
        lines = body.split("\n")
        for index, line in enumerate(lines):
            if line.strip() == match.group(2):
                rest = "\n".join(lines[index + 1:])
                break
        else:
            return "".join(out)  # an unterminated here-document is all body


def _segment_allowed(segment: list[str], cwd: Path) -> bool:
    from claude_bash_readonly import (
        _is_hq_lead_cli, _is_test_runner_command, _launcher_hook_tokens, simple_command_kind, strip_env_assignments,
    )

    command = strip_env_assignments(segment) or []
    if not command:
        return False
    if _is_hq_lead_cli(command) or _launcher_hook_tokens(command):
        return True
    if command[0] in _ADE_BIN:
        return len(command) > 2 and command[1] == "session" and command[2] in _ADE_READS
    if _is_test_runner_command(command):
        return False
    return simple_command_kind(command, cwd) == "read_only"


def shell_allowed(command: str, cwd: Path) -> bool:
    """Whether every part of a leader's shell command is on the leader's allowlist."""

    from claude_bash_readonly import bash_invocation
    from claude_bash_syntax import command_segments, shell_keyword_command

    inner_cwd, tokens, _simple = bash_invocation({"tool_input": {"command": _without_heredoc_bodies(command)}}, cwd)
    if not tokens:
        return False
    segments = command_segments(tokens)
    if not segments:
        return False  # an output redirection into a file, or nothing parseable
    commands = [shell_keyword_command(segment) for segment in segments]
    return all(_segment_allowed(part, inner_cwd) for part in commands if part)


def denial(tool_name: str, tool_input: Mapping[str, object], env: Mapping[str, str], cwd: Path | None) -> str | None:
    """The refusal for a leader's state-changing tool call, or None when the call is allowed or not a leader's."""

    if tool_name not in EDIT_TOOLS and tool_name not in SHELL_TOOLS:
        return None
    project = leader_project(env, cwd)
    if project is None:
        return None
    if tool_name in EDIT_TOOLS:
        return LEADER_REFUSAL
    command = str(tool_input.get("command") or "")
    return None if shell_allowed(command, cwd or project) else LEADER_REFUSAL
