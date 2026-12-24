"""Immutable committed-subject preparation for the review hook."""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterator
from itertools import chain
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe


CommandRunner = Callable[[list[str], Path], dict[str, Any]]


def _native_parse(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    return NativeProbe.request("--completion-probe", "review-commit-range-parse", payload)


def _validate_refs(base_ref: str, head_ref: str) -> tuple[str, str]:
    # The caller will use these values as Git arguments before the subject probe.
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
    changed_paths = _subject_paths(str(discovery.get("stdout") or ""), {
        "base_ref": clean_base, "head_ref": clean_head,
        "base_sha": resolved["base"], "head_sha": resolved["head"],
    })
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
    budget = 512 * 1024 - sum(len(p) + 1 for p in changed_paths)
    if budget > 0 and len(sources) <= 256 and NativeProbe.available():
        raw_outputs: list[str] = []
        for out in outputs:
            budget -= len(out) + 1
            if budget <= 0:
                # Stream the rest, including later failures, without repeating Git reads.
                pending = chain(raw_outputs, (out,), outputs)
                return _classify_paths_python(changed_paths, map(_parent_paths, pending))
            raw_outputs.append(out)
        reply = NativeProbe.request("--completion-probe", "review-commit-range-classify", {
            "changed_paths": changed_paths,
            "parent_diff_outputs": raw_outputs,
        })
        rows = map(_parent_paths, raw_outputs)
        if type(reply) is dict and set(reply) == {"authored", "integrated", "integration_only"}:
            authored, integrated = _classify_paths_python(changed_paths, rows)
            if (reply["authored"] == authored and reply["integrated"] == integrated
                    and reply["integration_only"] is (not authored)):
                return reply["authored"], reply["integrated"]
            return authored, integrated
        return _classify_paths(changed_paths, rows)
    return _classify_paths(changed_paths, map(_parent_paths, outputs))


def _parse_merge_sources(stdout: str) -> list[str]:
    sources = list(dict.fromkeys(parent for line in stdout.splitlines() for parent in line.split()[2:]))
    if len(stdout) <= 512 * 1024:
        reply = _native_parse({"mode": "parse-merges", "stdout": stdout})
        if type(reply) is dict and reply == {"sources": sources}:
            return reply["sources"]
    return sources


def _parent_paths(output: str) -> list[str]:
    # Verify against Git itself, not another native parser's selection.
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
        if type(result) is dict and set(result) == {"authored"}:
            indices = result["authored"]
            authored = set(changed_paths)
            for row in rows:
                authored.intersection_update(row)
            if (type(indices) is list and all(type(index) is int for index in indices)
                    and indices == [i for i, path in enumerate(changed_paths) if path in authored]):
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


def _subject_paths(output: str, subject: dict[str, str]) -> list[str]:
    """Bind one native projection to the exact revision pair and ordered Git bytes."""
    if output.endswith("\0") and len(output) <= 512 * 1024:
        reply = _native_parse({"mode": "parse-subject", "subject": subject, "stdout": output})
        if type(reply) is dict and set(reply) == {"subject", "paths"} and reply["subject"] == subject:
            paths = reply["paths"]
            if (type(paths) is list and paths
                    and all(type(path) is str and path and "\0" not in path for path in paths)
                    and "\0".join(paths) + "\0" == output):
                return paths
    return _parent_paths(output)
