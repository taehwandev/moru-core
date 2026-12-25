"""Which Git commands reach state every linked worktree shares.

Owner: the reason a Git command deserves one question -- refs, remotes,
tags, config, the object store and the reflog live in the common Git
directory, and a protected branch is named by the caller's policy.
Allowed imports: the standard library and claude_bash_git.
Forbidden imports: claude_pretool_gate and any run-evidence or policy reader;
the caller supplies the protected branch names.
Callers/tests: claude_pretool_gate (which re-exports these names);
tests/test_shared_repository_hazard.py, test_safe_ref_cleanup.py,
test_claude_pretool_gate.py.
Verification: those modules.
"""

from __future__ import annotations

from pathlib import Path

from claude_bash_git import git_subcommand, names_unsafe_git_option
from support.native_probe_transport import NativeProbe


def names_a_protected_branch(words: list[str], protected: frozenset[str] | None) -> bool:
    """Whether this command's targets include a branch the repository protects.

    Fails closed twice over: an unreadable policy (`None`) and a command that
    names no branch at all are both answered "yes". Deleting without saying
    what, or without knowing what is protected, is exactly when a question is
    worth asking.

    A refspec may arrive as `topic`, `:topic` or `heads/topic`; all three name
    the same branch, and matching only the first spelling would let the other
    two through.
    """

    expected = True if (protected is None or not words) else False
    if not expected:
        for word in words:
            candidate = word.split(":")[-1].strip()
            if not candidate:
                continue
            for prefix in ("refs/heads/", "heads/"):
                if candidate.startswith(prefix):
                    candidate = candidate[len(prefix) :]
            if candidate in protected:
                expected = True
                break
    reply = NativeProbe.request("--completion-probe", "codex-pretool-git-hazard", {
        "kind": "protected_branch", "words": list(words),
        "protected": sorted(protected) if protected is not None else None,
    })
    if isinstance(reply, dict) and set(reply) == {"matches"} and reply["matches"] is expected:
        return reply["matches"]
    return expected


def _shared_history_hazard(
    subcommand: str,
    arguments: list[str],
    flags: set[str],
    short_flags: set[str],
    words: list[str],
    first: str,
) -> str:
    """Why this command deserves a question about state every worktree shares.

    The other half of the list asks about this working tree -- a branch
    deleted, a push, a hard reset, a checkout over local edits. These reach
    further: refs, reflogs, objects, remotes and config that every worktree
    on the repository reads. Split for the block limit, along the line the
    list already divides on.
    """

    if subcommand == "tag" and (
        short_flags & {"d", "f"} or flags & {"--delete", "--force"}
    ):
        return "deletes or overwrites a tag every worktree shares"
    update_ref_help = flags in ({"-h"}, {"--help"})
    if subcommand == "update-ref" and arguments and not update_ref_help:
        return "writes a shared ref directly, past the commands that check it"
    if subcommand in {"filter-branch", "filter-repo"}:
        return "rewrites the entire shared history"
    if subcommand == "reflog" and first in {"expire", "delete"}:
        return "removes the reflog, which is how the rest of this list is undone"
    if subcommand == "gc" and "--prune" in flags:
        return "prunes objects the reflog would otherwise recover"
    if subcommand == "prune":
        return "deletes unreachable objects from the shared object store"
    if subcommand == "replace" and flags & {"-d", "--delete"}:
        return "deletes a replacement ref every worktree shares"
    if subcommand == "remote" and first in {"remove", "rm", "set-url"}:
        return "changes a remote every worktree shares"
    if subcommand == "stash" and first in {"drop", "clear"}:
        return "drops stashed work every worktree shares"
    if subcommand == "worktree" and flags & {"-f", "--force"}:
        # Only the forced forms. Git refuses to remove a worktree holding
        # modified or untracked files, and refuses to add one over a path it
        # already registers; the plain forms therefore cannot lose anything,
        # and asking about them put a prompt on the step that closes every
        # task, on top of a check git was already making. `--force` is what
        # overrides both refusals.
        return "forces past git's own refusal to overwrite or drop a worktree"
    if subcommand == "submodule" and first in {"deinit", "foreach", "set-url"}:
        return "removes files, changes shared config, or executes a nested command"
    if subcommand == "config":
        getters = {"--get", "--get-all", "--get-regexp", "--list"}
        if flags & getters:
            return ""
        if flags & {"-f", "--file", "--global", "--system"}:
            return "changes Git configuration outside this repository"
        if "core.hooksPath" in words:
            return "changes the executable hooks path every worktree shares"
    return ""


def _shared_repository_hazard_reference(
    subcommand: str | None, arguments: list[str], global_names: set[str],
    has_unsafe_opt: bool, protected: frozenset[str] | None,
) -> str:
    if subcommand is None:
        return "uses a Git option this gate cannot read, so what it does is unknown"
    if subcommand and global_names & {"-c", "--config-env", "--exec-path"}:
        return "changes configuration or executable lookup for this Git invocation"
    if has_unsafe_opt:
        return "names an option that can write output or execute another program"
    flags = {argument.split("=", 1)[0] for argument in arguments}
    words = [argument for argument in arguments if not argument.startswith("-")]
    first = words[0] if words else ""
    short_flags = {
        letter
        for argument in arguments
        if argument.startswith("-") and not argument.startswith("--")
        for letter in argument[1:]
    }

    if subcommand == "branch":
        forced_long = "--force" in flags and flags & {"--delete", "--move"}
        if short_flags & {"D", "M", "f"} or forced_long:
            if names_a_protected_branch(words, protected):
                return "deletes or overwrites a branch this repository protects"
    if subcommand == "push":
        if "f" in short_flags or flags & {"--force", "--force-with-lease", "--mirror"}:
            return "rewrites or deletes a published branch"
        deleting = "--delete" in flags or "d" in short_flags
        colon_deletes = [word for word in words[1:] if word.startswith(":")]
        if deleting or colon_deletes:
            if names_a_protected_branch(colon_deletes or words[1:], protected):
                return "deletes a published branch this repository protects"
        if any(word.startswith("+") for word in words):
            return "force-pushes: a leading + in a refspec rewrites the remote"
    if subcommand == "reset" and "--hard" in flags:
        return "discards committed work reachable only from here"
    dry_run = short_flags & {"n"} or "--dry-run" in flags
    if subcommand == "clean" and not dry_run:
        return "deletes untracked work from this worktree"
    if subcommand == "restore":
        staged_only = "--staged" in flags and "--worktree" not in flags
        if not staged_only:
            return "discards uncommitted work from this worktree"
    if subcommand == "checkout":
        if short_flags & {"B", "f"} or flags & {"--force"} or "--" in arguments:
            return "discards work or overwrites a branch"
    if subcommand == "switch":
        force_flags = {"--discard-changes", "--force", "--force-create"}
        if short_flags & {"C", "f"} or flags & force_flags:
            return "discards work or overwrites a branch"
    return _shared_history_hazard(
        subcommand, arguments, flags, short_flags, words, first
    )


def shared_repository_hazard(
    tokens: list[str], protected: frozenset[str] | None = None
) -> str:
    """Why this Git command deserves one question, or "" for the ordinary kind."""

    if not tokens or Path(tokens[0]).name != "git":
        return ""
    subcommand, arguments = git_subcommand(tokens)
    global_names = (
        {token.split("=", 1)[0] for token in tokens[1 : len(tokens) - len(arguments) - 1]}
        if subcommand else set()
    )
    has_unsafe_opt = any(names_unsafe_git_option(argument) for argument in arguments)
    expected = _shared_repository_hazard_reference(
        subcommand, arguments, global_names, has_unsafe_opt, protected,
    )
    reply = NativeProbe.request("--completion-probe", "codex-pretool-git-hazard", {
        "kind": "hazard", "subcommand": subcommand, "global_names": sorted(global_names),
        "has_unsafe_opt": has_unsafe_opt, "arguments": arguments,
        "protected": sorted(protected) if protected is not None else None,
    })
    if isinstance(reply, dict) and set(reply) == {"reason"} and reply["reason"] == expected:
        return reply["reason"]
    return expected


def discards_only_worktree_files(tokens: list[str]) -> bool:
    """Whether this hazard only rewrites files of the checkout it runs in."""

    if not tokens or Path(tokens[0]).name != "git":
        return False
    subcommand, arguments = git_subcommand(tokens)
    has_unsafe_opt = any(names_unsafe_git_option(argument) for argument in arguments)
    prefix_len = len(tokens) - len(arguments)
    expected = (
        False if (subcommand not in {"checkout", "restore"} or prefix_len != 2 or has_unsafe_opt)
        else True if subcommand == "restore"
        else False if ("--" not in arguments or arguments[-1] == "--")
        else not any(argument.startswith("-") for argument in arguments[: arguments.index("--")])
    )
    reply = NativeProbe.request("--completion-probe", "codex-pretool-git-hazard", {
        "kind": "worktree_only_discard", "subcommand": subcommand,
        "token_minus_arg_len": prefix_len, "has_unsafe_opt": has_unsafe_opt, "arguments": arguments,
    })
    if isinstance(reply, dict) and set(reply) == {"worktree_only"} and reply["worktree_only"] is expected:
        return reply["worktree_only"]
    return expected
