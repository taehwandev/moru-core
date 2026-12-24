"""Refine the legacy shell classifier without treating uncertainty as a write.

Owner: effect diagnostics at the shared pretool boundary.
Allowed imports: standard library and existing shell/HTTP/Git parsers.
Forbidden: execution, credentials, run state.
Callers/tests: claude_pretool_gate; test_claude_command_effect.
Verification: classification and gate tests; no result grants permissions.
"""

from pathlib import Path
import re

from claude_bash_http import curl_effect
from claude_bash_git import git_subcommand
from claude_git_artifact import git_diff_artifact_output, git_index_patch
from claude_bash_syntax import command_segments, shell_keyword_command

INTERPRETER_REASON = "interpreter or script effects are not declared by a supported command contract"
# Programs whose effect is whatever project code they are handed: an
# interpreter, a package-manager script runner, or a script run by path.
INTERPRETERS = frozenset({"python", "python3", "node", "bash", "sh", "zsh", "ruby", "perl", "deno", "bun"})
PACKAGE_RUNNERS = frozenset({"npm", "npx", "pnpm", "yarn"})
PROJECT_CODE_REMEDY = (
    " This command runs project code (an interpreter, a package script or a project script), "
    "and Moru cannot verify its effect from the command text, so every variant of it gets "
    "this same answer: do not retry reworded or split variants. Either run the workflow start "
    "hook once for this project and then run it unchanged, or inspect with a read-only form "
    "such as rg, sed -n, cat, git show, node --check or python3 -I -m json.tool."
)


GH_PR_MERGE_SWITCHES = frozenset({
    "--merge", "-m", "--squash", "-s", "--rebase", "-r", "--delete-branch", "-d", "--auto",
})
GH_PR_MERGE_VALUED = frozenset({"--subject", "-t", "--body", "-b", "--repo", "-R"})
GH_PR_MERGE_REASON = (
    "gh pr merge option outside the admitted merge contract (one pull-request selector, "
    "--merge/--squash/--rebase, --delete-branch, --auto, --subject, --body, --repo); "
    "--admin and every other option stay unadmitted"
)


def github_pr_merge(tokens: list[str]) -> str:
    """`admitted`, `unadmitted`, or "" when this is not `gh pr merge` at all.

    Merging publishes the reviewed branch the same way the push and the pull
    request did, so the admitted spelling shares their external_write contract.
    `--admin` bypasses branch protection and an unmodelled option may change
    what merges, so both are recognized as a merge but never admitted.
    """
    if len(tokens) < 3 or Path(tokens[0]).name != "gh" or tokens[1:3] != ["pr", "merge"]:
        return ""
    selectors = 0
    index = 3
    while index < len(tokens):
        word = tokens[index]
        flag, equal, _value = word.partition("=")
        if word in GH_PR_MERGE_SWITCHES:
            pass
        elif flag in GH_PR_MERGE_VALUED:
            if not equal:
                index += 1
                if index >= len(tokens):
                    return "unadmitted"
        elif word.startswith("-"):
            return "unadmitted"
        else:
            selectors += 1
        index += 1
    return "admitted" if selectors <= 1 else "unadmitted"


def github_repo_rename(tokens: list[str]) -> bool:
    """Recognize one explicit repository rename without implicit target lookup."""
    if len(tokens) < 6 or Path(tokens[0]).name != "gh" or tokens[1:3] != ["repo", "rename"]:
        return False
    new_name = tokens[3]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", new_name):
        return False
    arguments = tokens[4:]
    return (
        len(arguments) == 3
        and arguments[0] in {"--repo", "-R"}
        and bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", arguments[1]))
        and arguments[2] in {"--yes", "-y"}
    )


def _github_release_publish(tokens: list[str]) -> bool:
    """Model explicit draft publication, never arbitrary editing or approval."""
    if (len(tokens) < 5 or tokens[1:3] != ["release", "edit"]
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", tokens[3])):
        return False
    repository = None
    publish = latest = False
    index = 4
    while index < len(tokens):
        word = tokens[index]
        flag, equal, value = word.partition("=")
        if flag in {"--repo", "-R"}:
            if not equal:
                index += 1
                if index >= len(tokens):
                    return False
                value = tokens[index]
            if (repository is not None or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value)
                    or any(part in {".", ".."} for part in value.split("/"))):
                return False
            repository = value
        elif word == "--draft=false" and not publish:
            publish = True
        elif word in {"--latest", "--latest=true"} and not latest:
            latest = True
        else:
            return False
        index += 1
    return repository is not None and publish


def github_publication(tokens: list[str]) -> bool:
    """One action contract for pre-finish holds and post-finish admission.

    This describes effects, never user intent or approval. Unknown API targets,
    deletion, unadmitted merge options and credential operations are not
    publication continuations.
    """
    if not tokens or Path(tokens[0]).name != "gh":
        return False
    if tuple(tokens[1:3]) in {("pr", "create"), ("release", "create"),
                              ("release", "upload")}:
        return True
    if _github_release_publish(tokens):
        return True
    if tokens[1:3] == ["pr", "merge"]:
        return github_pr_merge(tokens) == "admitted"
    if tokens[1:3] == ["repo", "rename"]:
        return github_repo_rename(tokens)
    if tokens[1:2] != ["api"]:
        return False
    endpoint = None
    method = None
    body = False
    valued = {"-X", "--method", "-f", "--raw-field", "-F", "--field",
              "--input", "--jq", "-q", "--template", "-t"}
    switches = {"--silent", "--include", "-i", "--verbose"}
    index = 2
    while index < len(tokens):
        word = tokens[index]
        flag, equal, value = word.partition("=")
        if flag in valued:
            if not equal:
                index += 1
                if index >= len(tokens):
                    return False
                value = tokens[index]
            if not value:
                return False
            if flag in {"-X", "--method"}:
                if method is not None:
                    return False
                method = value
            elif flag in {"-f", "--raw-field", "-F", "--field", "--input"}:
                body = True
        elif word in switches:
            pass
        elif word.startswith("-") or endpoint is not None:
            return False
        else:
            endpoint = word
        index += 1
    if (method or ("POST" if body else "GET")) != "POST":
        return False
    return bool(re.fullmatch(
        r"/?repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/"
        r"(?:releases|actions/runs/[0-9]+/(?:pending_deployments|rerun|rerun-failed-jobs))",
        endpoint or "",
    ))


def vercel_deployment(tokens: list[str]) -> bool:
    """Recognize only deployments of the current Vercel project."""
    return bool(tokens) and Path(tokens[0]).name == "vercel" and tokens[1:] in (
        ["deploy"], ["deploy", "--prod"], ["--prod"])


def apple_notarization(tokens: list[str]) -> bool:
    """Recognize one notarytool upload with a stored profile, never raw credentials or store uploads."""
    if not tokens or Path(tokens[0]).name != "xcrun" or tokens[1:3] != ["notarytool", "submit"]:
        return False
    arguments = tokens[3:-1] if tokens[-1] == "--wait" else tokens[3:]
    return (len(arguments) == 3 and arguments[1] == "--keychain-profile"
            and not arguments[0].startswith("-") and Path(arguments[0]).suffix in {".dmg", ".pkg", ".zip"}
            and bool(arguments[2]) and not arguments[2].startswith("-"))


def adb_install(tokens: list[str]) -> bool:
    """Recognize one APK install, not arbitrary ADB shell or device commands."""
    if not tokens or Path(tokens[0]).name != "adb":
        return False
    arguments = tokens[1:]
    if arguments[:1] == ["-s"]:
        if len(arguments) < 3 or not arguments[1] or arguments[1].startswith("-"):
            return False
        arguments = arguments[2:]
    if arguments[:1] != ["install"]:
        return False
    arguments = arguments[1:]
    while arguments and arguments[0] in {"-r", "-d", "-t"}:
        arguments = arguments[1:]
    return len(arguments) == 1 and bool(arguments[0]) and not arguments[0].startswith("-")


def command_effect(tokens: list[str], simple: bool, legacy_kind: str) -> tuple[str, str]:
    """Return an effect and content-free explanation; keep control kinds intact.

    The legacy API remains conservative for integrations that only understand
    read_only/mutating. Only the gate consumes this explicit unknown state.
    Never echo operands: headers, URLs and shell arguments can contain secrets.
    """
    if legacy_kind != "mutating":
        return legacy_kind, ""
    if any(token in {">", ">>", ">|", "&>", "&>>"} for token in tokens):
        return "mutating", "shell output redirection"
    if not simple and tokens:
        from claude_bash_readonly import simple_command_kind

        segments = command_segments(tokens)
        if segments:
            effects = [command_effect(part, True, simple_command_kind(part))
                       for segment in segments if (part := shell_keyword_command(segment))]
            for kind in ("mutating", "unknown"):
                for effect in effects:
                    if effect[0] == kind:
                        return effect
    if not simple or not tokens:
        return "unknown", "shell composition or executable substitution could not be verified"
    from claude_bash_readonly import strip_env_assignments, strip_env_wrapper

    command = strip_env_assignments(tokens)
    if command:
        command = strip_env_wrapper(command)
    if not command:
        return "unknown", "environment wrapper could not be verified"
    tokens = command
    executable = Path(tokens[0]).name
    if github_publication(tokens):
        return "mutating", "GitHub publication command"
    if vercel_deployment(tokens):
        return "mutating", "Vercel deployment command"
    if github_pr_merge(tokens):
        return "unknown", GH_PR_MERGE_REASON
    if adb_install(tokens):
        return "mutating", "Android application installation"
    if executable == "ditto":
        from claude_archive_paths import archive_operands

        if archive_operands(tokens) is not None:
            return "mutating", "local backup destination write"
    if executable in {"rm", "mv", "cp", "touch", "mkdir", "rmdir", "tee", "install", "chmod", "chown",
                      "ln", "mktemp", "tar"}:
        return "mutating", "filesystem-changing command"
    if executable in {"kill", "pkill", "killall"}:
        return "mutating", "process-signalling command"
    if executable == "curl":
        return curl_effect(tokens[1:])
    if executable == "git":
        if git_diff_artifact_output(tokens) is not None:
            return "mutating", "Git diff artifact write"
        subcommand, _ = git_subcommand(tokens)
        # Listing forms already returned above. Recognizing a mutation only
        # selects the existing authority checks; it does not approve execution.
        if git_index_patch(tokens):
            return "mutating", "Git index patch application"
        if subcommand in {"add", "commit", "push", "merge", "rebase", "reset", "restore", "cherry-pick", "revert", "rm", "mv", "clean", "switch", "checkout", "branch", "stash", "reflog"}:
            return "mutating", "Git state-changing command"
    if (executable in INTERPRETERS or re.fullmatch(r"python\d+(?:\.\d+)*", executable)
            or executable in PACKAGE_RUNNERS
            or ("/" in tokens[0] and not tokens[0].startswith(("/", "~")))):
        return "unknown", INTERPRETER_REASON
    return "unknown", "command or options have no verified effect contract"


def unknown_recovery(reason: str, *, after_finish: bool = False) -> str:
    """Explain an unknown effect; `after_finish` names the finished-run remedy.

    Only a session whose run already finished can be continuing a publication
    that finish admitted, so only that denial may say to continue without
    another start. Every other unknown effect still needs its writable route.
    """
    # A project script that publishes (a pull-request helper, say) is exactly
    # this case, and its fix is a declaration, not another workflow run.
    declaration = (
        ("" if after_finish else PROJECT_CODE_REMEDY)
        + " If this is a project script that publishes, such as one that creates a pull "
        "request, the project can declare its argv prefix under publication_commands in "
        ".agents/shared/worktree-policy.json so a finished run admits it."
        if reason == INTERPRETER_REASON else ""
    )
    finished = (
        "If this session already finished the same authorized publication, correct the "
        "declared command form and continue without another workflow start. Otherwise "
        if after_finish else ""
    )
    route = "enter its scoped writable route once" if after_finish else "Enter its scoped writable route once"
    return (
        f"Moru command effect: unknown. Boundary: {reason}. "
        "This is not proof it changes data. For a lookup, use a supported read-only form or split the unsupported wrapper "
        "into independently verifiable reads; do not request write authority just to run a lookup. "
        f"Do not repeat the unchanged command. {finished}{route}; no "
        "duplicate user approval is needed. "
        "Worktree and native permission boundaries still apply." + declaration
    )
