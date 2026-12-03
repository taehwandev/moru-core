"""Immutable committed-subject preparation for the review hook."""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterator
from itertools import chain
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe


CommandRunner = Callable[[list[str], Path], dict[str, Any]]


def resolve_commit_range_subject(
    project: Path,
    base_ref: str,
    head_ref: str,
    run_command: CommandRunner,
) -> dict[str, Any]:
    """Resolve one ordered, non-empty commit range to immutable Git objects."""

    resolved: dict[str, str] = {}
    for label, ref in (("base", base_ref.strip()), ("head", head_ref.strip())):
        if not ref or ref.startswith("-"):
            raise ValueError(f"commit-range {label} ref is missing or unsafe")
        result = run_command(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            project,
        )
        sha = str(result.get("stdout") or "").strip()
        if result.get("returncode") != 0 or not _is_git_sha(sha):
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
    changed_paths = _nul_paths(str(discovery.get("stdout") or ""))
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
    sources: list[str] = []
    for line in str(merges.get("stdout") or "").splitlines():
        sources.extend(line.split()[2:])
    return _classify_paths(changed_paths, _parent_differences(
        project, head, list(dict.fromkeys(sources)), run_command
    ))


def _parent_differences(
    project: Path, head: str, sources: list[str], run_command: CommandRunner,
) -> Iterator[list[str]]:
    for source in sources:
        differing = run_command(
            [
                "git",
                "diff",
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
        yield _nul_paths(str(differing.get("stdout") or ""))


def _classify_paths(
    changed_paths: list[str], differences: Iterator[list[str]],
) -> tuple[list[str], list[str]]:
    # Bound the materialized facts conservatively for ensure_ascii JSON.
    budget = 64 * 1024 - sum(len(path) + 1 for path in changed_paths)
    if budget > 0 and NativeProbe.available():
        rows = []
        for row in differences:
            budget -= 1 + sum(len(path) + 1 for path in row)
            if budget <= 0:
                return _classify_paths_python(changed_paths, chain(rows, [row], differences))
            rows.append(row)
        result = NativeProbe.request("--review-packet-probe", "commit-range-paths", {
            "changed_paths": changed_paths, "parent_differences": rows,
        })
        if result is not None and set(result) == {"authored"}:
            indices = result["authored"]
            if (type(indices) is list
                    and all(type(index) is int and 0 <= index < len(changed_paths) for index in indices)
                    and all(a < b for a, b in zip(indices, indices[1:]))):
                selected = set(indices)
                return (
                    [path for index, path in enumerate(changed_paths) if index in selected],
                    [path for index, path in enumerate(changed_paths) if index not in selected],
                )
        differences = iter(rows)
    return _classify_paths_python(changed_paths, differences)


def _classify_paths_python(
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


def _nul_paths(output: str) -> list[str]:
    if "\0" in output:
        return [path for path in output.split("\0") if path]
    return [line.strip() for line in output.splitlines() if line.strip()]
