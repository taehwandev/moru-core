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
    reply = _native_parse({"mode": "validate-refs", "base_ref": base_ref, "head_ref": head_ref})
    if type(reply) is dict:
        if (
            set(reply) == {"ok", "error"}
            and reply["ok"] is False
            and isinstance(reply["error"], str)
            and reply["error"].startswith("commit-range ")
        ):
            raise ValueError(reply["error"])
        if (
            set(reply) == {"ok", "base_ref", "head_ref"}
            and reply["ok"] is True
            and isinstance(reply["base_ref"], str)
            and isinstance(reply["head_ref"], str)
            and reply["base_ref"] and not reply["base_ref"].startswith("-")
            and reply["head_ref"] and not reply["head_ref"].startswith("-")
        ):
            return reply["base_ref"], reply["head_ref"]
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
    raw_shas: dict[str, tuple[int, str]] = {}
    for label, ref in (("base", clean_base), ("head", clean_head)):
        result = run_command(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            project,
        )
        raw_shas[label] = (int(result.get("returncode") or 0), str(result.get("stdout") or "").strip())

    sha_reply = _native_parse({
        "mode": "validate-shas",
        "base_sha": raw_shas["base"][1],
        "head_sha": raw_shas["head"][1],
    })
    resolved: dict[str, str] = {}
    if (
        type(sha_reply) is dict
        and set(sha_reply) == {"base_valid", "head_valid", "base_sha", "head_sha"}
        and type(sha_reply["base_valid"]) is bool and type(sha_reply["head_valid"]) is bool
        and type(sha_reply["base_sha"]) is str and type(sha_reply["head_sha"]) is str
    ):
        for label in ("base", "head"):
            if raw_shas[label][0] != 0 or not sha_reply[f"{label}_valid"]:
                raise ValueError(f"commit-range {label} ref does not resolve to a commit")
            resolved[label] = sha_reply[f"{label}_sha"]
    else:
        for label in ("base", "head"):
            rc, sha = raw_shas[label]
            if rc != 0 or not _is_git_sha(sha):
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
    merges_stdout = str(merges.get("stdout") or "")
    sources = _parse_merge_sources(merges_stdout)
    if NativeProbe.available() and len(sources) <= 256:
        raw_outputs: list[str] = []
        budget = 512 * 1024 - sum(len(p) + 1 for p in changed_paths)
        bounded = budget > 0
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
            out = str(differing.get("stdout") or "")
            raw_outputs.append(out)
            budget -= len(out) + 1
            if budget <= 0:
                bounded = False
        if bounded:
            reply = NativeProbe.request("--completion-probe", "review-commit-range-classify", {
                "changed_paths": changed_paths,
                "parent_diff_outputs": raw_outputs,
            })
            if (
                type(reply) is dict
                and set(reply) == {"authored", "integrated", "integration_only"}
                and type(reply["authored"]) is list
                and type(reply["integrated"]) is list
                and type(reply["integration_only"]) is bool
                and all(type(p) is str for p in reply["authored"])
                and all(type(p) is str for p in reply["integrated"])
                and len(reply["authored"]) + len(reply["integrated"]) == len(changed_paths)
                and set(reply["authored"]) | set(reply["integrated"]) == set(changed_paths)
                and reply["integration_only"] == (not reply["authored"])
            ):
                return reply["authored"], reply["integrated"]
        return _classify_paths(changed_paths, (_nul_paths(out) for out in raw_outputs))
    return _classify_paths(changed_paths, _parent_differences(
        project, head, sources, run_command
    ))


def _parse_merge_sources(stdout: str) -> list[str]:
    if len(stdout) <= 512 * 1024:
        reply = _native_parse({"mode": "parse-merges", "stdout": stdout})
        if (
            type(reply) is dict
            and set(reply) == {"sources"}
            and type(reply["sources"]) is list
            and all(type(item) is str and item for item in reply["sources"])
        ):
            return reply["sources"]
    sources: list[str] = []
    for line in stdout.splitlines():
        sources.extend(line.split()[2:])
    return list(dict.fromkeys(sources))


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
    if len(output) <= 512 * 1024:
        reply = _native_parse({"mode": "parse-discovery", "stdout": output})
        if (
            type(reply) is dict
            and set(reply) == {"paths"}
            and type(reply["paths"]) is list
            and all(type(item) is str and item for item in reply["paths"])
        ):
            return reply["paths"]
    if "\0" in output:
        return [path for path in output.split("\0") if path]
    return [line.strip() for line in output.splitlines() if line.strip()]
