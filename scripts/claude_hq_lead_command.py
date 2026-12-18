"""Effects of standalone HQ leader commands.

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
from claude_bash_syntax import SHELL_PUNCTUATION, single_quote_masked, unmodelled_operator
from moru_project_leader import leader_project

HQ_MARK_READ = "hq_mark_read"
HQ_CLOSE_RECEIPT = "hq_close_receipt"
HQ_RECEIPT_KINDS = frozenset({HQ_MARK_READ, HQ_CLOSE_RECEIPT})
_SHELL_EXPANSION = re.compile(r"[$`~*?\[\]{}!()\r\n]")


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


def _registered_leader_root(raw: str) -> Path | None:
    try:
        project = Path(raw)
        if not project.is_absolute():
            return None
        project = project.resolve(strict=True)
        if not (project / ".git").is_dir():
            return None
        for entry in load_registry().get("projects", []):
            path = registry_project_path(entry)
            if path is not None and path.resolve() == project:
                return project if leader_project(os.environ, project) == project else None
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def hq_lead_effect(command: str) -> tuple[str, Path] | None:
    """Prove a literal invocation against this session's registered primary root."""
    if "agent_sub_run.py" not in command or _SHELL_EXPANSION.search(single_quote_masked(command)):
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return None
    if (len(tokens) < 4 or any(token in SHELL_PUNCTUATION for token in tokens)
            or unmodelled_operator(tokens) or not Path(tokens[1]).is_absolute()):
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
    kind = _effect(action, args)
    if kind and (root := _registered_leader_root(project)) is not None:
        return kind, root
    return None
