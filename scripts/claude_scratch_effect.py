"""Re-read a write whose every visible target is scratch.

owner: whether a command called mutating only writes to temp, so it is judged
by what is left once those writes are set aside;
allowed imports: the standard library, claude_bash_syntax, claude_bash_readonly,
claude_command_effect and claude_heredoc_bodies;
forbidden imports: claude_pretool_gate, run evidence and execution;
callers/tests: claude_pretool_gate._call_scope; tests/test_claude_scratch_effect.py;
verification: unittest test_claude_scratch_effect.
"""

from __future__ import annotations

import re
from pathlib import Path

from claude_bash_readonly import bash_command_kind, bash_invocation
from claude_bash_syntax import DISCARD_TARGETS, scratch_write_target
from claude_command_effect import command_effect
from claude_heredoc_bodies import code_is_risky, split_heredocs

# Utilities whose every operand is written, with the short options understood.
_UTILITIES = {"rm": "rf", "mkdir": "p", "touch": "", "rmdir": ""}
_SEPARATORS = frozenset({";", "&&", "||", "|", "&"})
_REDIRECTS = frozenset({">", ">>"})


def effect_beyond_scratch(command: str, cwd: Path) -> "tuple[str, str] | None":
    """The effect left after dropping proven scratch writes, else None.

    Only consulted for a command already called mutating. Interpreter code
    that names a publication or deletion keeps that verdict.
    """

    split = split_heredocs(command)
    if split is None or any(code_is_risky(code) for code in split[1]):
        return None
    effective, tokens, simple = bash_invocation(
        {"tool_input": {"command": split[0]}}, cwd
    )
    if not tokens:
        return None
    tokens = _without_scratch_utilities(_without_discards(tokens))
    kind = bash_command_kind(tokens, simple, effective)
    effect = command_effect(tokens, simple, kind)
    return effect if effect[0] in {"read_only", "unknown"} else None


def _without_discards(tokens: list[str]) -> list[str]:
    """Drop output to the discard sink, which scratch redirects were read as."""

    output: list[str] = []
    index = 0
    while index < len(tokens):
        if tokens[index] in _REDIRECTS and tokens[index + 1:index + 2] and (
            tokens[index + 1] in DISCARD_TARGETS
        ):
            index += 2
            continue
        output.append(tokens[index])
        index += 1
    return output


def _without_scratch_utilities(tokens: list[str]) -> list[str]:
    """Replace each file-utility step confined to scratch with `true`."""

    output: list[str] = []
    step: list[str] = []
    for token in [*tokens, ""]:
        if token and token not in _SEPARATORS:
            step.append(token)
            continue
        output.extend(["true"] if _confined(step) else step)
        if token:
            output.append(token)
        step = []
    return output


def _confined(step: list[str]) -> bool:
    if not step or step[0] not in _UTILITIES:
        return False
    options = [word for word in step[1:] if word.startswith("-") and word != "--"]
    operands = [word for word in step[1:] if not word.startswith("-")]
    known = _UTILITIES[step[0]]
    return (
        bool(operands)
        and all(known and re.fullmatch(f"-[{known}]+", word) for word in options)
        # No cwd: a relative operand is never proven, whatever `cd` ran before.
        and all(
            Path(word).is_absolute() and scratch_write_target(word, None)
            for word in operands
        )
    )
