"""Effects of standalone HQ leader commands.

A leader may not change anything itself, so the commands that hand work out must pass: `agent_sub_run.py` with one of
the actions below, on the leader's own primary checkout, spelled literally. Request and brief text may
arrive on stdin from a quoted here-document or one literal `printf`/`echo` pipe; nothing else may surround it.

Owner: HQ leader shell admission. Allowed imports: stdlib, shell syntax and
classification, project registry reader, leader identity reader. Forbidden
imports: HQ writers, Git operations and runtime execution.
Callers/tests: claude_pretool_gate, tests/test_claude_pretool_target_protection.py.
Verification: python3 -m unittest tests.test_claude_pretool_target_protection.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

from agent_project_search import load_registry, registry_project_path
from claude_bash_moru_scripts import allowlisted_cli_args
from claude_bash_readonly import _is_hq_lead_cli, _trusted_installed_executable
from claude_bash_syntax import (
    SHELL_PUNCTUATION, _find_unquoted_heredoc, single_quote_masked, starts_comment, unmodelled_operator,
)
from moru_project_leader import leader_project

HQ_MARK_READ = "hq_mark_read"
HQ_CLOSE_RECEIPT = "hq_close_receipt"
HQ_LEAD_CONTROL = "hq_lead_control"
HQ_RECEIPT_KINDS = frozenset({HQ_MARK_READ, HQ_CLOSE_RECEIPT, HQ_LEAD_CONTROL})
_SHELL_EXPANSION = re.compile(r"[$`~*?\[\]{}!()\r\n]")
_RUNTIMES = frozenset({"claude", "codex", "agy", "grok"})
_EFFECTS = frozenset({"read", "local_write", "git_write", "external_write", "destructive"})
_EFFECT_CHOICES = {"--requested-effect": _EFFECTS, "--approved-effect": _EFFECTS}
# action: (flags, valued options, the option that may read stdin). `--allow-raw-agents` is deliberately absent.
# `start --target` only writes a request in the leader's own HQ folder: Moru Control decides whether the repository is in
# scope, and the sub run gets its own worktree, preflight and effect approval there.
_CONTROL_ACTIONS: dict[str, tuple[frozenset[str], frozenset[str], str | None]] = {
    "intake": (frozenset(), frozenset({"--request-file", "--title"}), "--request-file"),
    "start": (
        frozenset({"--terminal", "--madang-ticket", "--no-madang-ticket"}),
        frozenset({"--runtime", "--isolation", "--brief-file", "--budget", "--wait", "--for", "--command",
                   "--model", "--target", *_EFFECT_CHOICES}),
        "--brief-file",
    ),
    "followup": (
        frozenset(),
        frozenset({"--run", "--run-id", "--runtime", "--brief-file", "--budget", "--wait", *_EFFECT_CHOICES}),
        "--brief-file",
    ),
    "delegate": (
        frozenset(),
        frozenset({"--for", "--to", "--brief-file", "--wait", "--runtime", "--model", *_EFFECT_CHOICES}),
        "--brief-file",
    ),
    "hand": (frozenset(), frozenset({"--for", "--session", "--brief-file"}), "--brief-file"),
    "stop": (frozenset(), frozenset({"--run", "--run-id", "--shell-run"}), None),
}


def _control_effect(action: str, args: list[str], *, fed: bool) -> str | None:
    flags, valued, stdin_option = _CONTROL_ACTIONS[action]
    checked: list[str] = []
    reads_stdin = False
    index = 0
    while index < len(args):
        token = args[index]
        if stdin_option and (token == f"{stdin_option}=-" or args[index:index + 2] == [stdin_option, "-"]):
            # `-` is stdin, which the option grammar below would read as another option.
            checked.append(f"{stdin_option}=stdin")
            reads_stdin = True
            index += 1 if "=" in token else 2
            continue
        checked.append(token)
        index += 1
    if fed and not reads_stdin:
        return None
    targets = [args[i + 1] if arg == "--target" and i + 1 < len(args) else arg.partition("=")[2]
               for i, arg in enumerate(args) if arg.partition("=")[0] == "--target"]
    if len(targets) > 1 or any(not Path(target).is_absolute() for target in targets):
        return None
    choices = {"--runtime": _RUNTIMES, "--isolation": frozenset({"worktree", "readonly", "shared"}),
               **_EFFECT_CHOICES}
    if allowlisted_cli_args(checked, flags=flags, valued=valued, choices=choices):
        return HQ_LEAD_CONTROL
    return None


def _effect(action: str, args: list[str]) -> str | None:
    flags: set[str] = set()
    choices: dict[str, frozenset[str]] = {}
    kind = "read_only"
    options = {arg.partition("=")[0] for arg in args if arg.startswith("-")}
    if action == "inbox":
        if args[:1] == ["show"]:
            args = args[1:]
            if "--id" not in options:
                return None
            valued = {"--session", "--id"}
        else:
            flags = {"--full"}
            valued = {"--session"}
    elif action == "status":
        valued = {"--run-id", "--req-id"}
        if len(options & valued) != 1:
            return None
        kind = HQ_MARK_READ
    elif action == "wait":
        selectors = {"--for", "--run", "--run-id"}
        if len(options & selectors) != 1:
            return None
        valued = selectors | {"--timeout"}
        flags = {"--poll-metrics"}
        if "--for" not in options:
            kind = HQ_MARK_READ
    elif action in {"land", "retire"}:
        # One literal selector only. The CLI checks the resolved checkout receipt.
        if action == "land" and "--commit" in args:
            if not allowlisted_cli_args(args, flags=frozenset({"--commit", "--keep-worktree"}),
                                        valued=frozenset({"--run", "--run-id", "--message"}), choices={}):
                return None
            selectors = [i for i, arg in enumerate(args) if arg.partition("=")[0] in {"--run", "--run-id"}]
            if len(selectors) != 1:
                return None
            index = selectors[0]
            args = args[index:index + (1 if "=" in args[index] else 2)]
        if len(args) == 1 and "=" in args[0]:
            args = args[0].split("=", 1)
        if (len(args) == 2 and args[0] in {"--run", "--run-id"}
                and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._:-]{0,127}", args[1])):
            return HQ_LEAD_CONTROL
        return None
    elif action == "inbox-done":
        # The legacy command can retire worktrees. Only an explicit
        # record-only invocation can be admitted as a receipt write.
        if "--record-only" not in args or "--id" not in options:
            return None
        flags = {"--record-only"}
        valued = {"--id", "--summary", "--summary-file", "--state", "--handed-to",
                  "--direct", "--accept-unfinished"}
        choices = {"--state": frozenset({"done", "failed"})}
        kind = HQ_CLOSE_RECEIPT
    else:
        return None
    if allowlisted_cli_args(args, flags=frozenset(flags), valued=frozenset(valued), choices=choices):
        return kind
    return None


def _literal_writer(tokens: list[str]) -> bool:
    """Whether a pipe's left side is one command that only prints its literal words.

    `printf -v` assigns (running a subscript's substitution), and a numeric conversion evaluates its argument as
    arithmetic in zsh, so `printf` takes a format with `%s` and `%%` only.
    """
    if any(token in SHELL_PUNCTUATION for token in tokens):
        return False
    if tokens[:1] == ["echo"]:
        return True
    if tokens[:1] != ["printf"]:
        return False
    words = tokens[2:] if tokens[1:2] == ["--"] else tokens[1:]
    return bool(words) and not words[0].startswith("-") and "%" not in words[0].replace("%%", "").replace("%s", "")


def _current_checkout(project: Path, cwd: Path) -> bool:
    """Do not inherit the parent leader across a nested repository or linked worktree."""
    folder = cwd
    if not folder.is_dir() or not folder.is_relative_to(project):
        return False
    while folder != project:
        try:
            (folder / ".git").lstat()
        except FileNotFoundError:
            folder = folder.parent
            continue
        return False
    return True


def _leader_root(raw: str, cwd: Path | None) -> Path | None:
    try:
        project = Path(raw)
        if not project.is_absolute():
            return None
        project = project.resolve(strict=True)
        if not (project / ".git").is_dir() or (project / ".git").is_symlink():
            return None
        # Control already bound this session to its project. Discovery aliases are
        # only needed to prove a project outside the current checkout.
        if cwd is not None and cwd.is_absolute():
            current = cwd.resolve(strict=True)
            if _current_checkout(project, current):
                return project if leader_project(os.environ, current) == project else None
        for entry in load_registry().get("projects", []):
            path = registry_project_path(entry)
            if path is not None and path.resolve() == project:
                return project if leader_project(os.environ, project) == project else None
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _without_stdin_heredoc(command: str) -> tuple[str, bool] | None:
    """The command line and whether a here-document feeds it; None for any shape the shell could read differently.

    Only `<line> <<'TAG'`, the body, and `TAG` as the last line pass. A quoted tag keeps the body literal; a comment,
    a continued line or anything after the terminator would put body text back in front of the shell.
    """
    if "<<" not in command or "\n" not in command:
        return command, False
    lines = command.rstrip("\n").split("\n")
    found = _find_unquoted_heredoc(lines[0])
    if found is None:
        return command, False
    start, end, strip_tabs, quoted, tag = found
    if not quoted or "\r" in command or lines[0][end:].strip():
        return None
    body = [line.lstrip("\t") if strip_tabs else line for line in lines[1:]]
    if tag not in body or body.index(tag) != len(body) - 1:
        return None
    return lines[0][:start].rstrip(), True


def hq_lead_effect(command: str, *, cwd: Path | None = None) -> tuple[str, Path] | None:
    """Prove a literal invocation against this session's current or registered primary root."""
    if "agent_sub_run.py" not in command or (split := _without_stdin_heredoc(command)) is None:
        return None
    command, fed = split
    # A comment hides its quotes from the shell but not from the lexer below.
    if (command.endswith("\\") or starts_comment(command)
            or _SHELL_EXPANSION.search(single_quote_masked(command))):
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return None
    if unmodelled_operator(tokens):
        return None
    if not fed and tokens.count("|") == 1:
        pipe = tokens.index("|")
        if not _literal_writer(tokens[:pipe]):
            return None
        tokens, fed = tokens[pipe + 1:], True
    if (len(tokens) < 4 or any(token in SHELL_PUNCTUATION for token in tokens)
            or not Path(tokens[1]).is_absolute()):
        return None
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(tokens[0]).name):
        return None
    interpreter = shutil.which(tokens[0])
    if interpreter is None or not _trusted_installed_executable(interpreter) or not _is_hq_lead_cli(tokens):
        return None
    project_option, equals, project = tokens[2].partition("=")
    if project_option != "--project" or (not equals and len(tokens) < 5):
        return None
    if not equals:
        project = tokens[3]
    action, *args = tokens[3 if equals else 4:]
    if action in _CONTROL_ACTIONS:
        kind = _control_effect(action, args, fed=fed)
    else:
        if fed and action == "inbox-done":
            # Only literal stdin proof. Keep the receipt grammar and record-only check intact.
            if "--proof-file=-" in args:
                args.remove("--proof-file=-")
            elif "--proof-file" in args:
                index = args.index("--proof-file")
                if args[index + 1:index + 2] != ["-"]:
                    return None
                del args[index:index + 2]
            else:
                return None
            fed = False
        kind = None if fed else _effect(action, args)
    if kind and (root := _leader_root(project, cwd)) is not None:
        return kind, root
    return None
