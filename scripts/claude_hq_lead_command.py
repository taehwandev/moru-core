"""Effects of standalone HQ leader commands.

A leader may not change anything itself, so the commands that hand work out must pass: `agent_sub_run.py` with one of
the actions below, on the leader's own primary checkout, spelled literally. Request and brief text may
arrive on stdin from a quoted here-document or one literal `printf`/`echo` pipe; nothing else may surround it.

Any session in a linked worktree may also read and record HQ state of that worktree's own primary checkout: these
actions write only `<project>/.moru/hq`. Actions that change a checkout or hand out work stay with the leader.

Owner: HQ leader shell admission. Allowed imports: stdlib, shell syntax and
classification, project registry reader, leader identity reader, worktree
repository identity. Forbidden imports: HQ writers, Git
operations and runtime execution.
Callers/tests: claude_pretool_gate, tests/test_claude_pretool_target_protection.py,
tests/test_claude_pretool_worktree_hq.py, tests/test_agent_lead_worktree.py.
Verification: python3 -m unittest tests.test_claude_pretool_target_protection tests.test_claude_pretool_worktree_hq.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

from claude_bash_moru_scripts import allowlisted_cli_args
from claude_bash_readonly import _is_hq_lead_cli, _trusted_installed_executable
from claude_bash_syntax import (
    SHELL_PUNCTUATION, _find_unquoted_heredoc, single_quote_masked, starts_comment, unmodelled_operator,
)
from claude_worktree_gate import same_git_repository
from moru_project_leader import leader_project, recovery_allowed

HQ_MARK_READ = "hq_mark_read"
HQ_CLOSE_RECEIPT = "hq_close_receipt"
HQ_LEAD_CONTROL = "hq_lead_control"
HQ_RECEIPT_KINDS = frozenset({HQ_MARK_READ, HQ_CLOSE_RECEIPT, HQ_LEAD_CONTROL})
_SHELL_EXPANSION = re.compile(r"[$`~*?\[\]{}!()\r\n]")
_DOUBLE_QUOTED = re.compile(r'"[^"]*"')
_QUOTED_LITERALS = re.compile(r"[~*?\[\]{}!()\r\n]")
_RUNTIMES = frozenset({"claude", "codex", "agy", "grok"})
_EFFECTS = frozenset({"read", "local_write", "git_write", "external_write", "destructive"})
_EFFECT_CHOICES = {"--requested-effect": _EFFECTS, "--approved-effect": _EFFECTS}
_REQ_META_OPTIONS = frozenset({"--requirement-order", "--label", "--depends-on"})
_SECRET_LABEL = re.compile(r"(?:TOKEN|SECRET|API_KEY|PASSWORD|PRIVATE_KEY)\s*=", re.IGNORECASE)
# action: (flags, valued options, the option that may read stdin). `--allow-raw-agents` is deliberately absent.
# `start --target` only writes a request in the leader's own HQ folder: Moru Control decides whether the repository is in
# scope, and the sub run gets its own worktree, preflight and effect approval there.
_CONTROL_ACTIONS: dict[str, tuple[frozenset[str], frozenset[str], str | None]] = {
    "intake": (frozenset(), frozenset({"--request-file", "--title"}), "--request-file"),
    "start": (
        frozenset({"--terminal", "--madang-ticket", "--no-madang-ticket", "--approved-main-integration"}),
        frozenset({"--runtime", "--isolation", "--brief-file", "--budget", "--wait", "--for", "--command",
                   "--model", "--effort", "--target", "--task-kind", *_REQ_META_OPTIONS, *_EFFECT_CHOICES}),
        "--brief-file",
    ),
    "followup": (
        frozenset({"--approved-main-integration"}),
        frozenset({"--run", "--run-id", "--runtime", "--brief-file", "--budget", "--wait",
                   *_REQ_META_OPTIONS, *_EFFECT_CHOICES}),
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
# Receipt actions of a linked worktree: (flags, valued options, options that may read stdin).
_WORKTREE_RECEIPTS: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]] = {
    "inbox-done": (
        frozenset({"--record-only"}),
        frozenset({"--id", "--summary", "--summary-file", "--proof-file", "--state", "--handed-to", "--direct",
                   "--accept-unfinished", "--keep-checkout"}),
        frozenset({"--summary-file", "--proof-file"}),
    ),
    "inbox-wait": (
        frozenset({"--cancel"}),
        frozenset({"--id", "--question", "--resolve", "--answer", "--option", "--kind", "--why", "--issue"}),
        frozenset(),
    ),
    "report": (frozenset(), frozenset({"--for", "--session", "--summary-file"}), frozenset({"--summary-file"})),
}


def _cleanup_start(args: list[str]) -> bool:
    """Recognize only the leader's stdin cleanup request. The server verifies each registered checkout."""
    options: dict[str, str] = {}
    path_grant = any(arg.partition("=")[0] == "--approved-path" for arg in args)
    no_ticket = False
    tokens = iter(args)
    for token in tokens:
        option, equals, value = token.partition("=")
        if option == "--no-madang-ticket":
            if equals or no_ticket:
                return False
            no_ticket = True
            continue
        if not equals:
            value = next(tokens, "")
        if option == "--approved-discard":
            if path_grant or not re.fullmatch(r"hq-subreq-[A-Za-z0-9][A-Za-z0-9_-]*", value):
                return False
        elif option in options or not value:
            return False
        else:
            options[option] = value
    target = options.pop("--target", "")
    if path_grant:
        from agent_cleanup_path import validate_path
        try:
            validate_path(options.pop("--approved-path", ""), "destructive", "cleanup", "worktree")
        except ValueError:
            return False
        if options.get("--command") != "cleanup":
            return False
    return (
        re.fullmatch(r"/[\w./@+ -]+", target) is not None
        and target == str(Path(target)) and not target.startswith("//") and ".." not in Path(target).parts
        and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", options.pop("--for", "")) is not None
        and options.pop("--command", "cleanup") == "cleanup"
        and options.pop("--isolation", "worktree") == "worktree"
        and options.pop("--model", "gpt-6.3-astra") == "gpt-6.3-astra"
        and options == {"--runtime": "codex", "--brief-file": "-",
                        "--requested-effect": "destructive", "--approved-effect": "destructive"}
    )


def _valid_meta_value(option: str, value: str) -> bool:
    if not value or value.startswith("-"):
        return False
    if option == "--requirement-order":
        return re.fullmatch(r"[1-9][0-9]?", value) is not None
    if option == "--depends-on":
        return re.fullmatch(r"hqrun-[A-Za-z0-9-]{1,64}", value) is not None
    if option == "--label":
        cleaned = " ".join(value.split())
        return "\x00" not in value and 1 <= len(cleaned) <= 100 and _SECRET_LABEL.search(cleaned) is None
    return False


def _valid_control_meta(action: str, checked: list[str], flags: frozenset[str]) -> bool:
    if action not in {"start", "followup"}:
        return True
    seen: dict[str, str] = {}
    inbox: str | None = None
    run_target: str | None = None
    index = 0
    while index < len(checked):
        token = checked[index]
        index += 1
        if token in flags:
            continue
        option, equals, value = token.partition("=")
        if not equals:
            if index >= len(checked):
                return False
            value = checked[index]
            index += 1
        if option == "--for":
            inbox = value
        elif option in {"--run", "--run-id"}:
            run_target = value
        elif option in _REQ_META_OPTIONS:
            if option in seen or not _valid_meta_value(option, value):
                return False
            seen[option] = value
    if action == "start" and seen and not (inbox and re.fullmatch(r"leadreq-[A-Za-z0-9-]{1,64}", inbox)):
        return False
    if action == "followup" and run_target and seen.get("--depends-on") == run_target:
        return False
    return True


def _control_effect(action: str, args: list[str], *, fed: bool) -> str | None:
    if any(arg.partition("=")[0] in {"--approved-discard", "--approved-path"} for arg in args):
        return HQ_LEAD_CONTROL if action == "start" and fed and _cleanup_start(args) else None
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
               "--task-kind": frozenset({"ops", "explore", "review"}),
               "--effort": frozenset({"low", "medium", "high", "xhigh"}), **_EFFECT_CHOICES}
    if allowlisted_cli_args(checked, flags=flags, valued=valued, choices=choices) and _valid_control_meta(action, checked, flags):
        return HQ_LEAD_CONTROL
    return None


def _names_task_worktree(args: list[str]) -> bool:
    """One registered task worktree of an absolute target; the CLI proves merge state, idleness and links."""
    if not allowlisted_cli_args(args, flags=frozenset({"--discard"}), valued=frozenset({"--target", "--worktree"}),
                                choices={}):
        return False
    named: dict[str, list[str]] = {"--target": [], "--worktree": []}
    for index, arg in enumerate(args):
        option, equals, value = arg.partition("=")
        if option in named:
            named[option].append(value if equals else args[index + 1])
    if any(len(values) != 1 for values in named.values()):
        return False
    target, worktree = named["--target"][0], named["--worktree"][0]
    if not Path(target).is_absolute() or ".." in Path(target).parts:
        return False
    name = worktree.removeprefix(f"{target.rstrip('/')}/.moru/worktrees/")
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", name):
        return True
    if "--discard" in args or not Path(worktree).is_absolute():
        return False
    from agent_linked_checkout import registered_task, require_owned
    import subprocess
    try:
        branch, _ = registered_task(Path(target), Path(worktree))
        require_owned(Path(target), branch)
        return True
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        return False


def _names_archive_retirement(args: list[str]) -> bool:
    """One absolute target plus bounded archive retirement options; the CLI proves leader identity and target safety."""
    if not allowlisted_cli_args(args, flags=frozenset({"--discard-all", "--dry-run"}),
                                valued=frozenset({"--target", "--minimum-age", "--discard"}), choices={}):
        return False
    targets: list[str] = []
    ages: list[str] = []
    discards: list[str] = []
    for index, arg in enumerate(args):
        option, equals, value = arg.partition("=")
        if option in {"--target", "--minimum-age", "--discard"}:
            val = value if equals else args[index + 1]
            if option == "--target":
                targets.append(val)
            elif option == "--minimum-age":
                ages.append(val)
            else:
                discards.append(val)
    if len(targets) != 1 or len(ages) > 1:
        return False
    target = Path(targets[0])
    if not target.is_absolute() or ".." in target.parts:
        return False
    if ages and re.fullmatch(r"\d+", ages[0]) is None:
        return False
    return all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", name) is not None and name not in (".", "..")
               for name in discards)


def unproven_worktree_retirement(tokens: list[str]) -> str:
    """Why a `retire-worktree` or `retire-archives` call that `hq_lead_effect` did not prove is refused; "" otherwise."""
    for index, token in enumerate(tokens[1:]):
        if Path(token).name != "agent_sub_run.py" or not _is_hq_lead_cli(tokens[index:index + 2]):
            continue
        rest = tokens[index + 2:]
        rest = rest[2:] if rest[:1] == ["--project"] else rest[1:] if rest[:1] and rest[0].startswith("--project=") else rest
        if rest[:1] == ["retire-worktree"] and rest[1:] not in (["--help"], ["-h"]):
            return ("`retire-worktree` runs only as one literal command of the project's running HQ leader: "
                    "`python3 <moru-core>/scripts/agent_sub_run.py --project <REQUESTING_PROJECT> retire-worktree "
                    "--target <TARGET_REPO> --worktree <NAME_OR_PATH> [--discard]`, naming a registered worktree of "
                    "`<TARGET_REPO>`. Any other session asks its leader.")
        if rest[:1] == ["retire-archives"] and rest[1:] not in (["--help"], ["-h"]):
            return ("`retire-archives` runs only as one literal command of the project's running HQ leader: "
                    "`python3 <moru-core>/scripts/agent_sub_run.py --project <REQUESTING_PROJECT> retire-archives "
                    "--target <TARGET_REPO> [--minimum-age <SEC>] [--discard <NAME> ...] [--discard-all] [--dry-run]`. "
                    "Any other session asks its leader.")
    return ""


def _goal_effect(action: str, args: list[str]) -> str | None:
    item = mode = current_root = None
    roots: set[str] = set()
    leading: dict[str, str] = {}
    had_leading = False
    per_root: dict[str, dict[str, str]] = {}
    tokens = iter(args)
    for token in tokens:
        if action == "inbox-goals" and token in ("--complete", "--more-planned") and not mode:
            mode = token
            continue
        option, equals, value = token.partition("=")
        if not equals:
            value = next(tokens, "")
        if option == "--id" and not item and re.fullmatch(r"leadreq-[A-Za-z0-9-]{1,64}", value):
            item = value
        elif (action == "inbox-goals" and option == "--root" and value not in roots
              and re.fullmatch(r"hqrun-[A-Za-z0-9-]{1,64}", value)):
            if had_leading and len(roots) >= 1:
                return None
            roots.add(value)
            current_root = value
            per_root[value] = dict(leading) if len(roots) == 1 else {}
            leading.clear()
        elif action == "inbox-goals" and option in _REQ_META_OPTIONS and _valid_meta_value(option, value):
            target = leading if current_root is None else per_root[current_root]
            if option in target:
                return None
            target[option] = value
            if current_root is None:
                had_leading = True
        else:
            return None
    if not item:
        return None
    if action == "inbox-eligibility":
        return "read_only"
    if had_leading and len(roots) != 1:
        return None
    if any(meta.get("--depends-on") == root for root, meta in per_root.items()):
        return None
    return HQ_LEAD_CONTROL if mode == "--more-planned" or (mode == "--complete" and roots) else None


def _effect(action: str, args: list[str]) -> str | None:
    flags: set[str] = set()
    choices: dict[str, frozenset[str]] = {}
    kind = "read_only"
    options = {arg.partition("=")[0] for arg in args if arg.startswith("-")}
    if action in {"inbox-revalidate", "inbox-verify-link"}:
        if (len(args) == 4 and args[0] == "--id" and args[2] == "--link"
                and re.fullmatch(r"leadreq-[A-Za-z0-9-]{1,64}", args[1])
                and re.fullmatch(r"(?:hqrun-[A-Za-z0-9-]{1,64}:){2}[a-f0-9]{40}(?:[a-f0-9]{24})?:"
                                 r"[a-f0-9]{64}(?::subreq-[A-Za-z0-9-]{1,64})*", args[3])):
            return HQ_LEAD_CONTROL
        return None
    if action in {"inbox-eligibility", "inbox-goals"}:
        return _goal_effect(action, args)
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
    elif action == "retire-worktree":
        return HQ_LEAD_CONTROL if _names_task_worktree(args) else None
    elif action == "retire-archives":
        return HQ_LEAD_CONTROL if _names_archive_retirement(args) else None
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


def _worktree_effect(action: str, args: list[str], *, fed: bool) -> str | None:
    """The effect of an action that reads or records HQ state only; None for every other action."""
    if action not in _WORKTREE_RECEIPTS:
        return None if fed or action not in {"inbox", "status", "wait"} else _effect(action, args)
    flags, valued, stdin_options = _WORKTREE_RECEIPTS[action]
    checked = list(args)
    reads_stdin = False
    for index, token in enumerate(args):
        option, equals, value = token.partition("=")
        if option in stdin_options and (value if equals else "".join(args[index + 1:index + 2])) == "-":
            # `-` is stdin, which the option grammar below would read as another option.
            checked[index if equals else index + 1] = f"{option}=stdin" if equals else "stdin"
            reads_stdin = True
    if fed and not reads_stdin:
        return None
    choices = {"--state": frozenset({"done", "failed"}), "--kind": frozenset({"decision", "action"})}
    return HQ_CLOSE_RECEIPT if allowlisted_cli_args(checked, flags=flags, valued=valued, choices=choices) else None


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
        # Only cross-checkout leader claims need the discovery registry.
        # A missing reader must not grant an HQ exemption.
        try:
            from agent_project_search import load_registry, registry_project_path
        except ImportError:
            return None
        for entry in load_registry().get("projects", []):
            path = registry_project_path(entry)
            if path is not None and path.resolve() == project:
                return project if leader_project(os.environ, project) == project else None
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _worktree_primary(raw: str, cwd: Path | None) -> Path | None:
    """The primary checkout `raw` names when `cwd` is inside a linked worktree of that same repository."""
    try:
        project = Path(raw)
        if cwd is None or not cwd.is_absolute() or not project.is_absolute():
            return None
        project, current = project.resolve(strict=True), cwd.resolve(strict=True)
        if not (project / ".git").is_dir() or (project / ".git").is_symlink():
            return None
        checkout = next((folder for folder in (current, *current.parents) if os.path.lexists(folder / ".git")), None)
        if checkout is None or not (checkout / ".git").is_file() or (checkout / ".git").is_symlink():
            return None
        return project if same_git_repository(checkout, project) else None
    except (OSError, RuntimeError, ValueError):
        return None


def _shell_active(command: str) -> str:
    """The command with quoted literals blanked; `$` and a backquote stay active inside double quotes."""
    return _DOUBLE_QUOTED.sub(lambda found: _QUOTED_LITERALS.sub("x", found[0]), single_quote_masked(command))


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
    """Prove a literal invocation against this session's own primary root: as its leader or from its worktree."""
    if "agent_sub_run.py" not in command or (split := _without_stdin_heredoc(command)) is None:
        return None
    command, fed = split
    # A comment hides its quotes from the shell but not from the lexer below.
    if (command.endswith("\\") or starts_comment(command)
            or _SHELL_EXPANSION.search(_shell_active(command))):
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
    if action == "unstick":
        prefixes = {"--req-id": "subreq", "--run-id": "hqrun"}
        if (not fed and cwd and len(args) == 2 and args[0] in prefixes
                and re.fullmatch(prefixes[args[0]] + r"-[A-Za-z0-9-]{1,64}", args[1])
                and recovery_allowed(Path(project), cwd)):
            return HQ_LEAD_CONTROL, Path(project)
        return None
    recorded = _worktree_effect(action, args, fed=fed)
    if action in _CONTROL_ACTIONS:
        kind = _control_effect(action, args, fed=fed)
    else:
        proof = [index for index, token in enumerate(args)
                 if token == "--proof-file=-" or args[index:index + 2] == ["--proof-file", "-"]]
        if fed and action == "inbox-done" and proof:
            # Only literal stdin proof. Keep the receipt grammar and record-only check intact.
            del args[proof[0]:proof[0] + (1 if "=" in args[proof[0]] else 2)]
            fed = False
        kind = None if fed else _effect(action, args)
    if kind and (root := _leader_root(project, cwd)) is not None:
        return kind, root
    if recorded and (root := _worktree_primary(project, cwd)) is not None:
        return recorded, root
    return None
