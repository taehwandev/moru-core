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
import pwd
import re
import shlex
import stat
from collections.abc import Mapping
from pathlib import Path

LEADER_REFUSAL = (
    "리더는 직접 바꾸지 않아요. 승인된 작업은 위임 승인을 따로 묻지 말고 모루 서브런에 맡기세요. "
    "이어지는 일은 followup --run <id>, 새로 직접 받은 일은 agent_sub_run.py intake --request-file - 후 "
    "start --for <id>를 쓰세요. 서버 종료·캐시 정리 등 코드 변경 없는 운영 작업은 --task-kind ops로 "
    "기존 폴더에서 실행하세요. 푸시·배포·로그인 변경·추가 비용은 별도 승인이 필요해요."
)

EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit", "ApplyPatch", "apply_patch"})
SHELL_TOOLS = frozenset({"Bash", "Monitor"})
_OWNER_MAX_BYTES = 16 * 1024
_MAX_LEVELS = 12
_SAFE_SESSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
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


def recovery_allowed(project: Path, cwd: Path) -> bool:
    """Authorize only the current leader's own HQ or an explicit workspace member."""
    try:
        lead = leader_project(os.environ, cwd.resolve(strict=True))
        if not lead or project.resolve(strict=True) != project:
            return False
        if lead == project:
            return True
        if any(not (p / ".git").is_dir() or (p / ".git").is_symlink() for p in (lead, project)):
            return False
        # Neither a checkout's context file nor shell-supplied discovery overrides confer authority.
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        registry = home / ".moru/projects.json"
        info = registry.lstat()
        if (registry.resolve(strict=True) != registry or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid() or info.st_mode & 0o022):
            return False
        groups = json.loads(registry.read_text(encoding="utf-8"))["workspace_groups"]
        bindings = []
        for group in groups:
            if group.get("disabled"):
                continue
            members = [m for m in group["members"] if not m.get("disabled")]
            paths = [m.get("root") or m.get("path") or "" for m in members]
            roots = [home / raw[2:] if raw.startswith("~/") else Path(raw) for raw in paths]
            if project in roots:
                role = group.get("lead_role")
                leaders = [root for root, member in zip(roots, members) if member.get("role") == role]
                bindings.append(isinstance(role, str) and bool(role.strip()) and leaders == [lead]
                                and roots.count(project) == roots.count(lead) == 1)
        return bindings == [True]
    except (AttributeError, KeyError, TypeError, OSError, RuntimeError, ValueError):
        return False


def _segment_allowed(segment: list[str], cwd: Path, *, read_only: bool) -> bool:
    from claude_bash_readonly import (
        _is_hq_lead_cli, _is_test_runner_command, _launcher_hook_tokens, simple_command_kind, strip_env_assignments,
    )

    command = strip_env_assignments(segment) or []
    if not command:
        return False
    if not read_only and (_is_hq_lead_cli(command) or _launcher_hook_tokens(command)):
        return True
    if command[0] in _ADE_BIN:
        return len(command) > 2 and command[1] == "session" and command[2] in _ADE_READS
    if _is_test_runner_command(command):
        return False
    if command == ["uptime"] or (command[0] == "sysctl" and len(command) > 1
                                  and set(command[1:]) <= {"vm.loadavg", "hw.ncpu", "vm.swapusage"}):
        return True
    if command in (["break"], ["continue"]):
        return True
    return simple_command_kind(command, cwd) == "read_only"


def shell_allowed(command: str, cwd: Path, *, read_only: bool = False) -> bool:
    """Whether every part of a leader's shell command is on the leader's allowlist."""

    from claude_bash_syntax import (
        SUBSTITUTION_PLACEHOLDER, _shell_lines, command_segments, computes_text, has_unresolvable_expansion,
        mask_substitutions, shell_keyword_command, substitution_bodies, unmodelled_operator,
        without_fd_duplications, without_passive_heredocs,
    )

    # Match the whole pipeline before shell normalization. Only numeric PID
    # output may supply the final ps argument, never an executable or flags.
    if re.fullmatch(
        r"""ps -o [a-zA-Z0-9_,%.=]+ -p (?P<quote>"?)\$\(pgrep (?:-[fx] )?(?:[a-zA-Z0-9_./]+|'[a-zA-Z0-9_./ -]+')"""
        r"""(?: \| (?:paste -sd, -|tr '\\n' ','))?\)(?P=quote)""", command.strip(),
    ):
        return True
    command = without_passive_heredocs(command)
    if SUBSTITUTION_PLACEHOLDER in command:
        return False
    bodies = substitution_bodies(command)
    # Keep substitution output in a loop word list or a local filename binding.
    # Neither position can use the expanded text as an executable or an option.
    masked = mask_substitutions(command) if bodies else command
    if bodies and (len(bodies) != 1 or not re.match(
        rf"^\s*(?:for [a-z] in |f=){SUBSTITUTION_PLACEHOLDER}\s*[;\n]", masked,
    ) or not shell_allowed(bodies[0], cwd, read_only=True)):
        return False
    normalized = _shell_lines(masked)
    if not normalized or computes_text(normalized) or has_unresolvable_expansion(normalized) or "<<" in normalized:
        return False
    try:
        lexer = shlex.shlex(normalized, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return False
    if unmodelled_operator(tokens):
        return False
    segments = command_segments(without_fd_duplications(tokens))
    if not segments:
        return False  # an output redirection into a file, or nothing parseable
    if bodies and segments[0] == [f"f={SUBSTITUTION_PLACEHOLDER}"]:
        segments.pop(0)
    if any(segment[0] == "select" or (segment[0] == "for" and (
        len(segment) < 3 or segment[1] not in {"f", "i", "j", "k", "d", "dir", "repo", "wt"} or segment[2] != "in"
    )) for segment in segments):
        return False
    commands = [part for segment in segments if (part := shell_keyword_command(segment))]
    loop = any(segment[0] in {"for", "while", "until"} for segment in segments)
    return bool(commands) and all(
        _segment_allowed(part, cwd, read_only=read_only or bool(bodies) or loop) for part in commands
    )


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
    if shell_allowed(command, cwd or project, read_only=tool_name == "Monitor"):
        return None
    # Never echo arguments, paths or heredoc contents into a refusal.
    for marker, reason in (("<<", "heredoc"), ("$(", "명령 치환"), (">", "출력 리디렉션"),
                           ("sysctl", "sysctl 옵션 또는 키"), ("for ", "반복 변수 또는 본문")):
        if marker in command:
            return f"{LEADER_REFUSAL} 차단 항목은 {reason}입니다."
    return LEADER_REFUSAL
