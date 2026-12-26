"""Immutable committed-subject preparation for the review hook."""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any


CommandRunner = Callable[[list[str], Path], dict[str, Any]]


def _validate_refs(base_ref: str, head_ref: str) -> tuple[str, str]:
    # The caller will use these values as Git arguments during discovery.
    cleaned = []
    for label, ref in (("base", base_ref.strip()), ("head", head_ref.strip())):
        if not ref or ref.startswith("-"):
            raise ValueError(f"commit-range {label} ref is missing or unsafe")
        cleaned.append(ref)
    return cleaned[0], cleaned[1]


def resolve_commit_range_subject(
    project: Path,
    base_ref: str,
    head_ref: str,
    run_command: CommandRunner,
) -> dict[str, Any]:
    """Resolve one ordered, non-empty commit range to immutable Git objects."""

    clean_base, clean_head = _validate_refs(base_ref, head_ref)
    resolved: dict[str, str] = {}
    for label, ref in (("base", clean_base), ("head", clean_head)):
        result = run_command(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            project,
        )
        sha = str(result.get("stdout") or "").strip()
        if int(result.get("returncode") or 0) != 0 or not _is_git_sha(sha):
            raise ValueError(f"commit-range {label} ref does not resolve to a commit")
        resolved[label] = sha

    ancestor = run_command(
        ["git", "merge-base", "--is-ancestor", resolved["base"], resolved["head"]],
        project,
    )
    if ancestor.get("returncode") != 0:
        raise ValueError("commit-range base must be an ancestor of head")

    discovery = run_command(
        [
            "git",
            "diff",
            "--name-only",
            "-z",
            "--diff-filter=ACDMRTUXB",
            resolved["base"],
            resolved["head"],
            "--",
        ],
        project,
    )
    if discovery.get("returncode") != 0:
        raise ValueError("commit-range changed path discovery failed")
    changed_paths = _parent_paths(str(discovery.get("stdout") or ""))
    if not changed_paths:
        raise ValueError("commit-range has no changed paths")
    authored, integrated = split_integrated_paths(
        project, resolved["base"], resolved["head"], changed_paths, run_command
    )
    return {
        "kind": "commit-range",
        "base_sha": resolved["base"],
        "head_sha": resolved["head"],
        "changed_paths": authored,
        "integrated_paths": integrated,
        # A range that only merged another line authored nothing. It is still a
        # subject the review can attest, bound to these exact commits, rather
        # than one it refuses: refusing left the merge unpublishable.
        "integration_only": not authored,
        "path_discovery": discovery,
    }


def split_integrated_paths(
    project: Path,
    base: str,
    head: str,
    changed_paths: list[str],
    run_command: CommandRunner,
) -> tuple[list[str], list[str]]:
    """Separate what this range authored from what a merge only brought in.

    Merging another line, such as develop into a feature branch, lands every
    path that line changed inside `base..head`, and none of it was written
    here. Reviewing it as this run's change flags code the branch never
    touched. A path counts as integrated when its content at head is what a
    merge's non-first parent holds; a path edited after the merge, or resolved
    differently from that parent, still differs and stays under review.
    """

    merges = run_command(
        ["git", "rev-list", "--merges", "--parents", f"{base}..{head}"], project
    )
    if merges.get("returncode") != 0:
        raise ValueError("commit-range merge discovery failed")
    merges_stdout = str(merges.get("stdout") or "")
    if not merges_stdout.strip():
        return list(changed_paths), []
    # The initial base-to-head discovery already proves every changed path
    # differs from base. Repeating that comparison cannot remove any path.
    sources = [source for source in _parse_merge_sources(merges_stdout) if source != base]
    if not sources:
        return list(changed_paths), []
    outputs = _parent_differences(project, head, sources, run_command)
    return _classify_paths(changed_paths, map(_parent_paths, outputs))


def _parse_merge_sources(stdout: str) -> list[str]:
    sources = list(dict.fromkeys(parent for line in stdout.splitlines() for parent in line.split()[2:]))
    return sources


def _parent_paths(output: str) -> list[str]:
    if "\0" in output:
        return [path for path in output.split("\0") if path]
    return [line.strip() for line in output.splitlines() if line.strip()]


def _parent_differences(
    project: Path, head: str, sources: list[str], run_command: CommandRunner,
) -> Iterator[str]:
    for source in sources:
        differing = run_command(
            [
                "git",
                "diff",
                "--no-renames",
                "--name-only",
                "-z",
                "--diff-filter=ACDMRTUXB",
                source,
                head,
                "--",
            ],
            project,
        )
        if differing.get("returncode") != 0:
            raise ValueError("commit-range integrated path discovery failed")
        yield str(differing.get("stdout") or "")


def _classify_paths(
    changed_paths: list[str], differences: Iterator[list[str]],
) -> tuple[list[str], list[str]]:
    authored = set(changed_paths)
    for row in differences:
        authored.intersection_update(row)
    return (
        [path for path in changed_paths if path in authored],
        [path for path in changed_paths if path not in authored],
    )


def create_commit_snapshot(
    project: Path,
    head_sha: str,
    run_command: CommandRunner,
) -> tuple[tempfile.TemporaryDirectory[str], Path, dict[str, Any]]:
    """Materialize the exact reviewed tree in an isolated local clone."""

    temporary = tempfile.TemporaryDirectory(prefix="moru-agent-review-")
    source_root = Path(temporary.name) / "tree"
    clone = run_command(
        [
            "git",
            "clone",
            "--quiet",
            "--no-checkout",
            "--shared",
            "--",
            str(project.resolve()),
            str(source_root),
        ],
        project,
    )
    if clone.get("returncode") != 0:
        temporary.cleanup()
        raise RuntimeError("local Git clone could not materialize the reviewed repository")
    checkout = run_command(
        ["git", "-C", str(source_root), "checkout", "--quiet", "--detach", head_sha],
        project,
    )
    verified = run_command(
        ["git", "-C", str(source_root), "rev-parse", "--verify", "HEAD^{commit}"],
        project,
    )
    if (
        checkout.get("returncode") != 0
        or verified.get("returncode") != 0
        or str(verified.get("stdout") or "").strip() != head_sha
    ):
        temporary.cleanup()
        raise RuntimeError("local Git clone could not check out the reviewed head commit")
    return temporary, source_root, {
        "commands": [clone.get("command"), checkout.get("command"), verified.get("command")],
        "returncode": 0,
        "head_sha": head_sha,
        "source": "isolated local Git clone",
    }


def _is_git_sha(value: str) -> bool:
    return len(value) in {40, 64} and all(
        character in "0123456789abcdef" for character in value
    )
