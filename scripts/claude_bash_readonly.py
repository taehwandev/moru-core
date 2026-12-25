"""Read-only classification of Claude Bash commands for the worktree gate."""

from __future__ import annotations


import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path

from claude_bash_compile_check import (
    COMPILE_CHECK_MODULES, check_target_local, compile_check_kind,
    runner_target_local as _test_target_local,
)
from claude_bash_adb import adb_command_kind
from claude_bash_figma import figma_command_effect
from claude_bash_git import git_command_kind, git_subcommand
from claude_git_artifact import git_diff_artifact_output, git_index_patch
from claude_bash_http import curl_read_only
from claude_bash_inspection import inspection_command_kind
from claude_bash_local_tools import lookup_command_kind, node_test_kind
from claude_bash_plain_readers import plain_reader_kind
from claude_discovery_command import discovery_command_kind
from claude_project_bootstrap import project_directory_bootstrap
from claude_local_context_commands import guarded_label_tokens, live_context_kind, local_context_kind, spill_label_kind, moru_backup_removal
from claude_bash_syntax import (
    DIRECTORY_CHANGERS,
    ENV_ASSIGNMENT_RE,
    ENV_IDENTITY_ONLY_FLAGS,
    SUBSTITUTION_PLACEHOLDER,
    bash_command,
    bash_invocation as _tokenise,
    command_segments,
    has_unresolvable_expansion,
    mask_substitutions,
    past_env_options,
    resolve_target,
    shell_keyword_command,
    substitution_bodies,
    unmodelled_operator,
    without_fd_duplications,
)
from claude_bash_paths import (  # noqa: F401
    COPY_SEGMENT_SEPARATORS,
    copy_source_token_indices,
    path_arguments,
    raw_path_arguments,
)
from claude_bash_moru_scripts import (
    OS_STATUS_FLAGS,
    OS_STATUS_VALUED,
    STRUCTURE_CHECK_FLAGS,
    STRUCTURE_CHECK_VALUED,
    allowlisted_cli_args,
    is_trusted_moru_script as _moru_script_trusted,
    workflow_read_only_args,
)
from support.native_probe_transport import NativeProbe
from support.stable_launcher import stable_launcher_path, stable_root_pointer_path


def _launcher_paths() -> set[Path]:
    """Recognize both installed aliases during the local runtime migration."""
    return {stable_launcher_path().expanduser().resolve()}


# An assignment prefix used to be stripped by name shape alone, which reads a
# variable's name without asking what the variable does. Many of them hand the
# following command a program to run: `LD_PRELOAD` and `DYLD_INSERT_LIBRARIES`
# inject a library into any binary, `BASH_ENV` and `ENV` source a script before
# the command's first line, `PYTHONSTARTUP`, `NODE_OPTIONS` and `PERL5OPT` do
# the same for their interpreters, and the whole `GIT_*` space can supply an
# external diff, a pager, or a synthesised config. Stripping those turned
# `LD_PRELOAD=evil.so cat file` into a read-only `cat`.
#
# The allowlist is therefore inert names only: locale, timezone, and terminal
# presentation, which change how output is rendered and never what runs.
# Anything outside it is not classified further -- an unrecognised assignment
# makes the command mutating, so the next executor variable someone invents
# fails closed instead of arriving as an allowance.
INERT_ENV_ASSIGNMENTS = frozenset(
    {
        "CLICOLOR",
        "CLICOLOR_FORCE",
        "COLUMNS",
        "GREP_COLOR",
        "GREP_COLORS",
        "LANG",
        "LANGUAGE",
        "LINES",
        "NO_COLOR",
        "TERM",
        "TZ",
    }
)
INERT_ENV_PREFIXES = ("LC_",)
# These names are read only by this runtime's own tooling and never select what
# executes: the session id labels which runtime session a hook binds to, the
# gate flags change Moru's own decision, and the soft-fail flag only masks a
# hook's exit status. Refusing them made the gate deny the exact `moru-hook
# start` remedy its own denial message names, because documented recovery
# invocations carry one of these assignments as a prefix. The command after the
# assignment still receives its ordinary classification, so a write stays a
# write.
RUNTIME_HOOK_ENV_ASSIGNMENTS = frozenset(
    {
        "CLAUDE_CODE_SESSION_ID",
        "MORU_ALLOW_MAIN_CHECKOUT_EDIT",
        "MORU_CLAUDE_GATE",
        "MORU_CODEX_GATE",
        "MORU_HOOK_SOFT_FAIL",
    }
)
# Only commands that cannot write through an argument belong here, because a
# redirection is the sole write path this module strips out. That rules out
# `uniq <in> <out>`, `tee`, and `awk`, whose write paths are the ordinary way
# to invoke them.
#
# `find` and `sort` are not in that company and used to be excluded anyway.
# Their write paths are spelled as options -- `find -delete/-exec`; `sort -o`,
# `-T`, and `--compress-program` -- so excluding the command denied every use
# of it, and listing a directory or ordering a listing became impossible inside
# a protected checkout. They are classified by their options below, the way
# `rg --pre` and `vibeguard --fix` already were.
READ_ONLY_COMMANDS = frozenset(
    {
        # `[` is the shell's `test` spelling; it only inspects its operands.
        # Branch bodies, substitutions and redirections are judged separately.
        "[",
        "basename",
        "cat",
        # A bare `cd` only moves the shell; the write it could precede arrives
        # as its own command and is judged then. Denying it stranded a session
        # whose persistent shell was parked inside a protected checkout.
        "cd",
        "column",
        "cut",
        "date",
        "df",
        "diff",
        "dirname",
        "du",
        "echo",
        "egrep",
        "fgrep",
        "file",
        # Rewraps lines to stdout; it has no option that names an output.
        "fold",
        "grep",
        "head",
        "jq",
        "ls",
        # Spotlight queries; finding a file the user named, such as a screen
        # recording, was refused as a write.
        "mdfind",
        "mdls",
        "nl",
        "printf",
        "ps",
        "pwd",
        "realpath",
        "rg",
        "seq",
        # Waits and exits; it was the write that denied `kill N; sleep 2; pgrep`.
        "sleep",
        "stat",
        "tail",
        "test",
        "tr",
        "true",
        "type",
        "uname",
        "wc",
        "which",
    }
)
RUNTIME_CONTROL_HOOKS = frozenset(
    {
        "cancel",
        "checkpoint",
        "fingerprint",
        "finish",
        "gate",
        "gate-batch",
        "handoff",
        "repair-verify",
        "resume",
        "review",
    }
)
RUNTIME_WRITE_HOOKS = frozenset({"skill-curate", "skill-draft", "skill-feedback", "skill-maintenance", "skill-review"})
WORKFLOW_START_HOOK = "start"
# Every hook that takes `--rules`, which is the shared guidance root it reads
# and never the project it writes. Listed rather than open-ended so a later
# subcommand has to be added here deliberately.
HOOKS_READING_RULES = frozenset(
    {"verify", WORKFLOW_START_HOOK, *RUNTIME_CONTROL_HOOKS, *RUNTIME_WRITE_HOOKS}
)
# The lifecycle hooks are their own kind rather than ordinary bootstrap. They
# write run evidence, never the project, and they are how a run records what it
# found, closes, or escalates. Classified as bootstrap they were caught by the
# read-only contract along with `git worktree add`, which left a read-only run
# unable to reach `finish`, `cancel`, or the `fingerprint` its own escalation
# needs -- the remedy the refusal named required commands that refusal refused.
RUNTIME_CONTROL_KIND = "runtime_control"


def _native_strip_env(mode: str, tokens: list[str]) -> tuple[bool, list[str] | None]:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-bash-readonly-policy",
        {"kind": "strip_env", "mode": mode, "tokens": tokens},
    )
    if not isinstance(reply, dict) or set(reply) != {"command"}:
        return False, None
    cmd = reply["command"]
    if cmd is None:
        return True, None
    if not (isinstance(cmd, list) and all(isinstance(t, str) for t in cmd)):
        return False, None
    if len(cmd) > len(tokens):
        return False, None
    # Fail closed: forged strip_env must never strip a non-inert executor env assignment.
    if mode == "assignments":
        stripped = tokens[: len(tokens) - len(cmd)]
        if tokens[len(stripped) :] != cmd or not all(inert_env_assignment(t) for t in stripped):
            return False, None
    return True, cmd


def _native_classify_builtin_command(executable: str, args: list[str]) -> str | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-bash-readonly-policy",
        {"kind": "classify_builtin_command", "executable": executable, "args": args},
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"kind"}
        or reply["kind"] not in {"read_only", "mutating", "unhandled"}
    ):
        return None
    kind = reply["kind"]
    if kind == "read_only":
        if executable == "rg" and any(a == "--pre" or a.startswith("--pre=") for a in args):
            return None
        if executable in {"vibeguard", "npx"} and any(
            a == "--fix" or a.startswith("--fix=") for a in args
        ):
            return None
    return kind


def _native_pending_publication_kind(arguments: list[str]) -> tuple[bool, str | None]:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-bash-readonly-policy",
        {"kind": "pending_publication_kind", "arguments": arguments},
    )
    if not isinstance(reply, dict) or set(reply) != {"kind"}:
        return False, None
    kind = reply["kind"]
    if kind not in (None, "read_only", RUNTIME_CONTROL_KIND):
        return False, None
    return True, kind


def _native_message_value_indices(
    tokens: list[str], offset: int, start: int, subcommand: str
) -> list[int] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-bash-readonly-policy",
        {
            "kind": "message_value_indices",
            "tokens": tokens,
            "offset": offset,
            "start": start,
            "subcommand": subcommand,
        },
    )
    if (
        isinstance(reply, dict)
        and set(reply) == {"indices"}
        and isinstance(reply["indices"], list)
        and all(
            type(idx) is int and offset + start <= idx < offset + len(tokens)
            for idx in reply["indices"]
        )
    ):
        return reply["indices"]
    return None


def _pending_publication_kind(arguments: list[str]) -> str | None:
    """Recognize only the receipt CLI's exact options, with no output path."""
    ok, native_kind = _native_pending_publication_kind(arguments)
    if ok:
        return native_kind
    if not arguments or arguments[0] not in {"status", "settle", "closeout"} or len(arguments) % 2 == 0:
        return None
    options = dict(zip(arguments[1::2], arguments[2::2]))
    if len(options) != len(arguments) // 2 or any(not value or value.startswith("-") for value in options.values()):
        return None
    required = {"--project", "--evidence"}
    if arguments[0] == "status":
        return "read_only" if options.keys() == required else None
    if arguments[0] == "closeout":
        if "--keep-reason" in options:
            required.add("--keep-reason")
        return RUNTIME_CONTROL_KIND if options.keys() == required else None
    required.add("--checkpoint")
    if options.get("--checkpoint", "").startswith("publication.pull-request/") and "--observation-file" in options:
        required.add("--observation-file")
    return RUNTIME_CONTROL_KIND if options.keys() == required else None


# The declaration is injected by the parent hook environment, rather than read
# from agent-writable state. Each entry binds one canonical script path to its
# exact content. An operator revokes it by removing the environment declaration
# and refreshes it by recomputing the digest after an intentional script edit.
READ_ONLY_PYTHON_SCRIPTS_ENV = "MORU_CLAUDE_READ_ONLY_PYTHON_SCRIPTS"
READ_ONLY_PYTHON_SCRIPTS_SCHEMA_VERSION = 1
SHA256_RE = re.compile(r"[0-9a-f]{64}")


def inert_env_assignment(token: str) -> bool:
    """Whether an assignment only changes presentation, never what runs."""

    match = ENV_ASSIGNMENT_RE.fullmatch(token)
    if match is None:
        return False
    name = match.group(1)
    return (
        name in INERT_ENV_ASSIGNMENTS
        or name in RUNTIME_HOOK_ENV_ASSIGNMENTS
        or name.startswith(INERT_ENV_PREFIXES)
    )


def strip_env_assignments(tokens: list[str]) -> list[str] | None:
    """Drop an inert assignment prefix, or refuse the command outright.

    Returning None rather than the remaining tokens is what keeps an executor
    variable from being classified by the command it wraps: the caller has no
    command left to look at, which is the correct reading of
    `LD_PRELOAD=... cat file`.
    """

    if not tokens or "=" not in tokens[0]:
        return tokens
    ok, native_cmd = _native_strip_env("assignments", tokens)
    if ok:
        return native_cmd
    index = 0
    while index < len(tokens) and ENV_ASSIGNMENT_RE.fullmatch(tokens[index]):
        if not inert_env_assignment(tokens[index]):
            return None
        index += 1
    return tokens[index:]


# The stable launcher only prints its alias list for these.
LAUNCHER_HELP_ARGUMENTS = (["--help"], ["-h"], ["help"])


def _bound_publication_observation(tokens: list[str]) -> bool:
    if (len(tokens) not in (7, 9) or tokens[1:4] != ["pending-publication", "settle", "--run"]
            or not re.fullmatch(r"[0-9a-f]{32}", tokens[4]) or tokens[5] != "--checkpoint"):
        return False
    if len(tokens) == 7:
        return tokens[6] == "publication.push"
    return (re.fullmatch(r"publication[.]pull-request/[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", tokens[6]) is not None
            and tokens[7] == "--observation-file" and Path(tokens[8]).is_absolute())


def _resolve_launcher_or_executable(token: str) -> Path | None:
    candidate = Path(token).expanduser()
    if "/" not in token and not token.startswith("~"):
        located = shutil.which(token)
        if located:
            candidate = Path(located)
    try:
        return candidate.resolve()
    except (OSError, ValueError):
        return None


def _is_trusted_moru_script(script: Path, name: str) -> bool:
    return _moru_script_trusted(script, name, pointer_path=stable_root_pointer_path())


def _launcher_control_kind(tokens: list[str], writes_output: bool) -> str | None:
    discovery_kind = (
        "read_only"
        if tokens[1:] in LAUNCHER_HELP_ARGUMENTS
        else discovery_command_kind(tokens[1], tokens[2:])
    )
    if discovery_kind is not None:
        return discovery_kind
    if writes_output:
        return "mutating"
    if tokens[1] == "checkout-identity" and tokens[2:] in ([], ["--help"]):
        return "read_only"
    if tokens[1] == "operator-review":
        return RUNTIME_CONTROL_KIND
    if tokens[1] == "pending-publication":
        return RUNTIME_CONTROL_KIND if _bound_publication_observation(tokens) else _pending_publication_kind(tokens[2:])
    if tokens[1] == "agent-mailbox":
        return _mailbox_intake_kind(tokens[2:])
    if tokens[1] == "project-memory":
        return local_context_kind("project-memory", tokens[2:])
    if tokens[1] == "mailbox-hook":
        return local_context_kind("mailbox-hook", tokens[2:])
    if tokens[1] in LOCAL_STORE_LOOKUPS:
        return _local_store_lookup_kind(tokens[1], tokens[2:])
    # The installed launcher also accepts `agent-hook <subcommand>`.
    # Normalize only this exact launcher alias, before classifying effects.
    if tokens[1] == "agent-hook" and len(tokens) > 2:
        tokens = [tokens[0], *tokens[2:]]
    if tokens[1] == WORKFLOW_START_HOOK:
        return "workflow_start"
    if tokens[1] == "verify":
        return "mutating"
    if tokens[1] in RUNTIME_WRITE_HOOKS:
        return "bootstrap"
    return RUNTIME_CONTROL_KIND if tokens[1] in RUNTIME_CONTROL_HOOKS else None


def runtime_control_kind(tokens: list[str]) -> str | None:
    if tokens and (tokens[0] == "node" or (
        Path(tokens[0]).name == "node" and _trusted_installed_executable(tokens[0])
    )):
        label_kind = spill_label_kind(tokens[1:])
        if label_kind:
            return label_kind
    # -B only disables bytecode writes; never strip -c, -m or arbitrary options.
    if tokens and _python_interpreter(tokens[0]):
        while len(tokens) > 1 and tokens[1] == "-B":
            tokens = [tokens[0], *tokens[2:]]
    # Output options may write arbitrary paths. Reject both assignment syntax
    # and abbreviated spellings conservatively before a lifecycle exemption.
    writes_output = any(token.startswith("--") and token != "--"
                        and "--output".startswith(token.partition("=")[0]) for token in tokens)
    executable_path = _resolve_launcher_or_executable(tokens[0])
    if executable_path is None:
        return None
    if executable_path in _launcher_paths() and len(tokens) > 1:
        return _launcher_control_kind(tokens, writes_output)
    # The executable shebang entrypoint is the same trusted hook as the
    # interpreter form below. Match only real non-temp files inside this
    # checkout or the installed launcher's rules root, never linked-worktree
    # enumeration, sibling-file presence, or a bare basename.
    shebang_names = (
        "agent-hook.py", "agent-mailbox.py", "agent_project_memory.py",
        "project-discover.py", "agent-entry.py",
    )
    trusted_cli_names = ("agent-structure-check.py", "agent-os-status.py", "workflow.py")
    if (
        (executable_path in {Path(__file__).resolve().with_name(name) for name in shebang_names}
         and executable_path.is_file())
        or any(_is_trusted_moru_script(executable_path, name) for name in trusted_cli_names)
    ):
        tokens = [sys.executable, *tokens]
    # Two tokens is enough for the installer, which takes no subcommand. The
    # hook below needs a third, and says so itself.
    #
    # Any Python, not only the one running this hook. What is being recognised
    # is the script -- proved by its path and its siblings below -- and the
    # interpreter does not change which script runs. Requiring an exact match
    # with `sys.executable` made recognition depend on how the caller spelled
    # `python3`: on a machine where `which python3` finds a different build,
    # the ordinary spelling of the repair command was refused while an absolute
    # path to this hook's own interpreter worked. A recovery path that turns on
    # that is not a recovery path.
    if not _python_interpreter(tokens[0]) or len(tokens) < 2:
        return None
    script = Path(tokens[1]).expanduser()
    try:
        script = script.resolve()
    except (OSError, ValueError):
        return None
    here = Path(__file__).resolve()
    if script in {here.with_name("project-discover.py"), here.with_name("agent-entry.py")}:
        return discovery_command_kind(script.stem, tokens[2:])
    if script == here.with_name("codex_operator_review.py"):
        return RUNTIME_CONTROL_KIND if not writes_output else "mutating"
    context_kind = _local_context_script_kind(script, tokens[2:], writes_output)
    if context_kind is not None:
        return context_kind
    # The installer is how a runtime is set up, repaired, and re-pointed at its
    # root. Classified as an ordinary mutation it could not run against a
    # protected checkout from anywhere, because any command naming a path under
    # that checkout resolves to it -- so a bridge written to the wrong root
    # could only be repaired by a hand-run MORU_ALLOW_MAIN_CHECKOUT_EDIT=1. A
    # guard that removes its own undo is worse than the state it guards.
    #
    # Matched by position inside a checkout -- `<root>/scripts/` -- never by
    # name, so a script an agent drops in /tmp cannot claim the allowance.
    #
    # Beside *this* module was too narrow, and the case it excluded is the one
    # that matters: a session running the worktree's gate needs to repair the
    # bridge by running the *main checkout's* installer, and those are two
    # different paths. Anchoring only to this file left that command classified
    # as an ordinary mutation and denied -- the recovery path closed again, by
    # the fix meant to open it.
    if _is_trusted_moru_script(script, "setup-agent-hooks.py"):
        return "bootstrap"
    expected = here.with_name("agent-hook.py")
    if script != expected or len(tokens) <= 2:
        return None
    if writes_output:
        return "mutating"
    if tokens[2] == WORKFLOW_START_HOOK:
        return "workflow_start"
    if tokens[2] == "verify":
        return "mutating"
    if tokens[2] in RUNTIME_WRITE_HOOKS:
        return "bootstrap"
    return RUNTIME_CONTROL_KIND if tokens[2] in RUNTIME_CONTROL_HOOKS else None


def _local_context_script_kind(script: Path, arguments: list[str], writes_output: bool) -> str | None:
    """Canonical local utilities keep their individual, bounded effect contracts."""
    here = Path(__file__).resolve()
    if script in {here.with_name("live_device.py"), here.with_name("path_claims.py")}:
        return live_context_kind(script.name, arguments)
    if script == here.with_name("agent-mailbox.py"):
        return "mutating" if writes_output else _mailbox_intake_kind(arguments)
    if script == here.with_name("agent_project_memory.py"):
        return "mutating" if writes_output else local_context_kind("project-memory", arguments)
    if _is_trusted_moru_script(script, "agent-structure-check.py"):
        if not writes_output and allowlisted_cli_args(
            arguments, flags=STRUCTURE_CHECK_FLAGS, valued=STRUCTURE_CHECK_VALUED
        ):
            return "read_only"
        return "mutating"
    if _is_trusted_moru_script(script, "agent-os-status.py"):
        if not writes_output and allowlisted_cli_args(
            arguments, flags=OS_STATUS_FLAGS, valued=OS_STATUS_VALUED
        ):
            return "read_only"
        return "mutating"
    if _is_trusted_moru_script(script, "workflow.py"):
        if not writes_output and workflow_read_only_args(arguments):
            return "read_only"
    return None


# Launcher aliases whose one subcommand only reads the user-local store:
# alias -> (subcommand, its bare flags, its flags that take a value).
LOCAL_STORE_LOOKUPS = {
    "work-cards": ("list", {"--all"}, set()),
}


def _local_store_lookup_kind(alias: str, arguments: list[str]) -> str | None:
    """Read-only only for the exact lookup grammar; `close` writes."""
    subcommand, flags, valued = LOCAL_STORE_LOOKUPS[alias]
    seen, index = False, 0
    while index < len(arguments):
        name, has_value, _ = arguments[index].partition("=")
        if name == "--project" or (seen and name in valued):
            index += 1 if has_value else 2
        elif seen and arguments[index] in flags:
            index += 1
        elif not seen and arguments[index] == subcommand:
            seen, index = True, index + 1
        else:
            return None
    return "read_only" if seen else None


def _mailbox_intake_kind(arguments: list[str]) -> str | None:
    # Reference exchange writes only the bounded local context store. Explicit
    # execution evidence remains validated by the mailbox implementation.
    return local_context_kind("agent-mailbox", arguments)


def read_only_python_scripts() -> dict[Path, str]:
    """Strict digest-bound declarations supplied by the parent hook.

    One malformed entry invalidates the entire declaration. Partial acceptance
    would make an operator typo indistinguishable from an intentionally omitted
    check, so the only safe fallback is no script allowance.
    """

    raw_declaration = os.environ.get(READ_ONLY_PYTHON_SCRIPTS_ENV, "")
    if not raw_declaration:
        return {}
    try:
        raw = json.loads(raw_declaration)
    except (TypeError, ValueError):
        return {}
    if not isinstance(raw, dict) or set(raw) != {"schema_version", "scripts"}:
        return {}
    if raw.get("schema_version") != READ_ONLY_PYTHON_SCRIPTS_SCHEMA_VERSION:
        return {}
    entries = raw.get("scripts")
    if not isinstance(entries, list):
        return {}
    declarations: dict[Path, str] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            return {}
        raw_path = entry.get("path")
        digest = entry.get("sha256")
        if not isinstance(raw_path, str) or not isinstance(digest, str):
            return {}
        if SHA256_RE.fullmatch(digest) is None:
            return {}
        script = _canonical_regular_file(raw_path)
        if script is None or script in declarations:
            return {}
        if _file_sha256(script) != digest:
            return {}
        declarations[script] = digest
    return declarations


def _canonical_regular_file(raw_path: str) -> Path | None:
    """Return an absolute canonical regular non-symlink path, or nothing."""

    if not raw_path or "\x00" in raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return None
    try:
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=True)
        if candidate != resolved or not stat.S_ISREG(candidate.lstat().st_mode):
            return None
    except (OSError, ValueError):
        return None
    return candidate


def _file_sha256(path: Path) -> str | None:
    digest = hashlib.sha256()
    descriptor: int | None = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as source:
            descriptor = None
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return None
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    except (OSError, ValueError):
        return None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
    return digest.hexdigest()


# `gh` subcommand pairs that only report. Asking GitHub what a pull request
# says is inspection in the same sense `git log` is, and leaving `gh`
# unclassified made every one of them a mutation -- so reading a review from a
# protected checkout was refused outright, with no prompt to answer.
READ_ONLY_GH_SUBCOMMANDS = frozenset(
    {
        ("auth", "status"),
        ("issue", "list"),
        ("issue", "status"),
        ("issue", "view"),
        ("label", "list"),
        ("pr", "checks"),
        ("pr", "diff"),
        ("pr", "list"),
        ("pr", "status"),
        ("pr", "view"),
        ("release", "list"),
        ("release", "view"),
        ("repo", "list"),
        ("repo", "view"),
        ("run", "list"),
        ("run", "view"),
        ("search", "code"),
        ("search", "issues"),
        ("search", "prs"),
        ("search", "repos"),
        ("workflow", "list"),
        ("workflow", "view"),
    }
)
# Options that turn `gh api` from its default GET into a write, and options
# that write what they fetch to a file.
GH_WRITE_OPTIONS = frozenset(
    {"-X", "--method", "-f", "-F", "--input", "--raw-field", "--field", "-D", "--dir"}
)


def _gh_api_read_only(arguments: list[str]) -> bool:
    """Recognize REST GET/HEAD reports, consuming option values explicitly.

    Fields/input can change the default method, cache writes locally, headers
    can override server behavior, and GraphQL carries executable operations.
    Those and unknown flags keep the existing conservative classification.
    """
    valued = {"--method", "-X", "--jq", "-q", "--template", "-t",
              "--hostname", "--preview", "-p"}
    switches = {"--include", "-i", "--paginate", "--slurp", "--silent", "--verbose"}
    endpoint = None
    method = None
    index = 0
    while index < len(arguments):
        word = arguments[index]
        flag, equal, value = word.partition("=")
        if flag in valued:
            if not equal:
                index += 1
                if index >= len(arguments):
                    return False
                value = arguments[index]
            if not value:
                return False
            if flag in {"--method", "-X"}:
                if method is not None or value not in {"GET", "HEAD"}:
                    return False
                method = value
        elif word in switches:
            pass
        elif word.startswith("-") or endpoint is not None:
            return False
        else:
            endpoint = word
        index += 1
    if not endpoint:
        return False
    path = endpoint.split("?", 1)[0].strip("/")
    return bool(re.fullmatch(r"[A-Za-z0-9_{}./-]+", path)) and (
        path != "graphql" and not any(part in {".", ".."} for part in path.split("/"))
    )


def gh_command_kind(arguments: list[str]) -> str:
    """Read-only when the subcommand only reports and nothing writes a file."""

    native_kind = _native_classify_builtin_command("gh", arguments)
    if native_kind in {"read_only", "mutating"}:
        return native_kind
    if arguments[:1] == ["api"]:
        return "read_only" if _gh_api_read_only(arguments[1:]) else "mutating"
    words = [argument for argument in arguments if not argument.startswith("-")]
    names = {argument.split("=", 1)[0] for argument in arguments}
    if names & GH_WRITE_OPTIONS:
        return "mutating"
    if len(words) < 2:
        return "mutating"
    return "read_only" if (words[0], words[1]) in READ_ONLY_GH_SUBCOMMANDS else "mutating"


def _python_interpreter(token: str) -> bool:
    """Whether a token names a Python interpreter, whichever build it is.

    Used where the script decides the verdict and the interpreter only carries
    it. Stricter than it looks: the token must resolve to a real executable
    file, so a shell function or a missing name is not one.
    """

    if not token or "\x00" in token:
        return False
    selected = Path(token)
    if selected.is_absolute():
        candidate = selected
    elif selected.name == token:
        located = shutil.which(token)
        if not located:
            return False
        candidate = Path(located)
    else:
        return False
    if not candidate.name.startswith("python"):
        return False
    try:
        resolved = candidate.resolve(strict=True)
        return stat.S_ISREG(resolved.stat().st_mode) and os.access(resolved, os.X_OK)
    except (OSError, ValueError):
        return False


def _current_python_interpreter(token: str) -> bool:
    """Whether a token resolves to the Python running this hook.

    Kept strict for the digest-bound read-only scripts, where the declaration
    says what *this* interpreter will do with that file.
    """

    if not token or "\x00" in token:
        return False
    selected = Path(token)
    if selected.is_absolute():
        candidate = selected
    elif selected.name == token:
        located = shutil.which(token)
        if not located:
            return False
        candidate = Path(located)
    else:
        return False
    try:
        resolved = candidate.resolve(strict=True)
        runtime = Path(sys.executable).resolve(strict=True)
        return resolved == runtime and stat.S_ISREG(resolved.stat().st_mode)
    except (OSError, ValueError):
        return False


# Running the repository's own tests is verification, and the gate already
# allows every one of these when it stands alone: a non-Git command in the
# protected checkout defers to the permission layer, where the operator's
# answer persists. What it did not allow was the same command with a pipe on
# the end, because only a simple command reaches that deferral -- so `pytest`
# passed and `pytest | tail` was refused, and neither writes anything a
# worktree exists to isolate.
#
# Naming them here removes that asymmetry and nothing else. A compound line is
# still judged by its strictest part, so `pytest && rm -rf build` is mutating
# on the second half exactly as it was.
#
# This is a weaker claim than the digest-bound rule below, and deliberately so:
# a test run executes repository code, and `-m` cannot be pinned to a digest.
# It is bounded instead by naming the module, so `python3 -m pytest` is a test
# run and `python3 -m http.server` is not.
#
# The compile checks write `__pycache__` beside every source they compile, so
# they are read-only only while every path they name stays in the project the
# command runs in, or in temp (claude_bash_compile_check).
TEST_RUNNER_MODULES = frozenset({"pytest", "unittest", *COMPILE_CHECK_MODULES})


def test_runner_kind(tokens: list[str], cwd: Path | None = None) -> str | None:
    """Read-only when the line is a test or compile check and nothing else."""

    if not tokens:
        return None
    # `npm test` and `tsc --noEmit` share the Python runners' locality rule.
    node_kind = node_test_kind(tokens, cwd)
    if node_kind is not None:
        return node_kind
    if Path(tokens[0]).name == "pytest":
        return _test_runner_target_kind(tokens[1:], cwd)
    if not _names_a_python(tokens[0]):
        return None
    # `-m <module>` has to be the first thing the interpreter is given, so a
    # line that first runs a script, or opens an interactive shell, or takes
    # `-c`, never reaches this. Only `-B` (no bytecode) and `-W <filter>`
    # (warning display) may precede it: neither selects what runs.
    index = 1
    while index < len(tokens) and tokens[index] != "-m":
        if tokens[index] == "-B" or (tokens[index].startswith("-W") and len(tokens[index]) > 2):
            index += 1
        elif tokens[index] == "-W" and index + 1 < len(tokens):
            index += 2
        else:
            return None
    if len(tokens) < index + 2:
        return None
    module = tokens[index + 1]
    if module in COMPILE_CHECK_MODULES:
        return compile_check_kind(module, tokens[index + 2:], cwd)
    if module in TEST_RUNNER_MODULES:
        return _test_runner_target_kind(tokens[index + 2:], cwd)
    return None


# Options whose value is a pattern, expression, name or number, never a path:
# unittest's `-p/--pattern` and `-k`, pytest's `-k`/`-m` expressions, `-p`
# plugin names and the report/limit knobs. `test_*.py` there is a filename
# pattern matched inside the start directory, not a place the run goes.
_TEST_RUNNER_NON_PATH_OPTIONS = frozenset({
    "-p", "--pattern", "-k", "-m", "--maxfail", "--tb", "-n", "--numprocesses",
    "--durations", "--durations-min", "-r", "--color", "--capture",
    "--log-level", "--log-cli-level", "--import-mode",
})
# Options whose value is a path the run reads or writes, so it is checked.
# `-o/--override-ini key=value` is checked on its value: `cache_dir=` names one.
_TEST_RUNNER_PATH_OPTIONS = frozenset({
    "-s", "--start-directory", "-t", "--top-level-directory", "--rootdir",
    "-c", "--confcutdir", "--basetemp", "--junitxml", "--junit-xml",
    "-o", "--override-ini",
})


def _test_runner_target_kind(
    arguments: list[str], cwd: Path | None, *, allow_addopts: bool = True,
) -> str:
    """Keep a test run local only while its visible paths stay local.

    A bare module or selector is relative to the current project. Path option
    values and pytest's ``file.py::Test`` form are checked; pattern, expression
    and count option values are not paths and are skipped. With no cwd, keep the
    legacy classification; callers resolving write targets pass their cwd.
    """

    if cwd is None:
        return "read_only"
    index = 0
    operands_only = False
    while index < len(arguments):
        argument = arguments[index]
        index += 1
        if operands_only or not argument.startswith("-") or argument == "-":
            values = [argument]
        elif argument == "--":
            operands_only = True
            continue
        else:
            if argument.startswith("--"):
                name, equal, attached = argument.partition("=")
                has_value = bool(equal)
            else:
                name, attached = argument[:2], argument[2:]
                has_value = bool(attached)
            if name in _TEST_RUNNER_NON_PATH_OPTIONS:
                if not has_value:
                    index += 1
                continue
            if name in _TEST_RUNNER_PATH_OPTIONS:
                if not has_value:
                    if index >= len(arguments):
                        continue
                    attached = arguments[index]
                    index += 1
                if name in {"-o", "--override-ini"}:
                    key, separator, ini_value = attached.partition("=")
                    if key == "addopts":
                        if not separator or not allow_addopts:
                            return "mutating"
                        try:
                            nested = shlex.split(ini_value)
                        except ValueError:
                            return "mutating"
                        if _test_runner_target_kind(nested, cwd, allow_addopts=False) != "read_only":
                            return "mutating"
                        continue
                    attached = ini_value
                values = [attached]
            elif has_value:
                values = [attached]
            else:
                # An unknown switch: whatever follows is judged on its own.
                continue
        for value in values:
            for candidate in value.split("::"):
                if candidate and not _test_target_local(candidate, cwd):
                    return "mutating"
    return "read_only"


def _names_a_python(token: str) -> bool:
    """Whether this token is a Python interpreter, whichever one it is.

    Looser than `_current_python_interpreter`, and it has to be: that one
    answers "will *this* interpreter run the file we hashed", which is the
    right question for a digest-bound script and the wrong one here. What
    bounds this allowance is the module named after `-m`, not which Python
    reaches it.
    """

    if not token or "\x00" in token:
        return False
    name = Path(token).name
    if not name.startswith("python"):
        return False
    suffix = name[len("python"):]
    return suffix == "" or all(part.isdigit() for part in suffix.split(".") if part)


def read_only_script_kind(tokens: list[str]) -> str | None:
    """Read-only when a digest-bound script is what the interpreter runs.

    The script has to be the interpreter's first argument, which is what keeps
    `-c`, `-m` and `-i` out: none of them can occupy that position and still
    resolve to a declared path. An unresolvable or undeclared path returns None
    and falls through to the mutating default, so the allowance fails closed.
    """

    if len(tokens) < 2:
        return None
    if not _current_python_interpreter(tokens[0]):
        return None
    script = _canonical_regular_file(tokens[1])
    if script is None:
        return None
    declarations = read_only_python_scripts()
    expected_digest = declarations.get(script)
    if expected_digest is None or _file_sha256(script) != expected_digest:
        return None
    return "read_only"


# A `sed` script writes through `w`, `W` and the `s///w` flag, and `-i`
# rewrites the operand in place. What remains -- printing a line range and
# substituting text on the way through a pipe -- writes nothing, and refusing
# it meant no pipeline could reshape the output it was reading.
SED_INERT_FLAGS = frozenset(
    {
        "--null-data",
        "--posix",
        "--quiet",
        "--regexp-extended",
        "--separate",
        "--silent",
        "--unbuffered",
        "-E",
        "-n",
        "-r",
        "-s",
        "-u",
        "-z",
    }
)
SED_INERT_SHORT_LETTERS = frozenset("Enrsuz")
SED_ADDRESS = r"(?:\d+|\$|/(?:\\.|[^/\\])*/)(?:,(?:\d+|\+|\+\d+|\$|/(?:\\.|[^/\\])*/))?"
# The delimiter is barred from being a word character, which is what stops a
# `w` command from being spelled as one. The flags omit `w`, which opens the
# file it names, and `e`, which hands the result to a shell.
SED_SUBSTITUTION = (
    r"s(?P<delimiter>[^\\\w\s])"
    r"(?:\\.|(?!(?P=delimiter))[^\\])*(?P=delimiter)"
    r"(?:\\.|(?!(?P=delimiter))[^\\])*(?P=delimiter)"
    r"[gpiImM0-9]*"
)
SED_READ_ONLY_COMMAND_RE = re.compile(
    rf"\s*(?:{SED_ADDRESS})?\s*!?\s*(?:{SED_SUBSTITUTION}|p|=|d|q(?:\s+\d+)?)\s*"
)


def sed_script_is_read_only(script: str) -> bool:
    """Whether every command in a script only prints or substitutes.

    Split on `;` without regard for a delimiter that holds one, so `s/a;b/c/`
    fails to parse and is refused. That is the strict direction: a script this
    module cannot read is one it cannot claim writes nothing.
    """

    return bool(script.strip()) and all(
        SED_READ_ONLY_COMMAND_RE.fullmatch(part) for part in script.split(";")
    )


def sed_kind(args: list[str]) -> str:
    """Read-only when sed neither edits in place nor writes from its script.

    Options are read wherever they appear rather than only in front of the
    script, because GNU sed accepts them after the operands too: judging only a
    leading run would have read `sed 's/a/b/' -i notes.txt` as a pipe filter
    while it rewrote the file.
    """

    scripts: list[str] = []
    script_taken = False
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in {"-e", "--expression"}:
            if index + 1 >= len(args):
                return "mutating"
            scripts.append(args[index + 1])
            script_taken = True
            index += 2
            continue
        if argument.startswith("--expression="):
            scripts.append(argument.split("=", 1)[1])
            script_taken = True
            index += 1
            continue
        if argument in SED_INERT_FLAGS or (
            len(argument) > 1
            and argument.startswith("-")
            and not argument.startswith("--")
            and set(argument[1:]) <= SED_INERT_SHORT_LETTERS
        ):
            index += 1
            continue
        if argument.startswith("-") and argument != "-":
            return "mutating"
        if not script_taken:
            scripts.append(argument)
            script_taken = True
        index += 1
    if not scripts:
        return "mutating"
    return "read_only" if all(map(sed_script_is_read_only, scripts)) else "mutating"


def find_writes(args: list[str]) -> bool:
    """Whether a `find` invocation carries an action that runs or writes.

    Matched by prefix rather than by exact spelling, so the `dir` and `f`
    variants an enumeration keeps missing -- `-execdir`, `-okdir`, `-fprintf`,
    `-fprint0` -- are covered by the option they extend. Every other primary is
    a test or a traversal option and opens nothing.
    """

    native_kind = _native_classify_builtin_command("find", args)
    if native_kind in {"read_only", "mutating"}:
        return native_kind == "mutating"
    return any(
        argument in {"-delete", "-fls"}
        or argument.startswith(("-exec", "-ok", "-fprint"))
        for argument in args
    )


def sort_writes(args: list[str]) -> bool:
    """Whether a `sort` invocation names a write or executable path.

    Long options are compared the way the Git module compares unsafe options:
    an abbreviation is what the option starts with, so `--outp` is caught
    without enumerating every prefix. Besides writing its output, `sort` can
    create temporary files in a caller-selected directory and invoke a named
    compression program. The short write options can be bundled into a cluster
    (`-uo out`, `-uT .`), so the cluster's letters decide.
    """

    native_kind = _native_classify_builtin_command("sort", args)
    if native_kind in {"read_only", "mutating"}:
        return native_kind == "mutating"
    unsafe_long_options = (
        "--compress-program",
        "--output",
        "--temporary-directory",
    )
    for argument in args:
        name = argument.split("=", 1)[0]
        if name.startswith("--"):
            if len(name) > 2 and any(
                option.startswith(name) for option in unsafe_long_options
            ):
                return True
            continue
        if name.startswith("-") and any(option in name[1:] for option in "oT"):
            return True
    return False


def bash_command_kind(tokens: list[str], syntax_is_simple: bool, cwd: Path | None = None) -> str:
    # Checked before either path: a clustered operator such as `>|` or `&>`
    # carries no metacharacter the simple path would notice and no punctuation
    # the segment splitter would act on, so both paths read it as a word.
    if unmodelled_operator(tokens):
        return "mutating"
    if syntax_is_simple:
        # Only a lone command: removing Moru's own backup files is lifecycle
        # housekeeping, but chained with anything it keeps the normal verdict.
        if moru_backup_removal(tokens, cwd):
            return RUNTIME_CONTROL_KIND
        return simple_command_kind(tokens, cwd)
    # A compound command used to be mutating on sight, so plain inspection like
    # `grep ... | head` was blocked in a protected checkout and every diagnosis
    # had to be rewritten as single commands. Judge it by its parts instead and
    # keep the strictest kind any part earns.
    #
    # Chaining is how a control hook would be smuggled next to a write, but a
    # write is exactly what a `mutating` part already reports, and that verdict
    # still wins here. Voiding the bootstrap allowance on sight of a pipe
    # instead denied `git fetch && git worktree add`, the one command the
    # worktree denial message tells the reader to run.
    segments = command_segments(tokens) if tokens else None
    if not segments:
        return "mutating"
    # A segment that is only a shell keyword runs nothing, so it earns no kind.
    # Every command a loop or branch actually runs still arrives as its own
    # segment and is classified below.
    commands = [shell_keyword_command(segment) for segment in segments]
    # Leading `cd ... &&` was resolved by bash_invocation. A later change can
    # select a second project's tests even with no test path argument. Keep
    # both possible directories for a literal cd, since shell control flow
    # may skip it; unsupported changes never earn a test-run allowance.
    if any(command and command[0] in DIRECTORY_CHANGERS for command in commands):
        if any(_is_test_runner_command(command) for command in commands if command):
            kinds = _compound_test_kinds(commands, cwd)
        else:
            kinds = {simple_command_kind(command, None) for command in commands if command}
    else:
        kinds = {simple_command_kind(command, cwd) for command in commands if command}
    if not kinds:
        return "read_only"
    # Ordered strictest first, so the weakest allowance any part needs is the
    # one the whole command gets.
    for kind in ("mutating", "bootstrap", "workflow_start", RUNTIME_CONTROL_KIND):
        if kind in kinds:
            return kind
    return "read_only"


def _is_test_runner_command(command: list[str]) -> bool:
    unwrapped = strip_env_assignments(command)
    if unwrapped:
        unwrapped = strip_env_wrapper(unwrapped)
    return bool(unwrapped and test_runner_kind(unwrapped) is not None)


def _compound_test_kinds(commands: list[list[str]], cwd: Path | None) -> set[str]:
    """Classify tests under every directory a compound line may reach."""

    if cwd is None:
        return {"mutating"}
    possible = [cwd]
    kinds: set[str] = set()
    changed = False
    for command in commands:
        if not command:
            continue
        if command[0] in DIRECTORY_CHANGERS:
            if changed or command[0] != "cd" or len(command) != 2 or command[1] == "-":
                return {"mutating"}
            changed = True
            try:
                destination = resolve_target(cwd / command[1])
            except (OSError, RuntimeError):
                return {"mutating"}
            if destination is None:
                return {"mutating"}
            possible = list(dict.fromkeys([cwd, destination]))
            kinds.add(simple_command_kind(command, cwd))
            continue
        is_test = _is_test_runner_command(command)
        for directory in possible:
            if is_test and not check_target_local(str(directory), cwd):
                return {"mutating"}
            kinds.add(simple_command_kind(command, directory))
    return kinds


def contains_workflow_start(tokens: list[str]) -> bool:
    """Whether one of the commands on this line is a workflow start hook.

    Asked only to choose what a refusal should say, never to decide one: the
    line's verdict is already `mutating` because of whatever the start was
    chained with, and that verdict does not move. A line carrying a redirection
    cannot be split into segments, so the whole token list gets the one look --
    a start behind a redirection is exactly the case worth naming.
    """

    if not tokens:
        return False
    segments = command_segments(tokens) or [tokens]
    return any(
        simple_command_kind(command) == "workflow_start"
        for command in (shell_keyword_command(segment) for segment in segments)
        if command
    )


# A `gh pr create` body is read from the file, never written to it, and the
# body an agent writes for a PR naturally lives in the worktree it is
# publishing. `-F` is `--body-file` for this subcommand only; for `gh api` the
# same letter is `--field`, which is why the command and its two subcommand
# words are part of the key rather than the option alone.
PULL_REQUEST_BODY_OPTIONS = frozenset({"--body-file", "-F"})
# The installer's `--target` names the project it would install into, and a
# run that declares itself a dry run or a check writes nothing anywhere -- it
# prints what would change. Without this, checking another project's hooks was
# read as writing into that project.
INSTALLER_NO_WRITE_FLAGS = frozenset({"--dry-run", "--check"})
INSTALLER_READ_ONLY_VALUE_OPTIONS = frozenset({"--target"})
# A lifecycle hook's `--rules` names the shared guidance root it reads its
# route and required documents out of. `--project` is the one it writes, and
# stays a write target here. Reading both as writes is why `moru-hook start
# --project <other repo> --rules <moru checkout>` was refused as a write into
# the Moru checkout -- a denial naming a repository the run never touches, and
# one whose stated remedy could not be followed, because every spelling of the
# command has to say where the rules live.
RULES_READ_ONLY_VALUE_OPTIONS = frozenset({"--rules"})
# Prose a lifecycle hook records, never a place it writes. A `--request` quoting
# the user, or review evidence naming the checkout it read, put that checkout
# in the verdict for a run bound to a different `--project`. `--evidence` is a
# path and is not prose, so the evidence pattern requires a prefix word.
LIFECYCLE_PROSE_OPTIONS = frozenset(
    {"--request", "--target-summary", "--continuation-scope", "--intent", "--owner-message-evidence"}
)
PROSE_EVIDENCE_OPTION_RE = re.compile(r"--[a-z][a-z-]*-evidence")
# A commit or tag message is text Git stores; it names no file. Reading
# `\$MORU_HOME` in a keyflow-cli commit message as a path put the Moru checkout
# in the refusal of a commit into keyflow-cli.
#
# A message long enough and free of `/` read as one over-long file name, which
# the filesystem refuses to describe, so `git -C <worktree> commit -qam "..."`
# was judged against the declared main checkout instead of its worktree. The
# other subcommands below take `-m` with the same meaning and stand to fail
# the same way. Each maps to the short flags Git lets precede `m` in one
# bundle (`-qam`, `tag -am`): exactly the letters that take no value, since a
# value-taking letter such as `-F` would swallow the `m` as its own operand.
# A subcommand mapped to no letters is claimed only in its unbundled spellings.
MESSAGE_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "commit": frozenset("aqvsnepioz"),
    "commit-tree": frozenset(),
    "tag": frozenset("asfdvlei"),
    "merge": frozenset(),
    "stash": frozenset(),
    "notes": frozenset(),
}
# The options of each subcommand that take their value as the next word, per
# Git's documentation. A `-m` in that position is the option's value, not a
# message, so `commit-tree <tree> -p -m <path>` writes no message and `<path>`
# is judged. Options whose value is optional (`-S[<keyid>]`, `--gpg-sign`,
# `-u[<mode>]`, `tag -n[<num>]`) take it only attached and consume nothing.
# Erring towards an entry is the safe direction: a word wrongly consumed is
# judged as a place, never exempted as a message.
MESSAGE_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "commit": frozenset({
        "-F", "-C", "-c", "-t", "--file", "--reuse-message", "--reedit-message",
        "--fixup", "--squash", "--author", "--date", "--template", "--cleanup",
        "--trailer", "--pathspec-from-file",
    }),
    "commit-tree": frozenset({"-p", "-F"}),
    "tag": frozenset({
        "-u", "-F", "--local-user", "--file", "--cleanup", "--format", "--sort",
        "--contains", "--no-contains", "--merged", "--no-merged", "--points-at",
        "--trailer",
    }),
    "merge": frozenset({
        "-s", "-X", "-F", "--strategy", "--strategy-option", "--file",
        "--into-name", "--cleanup",
    }),
    "stash": frozenset({"--pathspec-from-file"}),
    "notes": frozenset({
        "-F", "-C", "-c", "--ref", "--file", "--reuse-message", "--reedit-message",
    }),
}
MESSAGE_OPTIONS = frozenset({"-m", "--message"})


def read_only_path_token_indices(tokens: list[str], cwd: Path | None = None) -> frozenset[int]:
    """Token positions this command's own text proves it only reads from.

    Not a rule that paths are reads until proven otherwise: the default here
    stays that every path a command names is a place it may write, because
    that default is what makes the gate safe to be wrong in. Each exemption
    names one command, one declaration inside that command, and the single
    operand that declaration makes read-only, and a command that does not
    match exactly keeps every one of its paths.

    Positions rather than values, for the reason the copy sources already
    are: a later segment may spell a write target exactly like an earlier
    command's read operand.
    """

    indices = set(copy_source_token_indices(tokens))
    start = 0
    for index, token in enumerate([*tokens, ";"]):
        if token not in COPY_SEGMENT_SEPARATORS:
            continue
        if start < index:
            indices.update(_declared_read_indices(tokens[start:index], start, cwd))
        start = index + 1
    return frozenset(indices)


def _declared_read_indices(tokens: list[str], offset: int, cwd: Path | None = None) -> list[int]:
    """The read-only operands of one simple command, or nothing at all."""

    if not tokens:
        return []
    command = strip_env_assignments(tokens)
    if command:
        command = strip_env_wrapper(command)
    if not command:
        return []
    # Keep indices in the original shell command while interpreting the same
    # safe environment prefix as simple_command_kind. Never unwrap executor vars.
    offset += len(tokens) - len(command)
    tokens = command
    from claude_archive_paths import archive_operands

    archive = archive_operands(tokens)
    if archive is not None:
        return [offset + index for index in archive[0]]
    live_control_reads = _live_device_control_read_indices(tokens, offset)
    if live_control_reads is not None:
        return live_control_reads
    figma_effect = figma_command_effect(tokens, cwd)
    if figma_effect is not None:
        return [offset + index for index in figma_effect[1]]
    # A proven read segment can precede a write in another repository. Its
    # operands are not write targets of that later command. Redirections keep
    # the conservative path because they may write independently of the reader.
    if not any(token in {">", ">>", "<", "<<", ">&", "<&"} for token in tokens) and not unmodelled_operator(tokens):
        if simple_command_kind(tokens, cwd) == "read_only":
            return list(range(offset, offset + len(tokens)))
    if _creates_a_pull_request(tokens):
        return _option_value_indices(tokens, offset, PULL_REQUEST_BODY_OPTIONS)
    if Path(tokens[0]).name == "gh":
        if tokens[1:3] == ["release", "create"]:
            return _option_value_indices(tokens, offset, frozenset({"--notes-file", "-F"}))
        if tokens[1:2] == ["api"]:
            return _option_value_indices(tokens, offset, frozenset({"--input"}))
    if _is_installer_without_writes(tokens):
        return _option_value_indices(tokens, offset, INSTALLER_READ_ONLY_VALUE_OPTIONS)
    if _is_lifecycle_hook_invocation(tokens):
        # The trusted program (and its script in interpreter form) is read,
        # even when it lives in the protected shared checkout. Keep --project,
        # output operands and later shell segments governed as write targets.
        program_indices = [offset]
        if _python_interpreter(tokens[0]):
            program_indices.append(offset + 1)
        return program_indices + _option_value_indices(
            tokens,
            offset,
            RULES_READ_ONLY_VALUE_OPTIONS | LIFECYCLE_PROSE_OPTIONS
            | {token.partition("=")[0] for token in tokens
               if PROSE_EVIDENCE_OPTION_RE.fullmatch(token.partition("=")[0])},
        )
    if _is_hq_lead_cli(tokens):
        # HQ owners run Moru's lead CLI by its path in the shared checkout; running it reads that script. Its writes
        # go to `--project` (the lead inbox, sub-run records), which stays judged as a write target.
        return [offset, offset + 1]
    shell_run_index = _shell_run_cli_script_index(tokens, cwd)
    if shell_run_index is not None:
        # Running Moru's trusted shell-run supervisor reads that script;
        # --project, wrapped operands after --, and redirections stay governed.
        return [offset, offset + shell_run_index]
    lab_worker_index = _moru_cli_script_index(tokens, "agent_lab_worker.py", cwd)
    if lab_worker_index is not None:
        # Running the trusted worker CLI reads that script; --folder, --prompt-file and redirections stay governed.
        return [offset, offset + lab_worker_index]
    if _is_cleanup_script_invocation(tokens, cwd):
        # Executing the installed script reads it. Its checkout and evidence
        # operands, as well as any shell redirections, remain governed.
        return [offset, offset + 1]
    if _is_moru_control_cli(tokens):
        # Running moru-control reads its own CLI script in the moru-control checkout rather than writing to it.
        return [offset, offset + 1]
    outputs = git_diff_artifact_output(tokens)
    if outputs is not None:
        return [offset + index for index in range(len(tokens)) if index not in outputs]
    if git_index_patch(tokens):
        return [offset + len(tokens) - 1]
    if Path(tokens[0]).name == "git":
        subcommand, arguments = git_subcommand(tokens)
        if subcommand in MESSAGE_SUBCOMMANDS:
            msg_start = len(tokens) - len(arguments)
            native_indices = _native_message_value_indices(tokens, offset, msg_start, subcommand)
            if native_indices is not None:
                return native_indices
            return _message_value_indices(
                tokens,
                offset,
                msg_start,
                MESSAGE_SUBCOMMANDS[subcommand],
                MESSAGE_VALUE_OPTIONS[subcommand],
            )
    return []


def _live_device_control_read_indices(tokens: list[str], offset: int) -> list[int] | None:
    """A trusted Live control reads its program; only --project names its target.

    This does not classify the command as read-only or waive its target's
    lifecycle. Invalid grammar and unrelated programs keep all paths governed.
    """
    if not _python_interpreter(tokens[0]):
        return None
    script_index = 2 if tokens[1:2] == ["-B"] else 1
    if len(tokens) <= script_index:
        return None
    script = Path(tokens[script_index]).expanduser()
    try:
        if not script.is_absolute() or script.resolve() != Path(__file__).with_name("live_device.py").resolve():
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    if live_context_kind("live_device.py", tokens[script_index + 1:]) != "mutating":
        return None
    targets = set(_option_value_indices(tokens, offset, frozenset({"--project"})))
    return [offset + index for index in range(len(tokens)) if offset + index not in targets]


def _message_value_indices(
    tokens: list[str],
    offset: int,
    start: int,
    bundle_flags: frozenset[str],
    value_options: frozenset[str],
) -> list[int]:
    """Where a commit or tag message is written, in any of its spellings.

    Unlike `_option_value_indices`, a message may begin with `-`, so the word
    after `-m` is claimed whatever it looks like: Git takes it as the message.
    That word is then consumed, never read again as an option, and the scan
    stops at `--`: past it `-m` is a pathspec, so `commit -m -m <path>` and
    `commit -- -m <path>` leave `<path>` judged as the place it is.

    Only the subcommand's own arguments are scanned, from `start`, so a global
    `-c` or `-C` value is never mistaken for a bundle. A bundle such as `-qam`
    is a message option only when every letter before its `m` is one of
    `bundle_flags`; its message is the rest of the bundle, or the next word
    when `m` ends it.

    An option in `value_options` takes the next word as its value, so that
    word is skipped whatever it looks like: `-p -m <path>` names a parent
    `-m`, and `<path>` stays an operand to judge. A long option is matched by
    any prefix Git would accept as its abbreviation, and a bundle ending in a
    value letter (`-qF`) consumes the next word too. A value written in the
    same word (`--file=x`, `-Fx`) consumes nothing.
    """

    long_values = [option for option in value_options if option.startswith("--")]
    short_values = {option[1] for option in value_options if not option.startswith("--")}
    found: list[int] = []
    index = start
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            break
        if token in MESSAGE_OPTIONS:
            if index + 1 < len(tokens):
                found.append(offset + index + 1)
            index += 2
            continue
        if token.startswith("--message="):
            found.append(offset + index)
        elif token.startswith("--"):
            if "=" not in token and any(option.startswith(token) for option in long_values):
                index += 2
                continue
        elif token.startswith("-"):
            step = _short_bundle_step(token[1:], bundle_flags, short_values)
            if step == "message_here":
                found.append(offset + index)
            elif step == "message_next":
                if index + 1 < len(tokens):
                    found.append(offset + index + 1)
                index += 2
                continue
            elif step == "value_next":
                index += 2
                continue
        index += 1
    return found


def _short_bundle_step(
    letters: str, bundle_flags: frozenset[str], short_values: set[str]
) -> str:
    """How one short-option bundle uses the words after it, as Git parses it.

    Letters are read left to right as Git does: a flag lets the next letter
    through, `m` or a value letter ends the bundle and takes the rest of the
    word, or the next word when it is the last letter. Any other letter stops
    the reading with no claim, so an unknown or optional-value letter such as
    `-u` or `-S` never turns its own attached text into a message.
    """

    for position, letter in enumerate(letters):
        last = position + 1 == len(letters)
        if letter == "m":
            return "message_next" if last else "message_here"
        if letter in short_values:
            return "value_next" if last else "value_here"
        if letter not in bundle_flags:
            return "unknown"
    return "flags"


def _option_value_indices(
    tokens: list[str], offset: int, options: frozenset[str]
) -> list[int]:
    """Where each of these options carries its value, `--opt=x` or `--opt x`.

    A following token that looks like an option is not claimed: `--body-file
    --draft` names no file, and reading the next word regardless would exempt
    a flag and then leave the real operand unexamined.
    """

    found: list[int] = []
    for index, token in enumerate(tokens):
        name, separator, _value = token.partition("=")
        if name not in options:
            continue
        if separator:
            found.append(offset + index)
        elif index + 1 < len(tokens) and not tokens[index + 1].startswith("-"):
            found.append(offset + index + 1)
    return found


def _creates_a_pull_request(tokens: list[str]) -> bool:
    if Path(tokens[0]).name != "gh":
        return False
    words = [token for token in tokens[1:] if not token.startswith("-")]
    return words[:2] == ["pr", "create"]


def _is_hq_lead_cli(tokens: list[str]) -> bool:
    """Whether a Python runs Moru's own `scripts/agent_sub_run.py`, proved by its siblings like the installer."""

    if len(tokens) < 2 or not _python_interpreter(tokens[0]):
        return False
    try:
        script = Path(tokens[1]).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return _is_trusted_moru_script(script, "agent_sub_run.py")


_SHELL_RUN_HELP_ARGS = (
    ["--help"],
    ["-h"],
    ["start", "--help"],
    ["start", "-h"],
    ["run", "--help"],
    ["run", "-h"],
    ["step", "--help"],
    ["step", "-h"],
    ["stop", "--help"],
    ["stop", "-h"],
)


def _shell_run_cli_script_index(tokens: list[str], cwd: Path | None = None) -> int | None:
    """Index of trusted `scripts/agent_shell_run.py` in `tokens`, or None."""

    return _moru_cli_script_index(tokens, "agent_shell_run.py", cwd)


def _lab_worker_follows(tokens: list[str], cwd: Path | None = None) -> bool:
    """Whether the trusted worker CLI only follows one worker: it changes no project, only worker records."""

    index = _moru_cli_script_index(tokens, "agent_lab_worker.py", cwd)
    if index is None or tokens[index + 1:index + 2] not in (["wait"], ["status"]):
        return False
    valued = {"--run", "--timeout"} if tokens[index + 1] == "wait" else {"--run"}
    return allowlisted_cli_args(tokens[index + 2:], flags=frozenset(), valued=frozenset(valued))


def _moru_cli_script_index(tokens: list[str], name: str, cwd: Path | None = None) -> int | None:
    """Index of the trusted Moru script `name` that a Python runs in `tokens`, or None."""

    if len(tokens) < 2 or not _python_interpreter(tokens[0]):
        return None
    script_index = 2 if tokens[1:2] == ["-B"] else 1
    if len(tokens) <= script_index:
        return None
    script = Path(tokens[script_index]).expanduser()
    if not script.is_absolute():
        script = (cwd or Path.cwd()) / script
    return script_index if _is_trusted_moru_script(script, name) else None


def _is_moru_control_cli(tokens: list[str]) -> bool:
    """Whether Node runs a real `bin/moru-control.mjs`, proved by its sibling `src/hq-new-project.mjs`."""

    if len(tokens) < 2 or Path(tokens[0]).name not in {"node", "node.exe"}:
        return False
    try:
        script = Path(tokens[1]).expanduser().resolve()
    except (OSError, ValueError):
        return False
    if script.name != "moru-control.mjs" or script.parent.name != "bin":
        return False
    root = script.parent.parent
    return (root / "src" / "hq-new-project.mjs").is_file() and (root / "package.json").is_file()


def is_moru_control_new_project(tokens: list[str]) -> bool:
    """Whether tokens invoke trusted `moru-control new-project`."""

    if not _is_moru_control_cli(tokens):
        return False
    index = 2
    while index < len(tokens):
        token = tokens[index]
        if token in {"--home", "--catalog-path"}:
            index += 2
            continue
        if token.startswith(("--home=", "--catalog-path=")):
            index += 1
            continue
        return token == "new-project"
    return False


def _is_lifecycle_hook_invocation(tokens: list[str]) -> bool:
    """Whether this is a Moru lifecycle hook, named together with a subcommand.

    Both halves of the key are required. The program has to be the stable
    launcher or `agent-hook.py` proved by its siblings -- the same proof the
    installer exemption above uses, and for the same reason: matching a script
    by name would hand the allowance to anything an agent drops in /tmp. The
    word after it has to be a hook this launcher actually runs, so a future
    subcommand that treats `--rules` as somewhere to write does not inherit
    the exemption by default.
    """

    command = _launcher_hook_tokens(tokens)
    return bool(command) and command[1] in HOOKS_READING_RULES


def _launcher_hook_tokens(tokens: list[str]) -> list[str]:
    """The `<launcher> <hook> ...` form of this command, or nothing."""

    if len(tokens) < 2:
        return []
    executable = _resolve_launcher_or_executable(tokens[0])
    if executable is None:
        return []
    if executable in _launcher_paths():
        # The launcher also accepts `agent-hook <subcommand>`; normalize that
        # one alias exactly as runtime_control_kind does.
        if tokens[1] == "agent-hook" and len(tokens) > 2:
            return [tokens[0], *tokens[2:]]
        return list(tokens)
    if executable == Path(__file__).resolve().with_name("agent-hook.py"):
        return list(tokens)
    if not _python_interpreter(tokens[0]) or len(tokens) < 3:
        return []
    try:
        script = Path(tokens[1]).expanduser().resolve()
    except (OSError, ValueError):
        return []
    if script != Path(__file__).resolve().with_name("agent-hook.py"):
        return []
    return [tokens[0], *tokens[2:]]


def _is_cleanup_script_invocation(tokens: list[str], cwd: Path | None) -> bool:
    """Identify a cleanup script at the trusted Moru root."""
    if len(tokens) < 2 or not _python_interpreter(tokens[0]):
        return False
    script = Path(tokens[1]).expanduser()
    if not script.is_absolute():
        script = (cwd or Path.cwd()) / script
    name = script.name
    return name in {"agent_retire_delivery.py", "agent_retire_archives.py",
                    "agent_exhaustive_record.py"} and _is_trusted_moru_script(script, name)


def _is_installer_without_writes(tokens: list[str]) -> bool:
    """Whether this is the Moru installer, declaring that it will not write.

    Matched the way the installer is matched everywhere else in this module:
    the stable launcher's own subcommand, or a Python running the installer
    script from inside a checkout, proved by its siblings. Matching the script
    by name alone would hand the exemption to anything an agent drops in /tmp
    and calls `setup-agent-hooks.py`.
    """

    if not INSTALLER_NO_WRITE_FLAGS & set(tokens) or len(tokens) < 2:
        return False
    try:
        executable = Path(tokens[0]).expanduser().resolve()
    except (OSError, ValueError):
        return False
    if executable in _launcher_paths():
        return tokens[1] == "setup-agent-hooks"
    if not _python_interpreter(tokens[0]):
        return False
    try:
        script = Path(tokens[1]).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return _is_trusted_moru_script(script, "setup-agent-hooks.py")


def strip_env_wrapper(tokens: list[str]) -> list[str] | None:
    """Drop an `env` prefix, or refuse the command when it hides its program.

    `strip_env_assignments` reads `VAR=value cmd` and stops at anything else,
    so `env VAR=value cmd` left `env` itself as the program and every such
    command was judged a mutation -- a workflow `start` among them, which the
    gate then denied by telling the agent to run the workflow start hook it
    was running.

    Only the options that cannot change what the program does are stepped
    over. `-i`, `-u`, `-C` and `-P` each decide the environment or the search
    path the command runs with, which is the same thing the inertness rule
    above refuses to guess at, and `-S` hides the program inside its own value.
    Each assignment behind `env` is put back through that inertness rule, so
    `env LD_PRELOAD=... cat f` is refused exactly as its bare spelling is --
    and so is `env MORU_HOME=<root> <launcher> start`, because that name
    selects which checkout's scripts the launcher will run.
    """

    if not tokens or Path(tokens[0]).name != "env":
        return tokens
    ok, native_cmd = _native_strip_env("wrapper", tokens)
    if ok:
        return native_cmd
    command = tokens
    for _ in range(len(tokens) + 1):
        if not command or Path(command[0]).name != "env":
            return command
        stepped = past_env_options(
            command,
            1,
            value_options=frozenset(),
            flags=ENV_IDENTITY_ONLY_FLAGS,
        )
        if stepped is None:
            return None
        command = strip_env_assignments(command[stepped:])
        if command is None:
            return None
    return None


INSTALLED_EXECUTABLE_ROOTS = (Path("/bin"), Path("/usr/bin"), Path("/usr/libexec"),
                              Path("/usr/local"), Path("/opt/homebrew"))


def _trusted_installed_executable(
    token: str, roots: tuple[Path, ...] = INSTALLED_EXECUTABLE_ROOTS,
) -> bool:
    """Allow installed absolute tools, never a project executable by path or symlink."""
    path = Path(token)
    if not path.is_absolute():
        return False
    try:
        target = path.resolve(strict=True)
        installed_roots = tuple(root.resolve(strict=True) for root in roots if root.exists())
    except (OSError, RuntimeError):
        return False
    return (path.is_file() and os.access(path, os.X_OK)
            and any(path.is_relative_to(root) for root in roots)
            and any(target.is_relative_to(root) for root in installed_roots))


# Programs with no option that writes a file or runs another program, so input
# that `xargs` appends to them cannot turn a lookup into anything else.
_XARGS_READERS = frozenset({
    "basename", "cat", "dirname", "du", "egrep", "fgrep", "grep", "head", "jq",
    "ls", "md5", "readlink", "realpath", "sha256sum", "shasum", "stat", "tail", "wc",
})


def xargs_runs_reader(arguments: list[str]) -> bool:
    """`xargs` feeding one reader. Replacement (`-I`) and unknown options are refused.

    `rg` runs a program for `--pre`, so it qualifies only when the appended
    input lands after `--` and therefore cannot become an option.
    """
    native_kind = _native_classify_builtin_command("xargs", arguments)
    if native_kind in {"read_only", "mutating"}:
        return native_kind == "read_only"
    index = 0
    while index < len(arguments) and arguments[index].startswith("-"):
        word = arguments[index]
        if word in {"-0", "-r", "--null", "--no-run-if-empty"}:
            index += 1
        elif word in {"-n", "-L", "-P"}:
            index += 2
        elif word[:2] in {"-n", "-L", "-P"} and word[2:].isdigit():
            index += 1
        else:
            return False
    program = arguments[index:]
    if not program:
        return False
    if program[0] == "rg":
        return "--" in program and not any(
            word == "--pre" or word.startswith("--pre=") for word in program)
    return program[0] in _XARGS_READERS


def simple_command_kind(tokens: list[str], cwd: Path | None = None) -> str:
    if tokens in (["break"], ["continue"], [f"f={SUBSTITUTION_PLACEHOLDER}"]):
        return "read_only"
    command = strip_env_assignments(tokens)
    if command:
        command = strip_env_wrapper(command)
    # `2>&1` opens nothing; left in, `2` read as an operand and turned exact
    # argument contracts such as the Spill label helper's into a write.
    if command:
        command = without_fd_duplications(command)
    if not command:
        return "mutating"
    if command[2:] in (["--help"], ["start", "--help"]) and _is_hq_lead_cli(command):
        return "read_only"
    shell_run_index = _shell_run_cli_script_index(command, cwd)
    if shell_run_index is not None and (command[shell_run_index + 1:] in _SHELL_RUN_HELP_ARGS
                                        or command[shell_run_index + 1:shell_run_index + 2] == ["wait"]):
        return "read_only"
    if _lab_worker_follows(command, cwd):
        return "read_only"
    figma_effect = figma_command_effect(command, cwd)
    if figma_effect is not None:
        return figma_effect[0]
    runtime_kind = runtime_control_kind(command)
    if runtime_kind is not None:
        return runtime_kind
    script_kind = read_only_script_kind(command)
    if script_kind is not None:
        return script_kind
    # A project executable may borrow the name of a trusted utility. Resolve
    # absolute installed tools before applying their usual argument contract;
    # relative paths and links into a project retain the mutating verdict.
    if command[0] != Path(command[0]).name:
        if not _trusted_installed_executable(command[0]):
            return "mutating"
        command = [Path(command[0]).name, *command[1:]]
    runner_kind = test_runner_kind(command, cwd)
    if runner_kind is not None:
        return runner_kind
    inspection_kind = inspection_command_kind(command)
    if inspection_kind is not None:
        return inspection_kind
    lookup_kind = lookup_command_kind(command, cwd)
    if lookup_kind is not None:
        return lookup_kind
    executable = Path(command[0]).name
    if project_directory_bootstrap(command):
        return "bootstrap"
    if executable == "curl":
        return "read_only" if curl_read_only(command[1:]) else "mutating"
    if executable == "xargs":
        return "read_only" if xargs_runs_reader(command[1:]) else "mutating"
    if executable in READ_ONLY_COMMANDS:
        if executable == "rg" and any(arg == "--pre" or arg.startswith("--pre=") for arg in command[1:]):
            return "mutating"
        return "read_only"
    plain_kind = plain_reader_kind(executable, command[1:])
    if plain_kind is not None:
        return plain_kind
    if executable == "sed":
        # The file operand is optional: a sed reading stdin at the end of a
        # pipe writes nothing either.
        return sed_kind(command[1:])
    if executable == "find":
        return "mutating" if find_writes(command[1:]) else "read_only"
    if executable == "sort":
        return "mutating" if sort_writes(command[1:]) else "read_only"
    if executable == "git":
        return git_command_kind(command, cwd)
    if executable == "gh":
        return gh_command_kind(command[1:])
    if executable == "adb":
        return adb_command_kind(command[1:])
    if executable == "vibeguard":
        native_kind = _native_classify_builtin_command("vibeguard", command[1:])
        if native_kind in {"read_only", "mutating"}:
            return native_kind
        args = command[1:]
        if args in (["evidence"], ["evidence", "."], ["evidence", "--json"],
                    ["evidence", ".", "--json"]):
            return "read_only"
        writes = any(arg == "--fix" or arg.startswith("--fix=") for arg in args)
        return "read_only" if args and args[0] == "audit" and not writes else "mutating"
    if executable == "npx":
        native_kind = _native_classify_builtin_command("npx", command[1:])
        if native_kind in {"read_only", "mutating"}:
            return native_kind
        args = command[1:]
        while args and args[0] in {"--yes", "-y", "--no-install"}:
            args = args[1:]
        package = r"@taehwandev/vibeguard(?:@[^/\s]+)?"
        writes = any(arg == "--fix" or arg.startswith("--fix=") for arg in args)
        if len(args) > 1 and re.fullmatch(package, args[0]) and args[1] == "audit" and not writes:
            return "read_only"
    return "mutating"


def bash_invocation(payload: dict, cwd: Path) -> tuple[Path, list[str], bool]:
    """Tokenise a command, masking a substitution only when it cannot write.

    A substitution runs a program, so masking it unconditionally said nothing
    about `echo $(rm -rf build)` and called it a read. Refusing to parse on
    sight said nothing about `echo $(date)` either, and that one names no path
    and writes nothing, so it was judged an unlocatable mutation. Classifying
    the substituted command decides which it is: a read-only body is replaced
    by a placeholder and the outer command stays readable, and anything else
    leaves the command unparseable, which is already the strictest verdict.
    """

    command = bash_command(payload)
    guarded = guarded_label_tokens(command)
    if guarded is not None:
        return cwd, guarded, True
    bodies = substitution_bodies(command)
    if not bodies:
        return _tokenise(payload, cwd)
    for body in bodies:
        inner_cwd, tokens, simple = _tokenise({"tool_input": {"command": body}}, cwd)
        if not tokens or bash_command_kind(tokens, simple, inner_cwd) != "read_only":
            return cwd, [], False
    masked = {"tool_input": {"command": mask_substitutions(command)}}
    return _tokenise(masked, cwd)
