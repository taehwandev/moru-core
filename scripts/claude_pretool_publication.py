"""What a command publishes while its run is still open.

Owner: the publication hold -- whether any segment of a command line pushes,
tags, opens or merges a pull request, or runs a project publication, and
whether a wrapper hides the program so that cannot be read.
Allowed imports: the standard library, claude_bash_syntax,
claude_bash_raw_lines, claude_bash_git, claude_bash_xargs,
claude_command_effect, claude_worktree_gate and support.native_probe_transport.
Forbidden imports: claude_pretool_gate and run evidence; a hold is decided
from the command alone.
Callers/tests: claude_pretool_gate (which re-exports these names);
tests/test_claude_pretool_gate.py, test_claude_pretool_merge_and_loops.py,
test_claude_shell_parser_parity.py.
Verification: those modules.
"""

from __future__ import annotations

import re
from pathlib import Path

from claude_bash_git import git_subcommand
from claude_bash_raw_lines import raw_command_segments, read_substitutions
from claude_bash_syntax import (
    CLAUSE_WORDS,
    ENV_NAME_RE,
    LOOP_CLOSING_WORDS,
    SHELL_PROGRAMS,
    SHELL_STRUCTURE_WORDS,
    command_behind_wrappers,
    computed_word,
    shell_c_payload,
    single_quote_masked,
    without_passive_heredocs,
)
from claude_bash_xargs import xargs_runs_local_program
from claude_command_effect import github_pr_merge, github_publication, vercel_deployment
from claude_worktree_gate import project_publication_kind
from support.native_probe_transport import NativeProbe

PUBLICATION_LEAVES_THIS_MACHINE = frozenset({"push", "tag"})
_SHELL_RUN_VALUED_OPTIONS = frozenset({"--project", "--name", "--timeout", "--quota-exit-code"})
_APPLE_UPLOAD_TOOLS = frozenset({"package-release.py", "xcrun", "notarytool", "altool"})

# What an unreadable line must carry before an open run holds it: a word a
# publication is spelled with, or a construct that names its program only at
# run time (`eval`, `bash -c "$x"`, `$cmd ...`, `git $action`).
_PUBLICATION_SIGNAL = re.compile(
    r"agent_shell_run\.py|\b(?:push|publish|release|deploy|upload|tag|eval)\b|\bmerge\b(?!-)"
    r"|\bgh\b"
    r"|(?:^|[;&|({]|\b(?:do|then|else|xargs|exec|command|env|nohup|sudo|time|nice|timeout)\b|\s-c)"
    r"\s*[\"']?\$"
    r"|\bgit\b[^\n;&|]*\s[\"']?\$"
    r"|\bxargs\b[^\n;&|]*\bgit\b"
)


def open_run_publication_hold(
    command: str, root: Path | None = None, cwd: Path | None = None
) -> str:
    """`publication_hold` as an open run applies it.

    An unreadable line used to be held whatever it was. A heredoc, a subshell
    or a loop is unreadable to the segment reader, so `cd x && (npm run dev &)`
    or `python3 - <<EOF` was refused as a possible publication: in one week of
    transcripts 121 of 136 holds were that, against 15 real pushes, tags and
    releases. A hidden publication still has to name a publishing word or hide
    its program; a line that does neither runs only what it says.
    """

    command = without_passive_heredocs(command)
    held = publication_hold(command, root=root, cwd=cwd)
    if held == "unreadable" and not _PUBLICATION_SIGNAL.search(command):
        return ""
    return held


def _native_publication_before_finish_reason(root: Path, unreadable: bool) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-publication-policy",
        {
            "kind": "publication_before_finish_reason",
            "root": str(root),
            "unreadable": bool(unreadable),
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"reason"}
        and isinstance(reply["reason"], str)
        and reply["reason"].startswith("Moru lifecycle: ")
    ):
        return reply["reason"]
    return None


def _native_shell_run_unwrap(command: list[str]) -> tuple[bool, list[str] | None, bool] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-publication-policy",
        {"kind": "shell_run_unwrap", "command": command},
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"is_shell_run", "wrapped", "readable"}
        or type(reply["is_shell_run"]) is not bool
        or type(reply["readable"]) is not bool
    ):
        return None
    wrapped = reply["wrapped"]
    if wrapped is not None and not (
        isinstance(wrapped, list) and all(isinstance(item, str) for item in wrapped)
    ):
        return None
    if not reply["is_shell_run"] and (wrapped is not None or not reply["readable"]):
        return None
    if not reply["readable"] and wrapped is not None:
        return None
    return reply["is_shell_run"], wrapped, reply["readable"]


def _native_apple_upload(argv: list[str]) -> bool | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-publication-policy",
        {"kind": "apple_upload", "argv": argv},
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"is_apple_upload"}
        and type(reply["is_apple_upload"]) is bool
    ):
        return reply["is_apple_upload"]
    return None


def publication_before_finish_reason(root: Path, *, unreadable: bool = False) -> str:
    """Said from both places that can answer a publishing command."""

    native_reason = _native_publication_before_finish_reason(root, unreadable)
    if native_reason is not None:
        return native_reason
    if unreadable:
        return (
            f"Moru lifecycle: this session's run in {root} is still open, and "
            "this command hides the program it runs behind a wrapper, so "
            "whether it publishes cannot be read. Next: spell the command "
            "plainly, or record the route's remaining gates, run the review "
            "hook and run finish."
        )
    return (
        f"Moru lifecycle: this session's run in {root} is still open, so no gate "
        "ledger is closed and no review attestation covers what this would "
        "publish. Next: record the route's remaining gates, run the review "
        "hook, then run finish. Publication still requires matching action "
        "authority and unchanged finished inputs."
    )


def publishes_before_finish(tokens: list[str]) -> str:
    """Why this is held while its run is open: `publishes`, `unreadable`, or "".

    Only reached from the active-run branch, so the run has not finished: no
    gate ledger is closed and no review attestation covers what is about to
    leave. A local commit stays out of this set because it can be amended or
    reset, and a task legitimately commits while it works; a push, and the pull
    request opened from it, is what other people start acting on.

    `unreadable` is a wrapper that hides its program. Releasing those meant
    `env -S`, `env -P` and `command` each walked the publication straight out,
    and each was a separate option nobody had enumerated yet.
    """

    return _segment_hold(tokens, 0)


def publication_hold(
    command: str,
    depth: int = 0,
    root: Path | None = None,
    cwd: Path | None = None,
    wrappers: int = 0,
) -> str:
    """The strongest hold any segment of this command line asks for.

    Running only on a lone simple command let `git push && echo done` past,
    and calling every chain unreadable refused `bash -c "echo hi; echo bye"`.
    Segments answer both: one publishing segment holds the line, and a line
    whose segments all read and none publish is left alone.

    Each `$(...)` body is judged like any command line; the word left behind
    is data unless it lands where a program name goes, where `_segment_hold`
    still calls it computed.
    """

    if depth >= 3 or wrappers > 4:
        return "unreadable"
    command = without_passive_heredocs(command)
    read = read_substitutions(
        command, lambda body: publication_hold(body, depth + 1, root, cwd, wrappers), "publishes"
    )
    if read is None:
        return "unreadable"
    command, verdict = read
    if verdict == "publishes":
        return "publishes"
    segments = raw_command_segments(command, drop_redirect_targets=True)
    if segments is None:
        return "unreadable"
    # Expansion by the outer shell can splice arguments or rewrite a -c
    # program before the runner receives it. Guard-generated bodies are
    # single-quoted and are parsed only at their own shell level.
    for tokens in segments:
        if wrappers or any("agent_shell_run.py" in token for token in tokens):
            argv = command_behind_wrappers(tokens)
            if argv and (_shell_run_args(argv) is not None or Path(argv[0]).name in SHELL_PROGRAMS):
                if computed_word(single_quote_masked(command)):
                    verdict = "unreadable"
        found = _segment_hold(tokens, depth, root, cwd, wrappers)
        if found == "publishes":
            return "publishes"
        if found == "unreadable":
            verdict = "unreadable"
    return verdict


def _shell_run_args(command: list[str]) -> "list[str] | None":
    """Arguments to `agent_shell_run.py`, or None if this is another program."""

    head = Path(command[0]).name
    if head == "agent_shell_run.py":
        return command[1:]
    if head.startswith("python"):
        index = 1
        while index < len(command) and command[index] in {"-B", "-u"}:
            index += 1
        if index < len(command) and Path(command[index]).name == "agent_shell_run.py":
            return command[index + 1:]
    return None


def _shell_run_wrapped_command(arguments: list[str]) -> "tuple[list[str] | None, bool]":
    """Extract the wrapped command behind `agent_shell_run.py start/run`."""

    if not arguments:
        return None, True
    if arguments[0] in {"-h", "--help"}:
        return (None, True) if len(arguments) == 1 else (None, False)
    if arguments[0] in {"step", "stop", "wait"}:
        return None, True
    if arguments[0] not in {"start", "run"}:
        return None, False
    rest = arguments[1:]
    if rest in (["-h"], ["--help"]):
        return None, True
    index = 0
    while index < len(rest):
        token = rest[index]
        if token == "--":
            wrapped = rest[index + 1:]
            return (wrapped, True) if wrapped else (None, False)
        if token in {"--heavy", "--passthrough"}:
            index += 1
            continue
        if token.startswith("-"):
            name, has_eq, value = token.partition("=")
            if name not in _SHELL_RUN_VALUED_OPTIONS:
                return None, False
            if has_eq:
                if not value:
                    return None, False
                index += 1
            else:
                if index + 1 >= len(rest) or rest[index + 1].startswith("-"):
                    return None, False
                index += 2
            continue
        return rest[index:], True
    return None, False


def _segment_hold(
    tokens: list[str],
    depth: int,
    root: Path | None = None,
    cwd: Path | None = None,
    wrappers: int = 0,
) -> str:
    """One simple command: what it publishes, or that its program is hidden."""

    if depth >= 3 or wrappers > 4:
        return "unreadable"
    command = command_behind_wrappers(tokens)
    if command is None:
        return "" if xargs_runs_local_program(tokens) else "unreadable"
    if not command:
        return ""
    head = command[0]
    # A loop or conditional is read, not refused: each clause word carries at
    # most one ordinary command, which is judged like any other segment, so
    # `for u in a b; do curl ...; done` is the curl it runs and
    # `if true; then git push; fi` is still the push.
    if head in LOOP_CLOSING_WORDS:
        return "" if len(command) == 1 else "unreadable"
    if head in CLAUSE_WORDS:
        return _segment_hold(command[1:], depth, root, cwd, wrappers) if len(command) > 1 else ""
    if head == "for":
        # The word list is data. `$(...)` in it was already judged, and an
        # arithmetic `for ((...))` header is not modelled.
        plain = len(command) >= 2 and ENV_NAME_RE.fullmatch(command[1]) and (
            len(command) == 2 or command[2] == "in"
        )
        return "" if plain else "unreadable"
    if head == "[[":
        balanced = len(command) >= 3 and command[-1] == "]]" and "]]" not in command[1:-1]
        return "" if balanced else "unreadable"
    # Checked on what the reader returned, so `! (git push)` is seen as the
    # construct it is rather than as a command called `!`.
    if not head or head in SHELL_STRUCTURE_WORDS or head[0] in "({":
        return "unreadable"
    # A program the shell computes -- `$cmd push`, `bash -c "$cmd"`,
    # `$(echo git) push`, `eval "$cmd"` -- names nothing this can read.
    if computed_word(head) or Path(head).name == "eval":
        return "unreadable"
    if Path(command[0]).name in SHELL_PROGRAMS:
        payload, readable = shell_c_payload(command, 1)
        if not readable or (payload is not None and payload.startswith("-")):
            return "unreadable"
        # `bash script.sh` runs a script, which is an ordinary program.
        return (
            publication_hold(payload, depth + 1, root, cwd, wrappers)
            if payload is not None
            else ""
        )
    if any("agent_shell_run.py" in token for token in command):
        unwrapped = _native_shell_run_unwrap(command)
        if unwrapped is not None:
            is_shell_run, wrapped, readable = unwrapped
        else:
            shell_run_args = _shell_run_args(command)
            if shell_run_args is not None:
                wrapped, readable = _shell_run_wrapped_command(shell_run_args)
                is_shell_run = True
            else:
                is_shell_run, wrapped, readable = False, None, True
        if is_shell_run:
            if not readable:
                return "unreadable"
            if wrapped is None:
                return ""
            # The runner passes argv directly. Only a literal shell -c reparses
            # its argument. Charge transport separately from shell recursion.
            if Path(wrapped[0]).name in SHELL_PROGRAMS and wrapped[1:2] == ["-c"]:
                if len(wrapped) < 3 or wrapped[2].startswith("-"):
                    return "unreadable"
                return publication_hold(wrapped[2], depth, root, cwd, wrappers + 1)
            return _segment_hold(wrapped, depth, root, cwd, wrappers + 1)
    program = Path(command[0]).name
    if _apple_upload(command):
        return "publishes"
    if program == "git":
        subcommand, _arguments = git_subcommand(command)
        if subcommand and computed_word(subcommand):
            return "unreadable"
        return "publishes" if subcommand in PUBLICATION_LEAVES_THIS_MACHINE else ""
    # Every merge spelling is held before finish; only the admitted one is
    # later let through by a finished run.
    if github_publication(command) or github_pr_merge(command) or vercel_deployment(command):
        return "publishes"
    if root is not None:
        return project_publication_kind(root, command, cwd or root)
    return ""


def _apple_upload(argv: list[str]) -> bool:
    """Signing and local packaging do not upload. Notarization does."""
    if not argv:
        return False
    tool = Path(argv[0]).name
    if tool not in _APPLE_UPLOAD_TOOLS and not (
        tool.startswith("python")
        and any(Path(arg).name in _APPLE_UPLOAD_TOOLS for arg in argv[1:] if not arg.startswith("-"))
    ):
        return False
    native_upload = _native_apple_upload(argv)
    if native_upload is not None:
        return native_upload
    if tool.startswith("python"):
        tool = next((Path(arg).name for arg in argv[1:] if not arg.startswith("-")), "")
    if tool == "package-release.py":
        # argparse accepts unambiguous abbreviations, including --n.
        return any(arg.startswith(("--n", "--upload")) for arg in argv[1:])
    if tool in {"xcrun", "notarytool", "altool"}:
        return ("notarytool" in {tool, *argv[1:]} and "submit" in argv
                or any(arg.startswith("--upload-") for arg in argv[1:]))
    return False
