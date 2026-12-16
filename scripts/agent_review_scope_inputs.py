"""One input identity for scoped review, final attestation and local commit proof.

Owner: scoped source identity. Allowed imports: read-only Git and file hashing.
Forbidden: authority decisions, ledger writes and Git mutations. Callers:
review reuse, review attestation and publication admission; their scenario tests.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from agent_evidence_inputs import EvidenceInputs
from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe


def _git(project: Path, *args: str) -> bytes:
    result = run_git(["git", *args], cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise ValueError("scoped review inputs unavailable")
    return result.stdout


def _names(output: bytes) -> list[str]:
    return sorted({os.fsdecode(name) for name in output.split(b"\0") if name})


def _valid_sha256(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _valid_binding(binding: object, *, include_index: bool) -> bool:
    if not isinstance(binding, dict):
        return False
    required = {"branch", "input_paths", "files_sha256", "diff_sha256", "changed_paths"}
    allowed = required | {"head", "index_sha256"}
    if not required.issubset(binding) or not set(binding).issubset(allowed):
        return False
    if include_index != ("index_sha256" in binding):
        return False
    if (binding["branch"] == "HEAD") != ("head" in binding):
        return False
    return (
        isinstance(binding["branch"], str)
        and isinstance(binding["input_paths"], list)
        and all(isinstance(item, str) for item in binding["input_paths"])
        and isinstance(binding["changed_paths"], list)
        and all(isinstance(item, str) for item in binding["changed_paths"])
        and _valid_sha256(binding["files_sha256"])
        and _valid_sha256(binding["diff_sha256"])
        and (not include_index or _valid_sha256(binding["index_sha256"]))
        and ("head" not in binding or isinstance(binding["head"], str))
    )


def _native_scope_binding(
    project: Path, paths: list[str], *, include_index: bool,
) -> tuple[dict, str] | None:
    if not paths or not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "review-scope-binding", {
        "project": str(project.resolve()),
        "paths": list(paths),
        "include_index": include_index,
    })
    if not isinstance(reply, dict) or set(reply) != {"binding", "digest"}:
        return None
    binding, digest = reply["binding"], reply["digest"]
    if _valid_binding(binding, include_index=include_index) and _valid_sha256(digest):
        return binding, digest
    return None


def scoped_review_binding(project: Path, paths: list[str], *, include_index: bool = False) -> dict:
    if not paths:
        raise ValueError("scoped review requires explicit paths")
    native = _native_scope_binding(project, paths, include_index=include_index)
    if native is not None:
        return native[0]
    options = ("--binary", "--no-ext-diff", "--no-textconv", "--no-renames")
    head = run_git(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=project,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if head.returncode not in (0, 1):
        raise ValueError("scoped review inputs unavailable")
    unborn = head.returncode == 1
    if unborn:
        # An unborn branch has no HEAD to diff against. Bind both the index
        # and working tree, and fail if HEAD is not a symbolic branch.
        _git(project, "symbolic-ref", "-q", "HEAD")
        changed = _names(_git(project, "diff", "--name-only", "-z", "--no-renames", "--", *paths))
        changed += _names(_git(project, "diff", "--cached", "--name-only", "-z", "--no-renames", "--", *paths))
        diff = _git(project, "diff", *options, "--", *paths)
        index_diff = _git(project, "diff", "--cached", *options, "--", *paths)
        diff = len(index_diff).to_bytes(8, "big") + index_diff + diff
    else:
        changed = _names(_git(project, "diff", "--name-only", "-z", "--no-renames", "HEAD", "--", *paths))
        diff = _git(project, "diff", *options, "HEAD", "--", *paths)
    untracked = _names(_git(project, "ls-files", "--others", "--exclude-standard", "-z", "--", *paths))
    files = sorted(set(changed + _names(_git(
        project, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", *paths))))
    branch = _git(project, "symbolic-ref", "--short", "HEAD").decode().strip() if unborn else _git(project, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    binding = {
        "branch": branch,
        "input_paths": files,
        "files_sha256": EvidenceInputs.capture(project, files) if files else hashlib.sha256(b"").hexdigest(),
        "diff_sha256": hashlib.sha256(diff).hexdigest(),
        "changed_paths": sorted(set(changed + untracked)),
    }
    if branch == "HEAD":
        binding["head"] = _git(project, "rev-parse", "HEAD").decode().strip()
    if include_index:
        binding["index_sha256"] = hashlib.sha256(_git(
            project, "diff", "--cached", *options, *(() if unborn else ("HEAD",)), "--", *paths)).hexdigest()
    return binding


def scoped_review_digest(project: Path, paths: list[str], *, include_index: bool = False) -> str:
    if not paths:
        raise ValueError("scoped review requires explicit paths")
    native_scope = _native_scope_binding(project, paths, include_index=include_index)
    if native_scope is not None:
        return native_scope[1]
    binding = scoped_review_binding(project, paths, include_index=include_index)
    canonical = json.dumps(binding, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(canonical) <= 128 * 1024 and NativeProbe.available():
        native = NativeProbe.request("--review-packet-probe", "scoped-input-digest", {
            "canonical": canonical,
        })
        if native is not None and set(native) == {"sha256"} and _valid_sha256(native["sha256"]):
            return native["sha256"]
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def reviewed_local_unit_matches(project: Path, paths: list[str], recorded: dict) -> bool:
    if paths and isinstance(recorded, dict) and NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "review-scope-unit-matches", {
            "project": str(project.resolve()),
            "paths": list(paths),
            "recorded": recorded,
        })
        if isinstance(reply, dict) and set(reply) == {"matched"} and type(reply["matched"]) is bool:
            return reply["matched"]
    current = scoped_review_binding(project, paths, include_index=True)
    head = run_git(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=project,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if head.returncode not in (0, 1):
        raise ValueError("scoped review inputs unavailable")
    staged = _names(_git(project, "diff", "--cached", "--name-only", "-z", "--no-renames",
                         *(("HEAD",) if head.returncode == 0 else ()), "--"))
    if current == recorded:
        return bool(staged) and staged == recorded["changed_paths"]
    # After the exact reviewed unit was committed, retain its receipt for local
    # integration. No new staged unit or selected worktree edit is admitted.
    if staged or current["changed_paths"] or any(
        current.get(key) != recorded.get(key) for key in ("branch", "head")
    ):
        return False
    if EvidenceInputs.capture(project, recorded["input_paths"]) != recorded["files_sha256"]:
        return False
    parent = run_git(["git", "rev-parse", "--verify", "--quiet", "HEAD^"], cwd=project,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if parent.returncode == 1:
        return False
    if parent.returncode:
        raise ValueError("scoped review inputs unavailable")
    committed = _names(_git(project, "diff", "--name-only", "-z", "--no-renames", "HEAD^", "HEAD", "--"))
    patch = _git(project, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames",
                 "HEAD^", "HEAD", "--", *paths)
    return committed == recorded["changed_paths"] and hashlib.sha256(patch).hexdigest() == recorded["diff_sha256"]
