"""Tell heredoc text a program reads apart from shell text that runs.

owner: which heredoc bodies the shell never executes, and whether code handed
to an interpreter names a publication, a deletion or a mass signal;
allowed imports: the standard library and claude_bash_syntax;
forbidden imports: claude_pretool_gate, run evidence and execution;
callers/tests: claude_pretool_publication, claude_process_guard and
claude_scratch_effect; tests/test_claude_heredoc_bodies.py;
verification: unittest test_claude_heredoc_bodies.
"""

from __future__ import annotations

import re
from pathlib import Path

from claude_bash_syntax import _find_unquoted_heredoc, starts_comment

_READERS = frozenset(
    {"cat", "tee", "grep", "sort", "wc", "head", "tail", "jq", "git"}
)
_INTERPRETER_RE = re.compile(r"(?:python(?:\d+(?:\.\d+)*)?|node|bun|deno|ruby|perl)\Z")
_RUNS_CODE_RE = re.compile(r"(?<![\w.-])(?:python[\d.]*|node|bun|deno|ruby|perl)(?![\w.-])")
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*\Z")
_LEADING_WORDS = frozenset({"do", "then", "else", "{", "!", "time"})
# Outside the bodies, anything that could run captured or saved text: a shell,
# `eval`, `source`, a remote shell, or a program named only at run time.
_RUNS_TEXT_RE = re.compile(
    r"(?<![\w.-])(?:(?:ba|z|da|k|fi)?sh|eval|source|xargs|ssh|exec|parallel)(?![\w.-])"
    r"|(?:^|[;&|({\n]|\b(?:do|then|else|env|sudo|nohup|command)\b)[ \t]*[\"']?(?:\$(?!\()|`)"
    r"|(?:^|[;&|\n])[ \t]*\.[ \t]"
)
_CODE_RISK_RE = re.compile(
    r"\bgit\b[\s\S]{0,80}?\b(?:push|tag|merge(?!-)|reset|clean|branch|worktree)\b"
    r"|\bgh\b[\s\S]{0,40}?\b(?:pr|release|api|repo|workflow)\b"
    r"|\b(?:npm|pnpm|yarn|cargo|twine)\b[\s\S]{0,40}?\b(?:publish|upload)\b"
    r"|\b(?:vercel|wrangler|netlify|firebase|supabase)\b|package-release|notarytool"
    r"|\brmtree\b|\bos\.(?:remove|unlink|rmdir|removedirs)\b"
    r"|\.(?:unlink|rmdir)(?:Sync)?\(|\brm(?:Sync)?\s*\(|\brm\b[\"',\s]+-\w*[rf]"
    r"|\b(?:pkill|killall|killpg)\b|\bkill\b[\"',\s]+-"
)


def code_is_risky(code: str) -> bool:
    """Whether interpreter code names a publication, deletion or mass signal."""

    return bool(_CODE_RISK_RE.search(code))


def split_heredocs(command: str) -> "tuple[str, list[str]] | None":
    """The shell text without unexecuted bodies, and the interpreter code in them.

    A body saved to a file counts as code when the line also runs an interpreter.
    None keeps the caller's stricter reading: an unterminated or expanding
    body, a body fed to a shell or an unknown program, two on one line, or a
    line that could run captured text later.
    """

    if "\n" not in command or "<<" not in command:
        return command, []
    if "\r" in command:
        return None
    lines = command.split("\n")
    kept: list[str] = []
    code: list[str] = []
    saved: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        found = _find_unquoted_heredoc(line) if "<<" in line else None
        if found is None:
            kept.append(line)
            index += 1
            continue
        start, end, strip_tabs, quoted, tag = found
        kind = _reader_kind(line[:start], line[end:])
        if not kind or starts_comment(line) or line.endswith("\\") or "<<" in line[end:]:
            return None
        # `<<<` opens no body, and neither does a line that continues the one
        # before it or lies inside a quote opened earlier.
        earlier = "\n".join(kept)
        if line[:start].endswith("<") or earlier.endswith("\\") or _leaves_quote_open(earlier):
            return None
        stop = next(
            (probe for probe in range(index + 1, len(lines))
             if (lines[probe].lstrip("\t") if strip_tabs else lines[probe]) == tag),
            None,
        )
        if stop is None:
            return None
        body = "\n".join(lines[index + 1:stop])
        if not quoted and (re.search(r"[$`]", body) or re.search(r"\\$", body, re.M)):
            return None
        if kind == "code":
            code.append(body)
        elif re.search(r">|\btee\b", line[:start] + line[end:]):
            saved.append(body)
        kept.append(line[:start] + " " + line[end:])
        index = stop + 1
    if not code and len(kept) == len(lines):
        return command, []
    text = "\n".join(kept)
    if _RUNS_TEXT_RE.search(text):
        return None
    return text, code + (saved if _RUNS_CODE_RE.search(text) else [])


def _leaves_quote_open(text: str) -> bool:
    """Whether a quote in `text` is still open at its end; a comment is read as shell text."""

    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        index += 1
    return bool(quote)


def _reader_kind(before: str, after: str) -> str:
    """`data`, `code`, or "" when a program on the line might be a shell."""

    kind = "data"
    heads = [re.split(r"[;&|(`]", before)[-1], *re.split(r"\|", after)[1:]]
    for head in heads:
        words = head.split()
        while words and (words[0] in _LEADING_WORDS or _ASSIGNMENT_RE.match(words[0])):
            words.pop(0)
        name = Path(words[0]).name if words else ""
        if _INTERPRETER_RE.match(name):
            kind = "code"
        elif name not in _READERS:
            return ""
    return kind
