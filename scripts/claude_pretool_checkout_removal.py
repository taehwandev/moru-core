"""Refuse a command that deletes a checkout still holding work or an open run.

Owner: which checkouts a shell command removes outright -- `git worktree
remove` (forced or not) and a recursive `rm` of a checkout or of the folder
holding checkouts -- the refusal when one of them still holds work, and exact
admission of a clean, settled linked worktree already merged into main.
Allowed imports: the standard library, claude_bash_git, claude_scratch_checkout,
agent_repository_checkouts and agent_checkout_judgment.
Forbidden imports: claude_pretool_gate and any run-evidence or policy reader.
Callers/tests: claude_pretool_gate._decide; tests/test_claude_pretool_checkout_removal.py.
Verification: that test module and tests/test_safe_ref_cleanup.py.

A task worktree was deleted while a worker ran its tests in it: modified
files, an untracked test and a running Moru run went with it. Its branch had
no commits of its own, so it sat at an ancestor of main and every "merged"
check said it could go. `git worktree remove` refuses a dirty checkout, but
`--force` and `rm -rf` do not, and a Moru run lives in an ignored directory
that git never counts. The gate answered a forced removal by deferring to the
runtime's own permission flow, which cannot see either. This module looks.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from agent_checkout_usage import checkout_busy
from agent_repository_checkouts import checkout_removal_hazard, hq_checkout_removal_hazard
from agent_checkout_judgment import (
    default_integration_ref,
    integration_evidence,
    is_ancestor,
    protected_branch,
    retirement_allowed,
    verified_named_checkout,
)
from claude_bash_git import git_subcommand
from claude_scratch_checkout import throwaway_checkout

_SEPARATORS = frozenset({";", "&", "&&", "|", "||"})
# A folder holding checkouts is scanned one level deep, bounded so that an
# `rm -rf` of a large tree costs a directory listing, not a walk.
_MAX_CHILDREN = 256


def checkout_removal_denial(tokens: list[str], cwd: Path, *, session: dict | None = None,
                           run_cwd: Path | None = None) -> str:
    """The refusal for this command, or "" when it removes no checkout at risk."""

    here = cwd
    run_cwd = cwd if run_cwd is None else run_cwd
    doomed = _deleted_branches(tokens)
    for segment in _segments(tokens):
        if segment[0] == "cd" and len(segment) == 2:
            here = _absolute(segment[1], here)
            continue
        if reason := _branch_discard_denial(segment, here, session, run_cwd, doomed):
            return reason
        for target in _removed_paths(segment, here):
            for checkout in _checkouts_at(target):
                busy = checkout_busy(checkout)
                if (not busy and segment[0] == 'git' and not throwaway_checkout(checkout)
                        and _merged_into_main(checkout, session=session, run_cwd=run_cwd) is True):
                    continue
                # A temp checkout of a project kept elsewhere is disposable by
                # design, so its files are scratch; an open run in it is not.
                hazard = checkout_removal_hazard(
                    checkout, count_changes=not throwaway_checkout(checkout)
                )
                if hazard:
                    return (
                        f"This command deletes the checkout {checkout}, but {hazard}. "
                        "Deleting it loses that work, and a merged-looking branch does "
                        "not mean the checkout is finished: commit or discard the changes "
                        "and finish or cancel the run there first, or leave it in place."
                    )
                # Refused either way. Name the work above first: it says what to do.
                if busy:
                    return f"Checkout {checkout} is in use or process inspection is unavailable."
                if Path(segment[0]).name == "git" and not throwaway_checkout(checkout):
                    merged, specific_reason = _checkout_merge_status(
                        checkout, session=session, run_cwd=run_cwd
                    )
                    if merged is not True:
                        if specific_reason:
                            return specific_reason
                        return (
                            f"This command deletes the checkout {checkout}, but its HEAD is "
                            "not merged into the default integration branch. Merge its "
                            "work first or leave the checkout in place."
                        )
    return ""


def _deleted_branches(tokens: list[str]) -> frozenset[str]:
    """Branches this command deletes anywhere; none of them may carry another."""
    names: set[str] = set()
    for segment in _segments(tokens):
        if Path(segment[0]).name != "git":
            continue
        subcommand, arguments = git_subcommand(segment)
        words = _operands(arguments)
        flags = {arg for arg in arguments if arg.startswith("-")}
        if subcommand == "branch" and ("--delete" in flags or any(
                not f.startswith("--") and set(f[1:]) & {"d", "D"} for f in flags)):
            names.update(words)
        elif subcommand == "push":
            deleting = bool(flags & {"--delete", "-d"})
            names.update(w.lstrip(":") for w in words[1:] if deleting or w.startswith(":"))
        elif subcommand == "update-ref" and "-d" in flags:
            names.update(words[:1])
    return frozenset(name.removeprefix("refs/heads/") for name in names)


def _branch_discard_denial(segment: list[str], cwd: Path, session: dict | None, run_cwd: Path,
                           doomed: frozenset[str] = frozenset()) -> str:
    if Path(segment[0]).name != "git":
        return ""
    subcommand, arguments = git_subcommand(segment)
    if subcommand != "branch":
        return ""
    flags = {arg for arg in arguments if arg.startswith("-")}
    short = {letter for arg in flags if not arg.startswith("--") for letter in arg[1:]}
    if not ({"d", "D"} & short or "--delete" in flags) or {"r", "--remotes"} & (short | flags):
        return ""
    forced = "D" in short or "f" in short or "--force" in flags
    root = _git_cwd(segment, arguments, cwd)
    common = _git_output(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    if not common:
        return ""
    main = Path(common).parent
    base = default_integration_ref(main)
    for branch in _operands(arguments):
        if protected_branch(main, branch, base):
            return f"Branch {branch} is protected from deletion."
        release = branch.startswith("release/")
        if not forced and not release:
            continue
        tip = _git_output(main, ["rev-parse", "--verify", "refs/heads/" + branch])
        if release and (forced or not tip or not base or not retirement_allowed(main, tip, base, branch=branch)):
            return f"Branch {branch} requires non-forced deletion and verified local-only integration."

        if tip and (not base or not retirement_allowed(
                main, tip, base, branch=branch, session=session, run_cwd=run_cwd,
                branch_delete=True, excluded=doomed)):
            return f"Branch {branch} has unmerged work and no current named destructive approval."
    return ""


def merged_worktree_removal(tokens: list[str], cwd: Path, *, session: dict | None = None,
                            run_cwd: Path | None = None) -> bool:
    """Admit exact removal of a clean, settled, merged or approved linked checkout.

    `--force` alone proves nothing. Resolve the actual repository, require its
    main checkout as the command target, and fail closed on unavailable reads.
    Shell chains, redirects, config overrides and unknown flags keep their
    ordinary workflow verdict.
    """

    if not tokens or tokens[0] != "git":
        return False
    index = 1
    here = cwd
    while index + 1 < len(tokens) and tokens[index] == "-C":
        here = _absolute(tokens[index + 1], here)
        index += 2
    if tokens[index:index + 2] != ["worktree", "remove"]:
        return False
    arguments = tokens[index + 2:]
    if "--" in arguments:
        split = arguments.index("--")
        options, operands = arguments[:split], arguments[split + 1:]
    else:
        options = [arg for arg in arguments if arg.startswith("-")]
        operands = [arg for arg in arguments if not arg.startswith("-")]
    if set(options) - {"-f", "--force"} or len(operands) != 1:
        return False
    target = _absolute(operands[0], here)
    # Permit leading parent steps to a sibling, never aliases inside the target path.
    path = Path(operands[0])
    parent = here
    while path.parts[:1] == ("..",):
        parent = parent.parent
        path = Path(*path.parts[1:])
    common_args = ["rev-parse", "--path-format=absolute", "--git-common-dir"]
    common = _git_output(here, common_args)
    actor = _git_output(run_cwd or cwd, common_args)
    if ".." in path.parts or parent / path != target or (actor and actor != common):
        return False
    top = _git_output(here, ["rev-parse", "--show-toplevel"])
    if common is None or top is None or Path(common).parent != Path(top):
        return False
    registered = _git_output(here, ["worktree", "list", "--porcelain", "-z"])
    if registered is None or f"worktree {target}" not in registered.split("\0"):
        return False
    return not checkout_busy(target) and _merged_into_main(target, session=session or {},
                             run_cwd=cwd if run_cwd is None else run_cwd) is True


def _git_output(checkout: Path, arguments: list[str]) -> str | None:
    try:
        result = subprocess.run(["git", "-C", str(checkout), *arguments],
                                capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _local_default_integrated(main: Path, head: str, base: str, branch: str) -> bool:
    """Accept integration into the local default branch when it is fast-forward ahead of origin."""
    if not base.startswith("refs/remotes/origin/") or branch.startswith("release/"):
        return False
    if branch and protected_branch(main, branch, base):
        return False
    local_base = base.replace("refs/remotes/origin/", "refs/heads/", 1)
    return is_ancestor(main, base, local_base) and bool(integration_evidence(main, head, local_base))


def _merged_into_main(checkout: Path, *, session: dict | None, run_cwd: Path) -> bool | None:
    """Check a linked checkout against the default integration branch."""
    merged, _ = _checkout_merge_status(checkout, session=session, run_cwd=run_cwd)
    return merged


def _checkout_merge_status(
    checkout: Path, *, session: dict | None, run_cwd: Path
) -> tuple[bool | None, str]:
    """Check a linked checkout against the default integration branch with specific denial text."""

    if not (checkout / ".git").is_file():
        return None, ""
    if hq_checkout_removal_hazard(checkout):
        return False, ""
    common = _git_output(checkout, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    head = _git_output(checkout, ["rev-parse", "--verify", "HEAD"])
    if not common or not head:
        return None, ""
    main = Path(common).parent
    base = default_integration_ref(main)
    if not base:
        return None, ""
    branch = _git_output(checkout, ["symbolic-ref", "--short", "HEAD"]) or ""
    listing = _git_output(main, ["worktree", "list", "--porcelain", "-z"])
    if listing is None or any(block.startswith(f"worktree {checkout}\0") and
                              any(field.startswith(("locked", "prunable")) for field in block.split("\0"))
                              for block in listing.split("\0\0")):
        return False, ""
    status = _git_output(checkout, ["status", "--porcelain=v1", "--untracked-files=normal"])
    if status is None:
        return False, ""
    if status == "" and not checkout_removal_hazard(checkout):
        if branch and not branch.startswith("release/"):
            from agent_linked_checkout import registered_task, require_owned, require_quiet
            try:
                if registered_task(main, checkout) != (branch, head):
                    return False, ""
                # Without any remote no other account can own the branch.
                # The cleanup route and the leader still demand a proven owner.
                if _git_output(main, ["remote"]) != "":
                    try:
                        require_owned(main, branch)
                    except ValueError as exc:
                        return (
                            False,
                            f"This command deletes the checkout {checkout}, but branch {branch} "
                            f"ownership could not be verified ({exc}).",
                        )
                require_quiet(checkout)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return False, ""
        if retirement_allowed(main, head, base, branch=branch, session=session, run_cwd=run_cwd):
            return True, ""
        if _local_default_integrated(main, head, base, branch):
            return True, ""
        return False, ""
    return verified_named_checkout(main, checkout, head, base, branch, session, run_cwd), ""


def worktree_removal_targets(tokens: list[str], cwd: Path) -> list[Path]:
    """The checkouts `git worktree remove` deletes in this command.

    `checkout_removal_denial` has already judged whether deleting them loses
    work, and Git removes only worktrees of the repository it runs in, so a
    removed checkout is not a project the command writes into. Governing it as
    one demanded a run there, and that open run then made the removal refuse.
    """

    here = cwd
    removed: list[Path] = []
    for segment in _segments(tokens):
        if segment[0] == "cd" and len(segment) == 2:
            here = _absolute(segment[1], here)
            continue
        # Only the real Git: a disguised `./git` may do anything, so it keeps its verdict.
        if segment[0] != "git":
            continue
        removed.extend(
            target for target in _removed_paths(segment, here)
            if _is_real_directory(target) and _has_git_marker(target)
        )
    return removed


def _segments(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    return [segment for segment in segments if segment]


def _removed_paths(segment: list[str], cwd: Path) -> list[Path]:
    name = Path(segment[0]).name
    if name == "rm":
        arguments = segment[1:]
        options = [a for a in arguments if a.startswith("-") and a != "-"]
        recursive = "--recursive" in options or any(
            not option.startswith("--") and set(option[1:]) & {"r", "R"} for option in options
        )
        if not recursive:
            return []
        operands = _operands(arguments)
        return [_absolute(operand, cwd) for operand in operands]
    if name != "git":
        return []
    subcommand, arguments = git_subcommand(segment)
    if subcommand != "worktree" or not arguments or arguments[0] != "remove":
        return []
    return [_absolute(operand, _git_cwd(segment, arguments, cwd)) for operand in _operands(arguments[1:])]


def _operands(arguments: list[str]) -> list[str]:
    if "--" in arguments:
        split = arguments.index("--")
        return [a for a in arguments[:split] if not a.startswith("-")] + arguments[split + 1:]
    return [a for a in arguments if not a.startswith("-")]


def _git_cwd(segment: list[str], arguments: list[str], cwd: Path) -> Path:
    """Apply Git's global `-C` options, each relative to the one before."""

    here = cwd
    globals_end = len(segment) - len(arguments) - 1
    index = 1
    while index < globals_end:
        token = segment[index]
        if token == "-C" and index + 1 < globals_end:
            here = _absolute(segment[index + 1], here)
            index += 2
            continue
        if token.startswith("-C="):
            here = _absolute(token.split("=", 1)[1], here)
        index += 1
    return here


def _absolute(raw: str, cwd: Path) -> Path:
    # The parent is resolved and the last component kept, so `rm -rf link`
    # is read as removing the link, which is all it removes.
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = cwd / path
    if path.name in {"", ".", ".."}:
        try:
            return path.resolve()
        except OSError:
            return path
    try:
        return path.parent.resolve() / path.name
    except OSError:
        return path


def _checkouts_at(target: Path) -> list[Path]:
    """``target`` if it is a checkout, else the checkouts directly inside it."""

    if not _is_real_directory(target):
        return []
    if _has_git_marker(target):
        return [target]
    try:
        children = sorted(target.iterdir())[:_MAX_CHILDREN]
    except OSError:
        return []
    return [child for child in children if _is_real_directory(child) and _has_git_marker(child)]


def _is_real_directory(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def _has_git_marker(path: Path) -> bool:
    try:
        return (path / ".git").exists()
    except OSError:
        return False
