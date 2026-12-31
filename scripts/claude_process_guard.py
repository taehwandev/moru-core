"""Reject fan-out signals before ordinary writable-run admission.

owner: shell termination policy; allowed imports: stdlib, claude_bash_syntax
and claude_heredoc_bodies;
forbidden imports: execution and lifecycle writers; callers/tests: claude_pretool_gate
and test_claude_process_guard; verification: unittest test_claude_process_guard.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from claude_bash_syntax import (
    CLAUSE_WORDS, SUBSTITUTION_PLACEHOLDER, SUBSTITUTION_RE,
    command_behind_wrappers, shell_c_payload, single_quote_masked,
)
from claude_heredoc_bodies import code_is_risky, split_heredocs

DENIAL = ("Broad process termination blocked. Use one recorded PID you started "
          "(verify cwd and parent first) or agent_shell_run.py stop.")
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
_BREAKS = ";&|()\n"
_LOOKUP = re.compile(r"\b(?:pgrep|lsof|ps)\b")


def unsafe_termination(command: str) -> bool:
    """Inspect executable positions, including nested shell text, never run it."""
    # Split before joining lines: `\` at the end of a quoted body joins nothing.
    split = split_heredocs(command)
    if split is not None and not any(code_is_risky(code) for code in split[1]):
        command = split[0]
    command = command.replace("\\\n", "")
    normalized = command.translate(str.maketrans("", "", "\\'\""))
    if "kill" not in normalized:
        return False
    try:
        return _inspect(command, bool(_LOOKUP.search(normalized)), 0)
    except (ValueError, RecursionError):
        # Ambiguous syntax around a possible signal must not fall through.
        return True


def _inspect(command: str, lookup: bool, depth: int) -> bool:
    if depth > 16:
        return True
    # Peel innermost substitutions first, keeping outer quoting intact.
    while matches := list(SUBSTITUTION_RE.finditer(single_quote_masked(command))):
        parts = []
        start = 0
        for match in matches:
            left, right = match.span(1 if match.group(1) is not None else 2)
            body = command[left:right]
            if _inspect(body, lookup, depth + 1):
                return True
            parts.extend((command[start:match.start()], SUBSTITUTION_PLACEHOLDER))
            start = match.end()
        command = "".join(parts) + command[start:]
        depth += 1
        if depth > 16:
            return True
    lexer = shlex.shlex(command, posix=True, punctuation_chars=_BREAKS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    for word in lexer:
        if word and not word.strip(_BREAKS):
            if _unsafe_command(words, lookup, depth):
                return True
            words = []
        else:
            words.append(word)
    return _unsafe_command(words, lookup, depth)


def _unsafe_command(words: list[str], lookup: bool, depth: int) -> bool:
    while words:
        if words[0] in CLAUSE_WORDS | {"{", "builtin", "noglob"}:
            words = words[1:]
        elif redirect := re.fullmatch(r"\d*[<>]{1,2}(.*)", words[0]):
            words = words[1 if redirect.group(1) else 2:]
        else:
            break
    argv = command_behind_wrappers(words)
    if argv is None:
        # Opaque wrappers (especially xargs) may append arbitrary targets.
        return any(Path(arg).name in {"pkill", "killall", "kill"}
                   or ("kill" in arg and _inspect(arg, lookup, depth + 1))
                   for arg in words[1:])
    if not argv:
        return False
    name = Path(re.split(r"[<>]", argv[0], maxsplit=1)[0]).name
    if name in {"pkill", "killall"}:
        return True
    if name in _SHELLS:
        body, understood = shell_c_payload(argv, 1)
        if body:
            return _inspect(body, lookup, depth + 1)
        return not understood and any("kill" in arg for arg in argv[1:])
    if name == "eval":
        return _inspect(" ".join(argv[1:]), lookup, depth + 1)
    if name == "kill":
        return _unsafe_kill(argv[1:], lookup or SUBSTITUTION_PLACEHOLDER in argv)
    return False


def _unsafe_kill(args: list[str], indirect: bool) -> bool:
    # Consume the signal first: -1 can mean SIGHUP or an all-process target.
    listing = args[:1] in (["-l"], ["-L"], ["--list"])
    if args[:1] in (["-s"], ["-n"]):
        args = args[2:]
    elif args and re.fullmatch(r"-[A-Za-z0-9]+", args[0]):
        args = args[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    if not listing and any(re.match(r"(?:[+-]?0+|-0*1)(?:[<>]|$)", arg) for arg in args):
        return True
    return indirect and not (len(args) == 1 and re.fullmatch(r"[1-9][0-9]*", args[0]) is not None)
