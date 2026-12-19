"""Allowlisted commands and contained targets for structural verification."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from support.native_probe_transport import NativeProbe


UNITTEST_SELECTOR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,200}$")
VERIFICATION_KINDS = {
    "py_compile",
    "unittest",
    "vibeguard",
    "workflow_validate",
}
Runner = Callable[[list[str], Path], dict[str, Any]]


def verification_workdir(
    *,
    verification_kind: str,
    target_root: Path,
    rules: Path,
) -> Path:
    return target_root if verification_kind == "unittest" else rules


def resolve_verification_target(
    project: Path, rules: Path, target: str
) -> tuple[Path, str, str, Path] | None:
    raw = Path(target.strip()).expanduser()
    candidates = [raw] if raw.is_absolute() else [project / raw, rules / raw]
    rules_root, project_root = rules.resolve(), project.resolve()
    selection = None
    if NativeProbe.available() and all(path.is_absolute() for path in candidates):
        selection = NativeProbe.request("--completion-probe", "verification-target-resolve", {
            "mode": "existing_file", "project": str(project_root), "rules": str(rules_root),
            "candidates": [str(path) for path in candidates],
        })
    for index, candidate in enumerate(candidates):
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.is_file():
            continue
        if (isinstance(selection, dict) and set(selection) == {"index", "owner"}
                and type(selection["index"]) is int and selection["index"] == index
                and selection["owner"] in ("rules", "project")):
            bound = _bound_target_owner(resolved, project_root, rules_root, selection["owner"])
            if bound is not None:
                return bound
        owner = _verification_target_owner(resolved, project_root, rules_root)
        if owner is not None:
            return owner
        if raw.is_absolute():
            wt_root = _linked_rules_worktree_root(resolved, rules.resolve())
            if wt_root is not None:
                return resolved, "rules", resolved.relative_to(wt_root).as_posix(), wt_root
    return None


def _bound_target_owner(resolved: Path, project: Path, rules: Path, scope: str):
    root, other = (rules, project) if scope == "rules" else (project, rules)
    if not resolved.is_relative_to(root):
        return None
    if resolved.is_relative_to(other) and (root != other and other.is_relative_to(root)
                                           or root == other and scope != "rules"):
        return None
    return resolved, scope, resolved.relative_to(root).as_posix(), root


def _verification_target_owner(resolved: Path, project: Path, rules: Path) -> tuple[Path, str, str, Path] | None:
    roots = {"rules": rules, "project": project}
    result = NativeProbe.request("--completion-probe", "repair-target-owner", {
        "resolved": str(resolved), "project": str(project), "rules": str(rules),
    })
    if isinstance(result, dict) and set(result) == {"owner"} and result["owner"] in ("project", "rules"):
        bound = _bound_target_owner(resolved, project, rules, result["owner"])
        if bound is not None:
            return bound
    # The deepest owner wins for nested worktrees. Ties retain rules ownership.
    for scope, root in sorted(roots.items(), key=lambda item: len(item[1].parts), reverse=True):
        if resolved.is_relative_to(root):
            return resolved, scope, resolved.relative_to(root).as_posix(), root
    return None


def resolve_skill_bundle_target(
    project: Path, rules: Path, target: str
) -> tuple[Path, str, str, Path] | None:
    """Resolve an existing or newly added file inside a project, rules, or linked rules worktree."""

    existing = resolve_verification_target(project, rules, target)
    if existing is not None:
        return existing
    raw = Path(target.strip()).expanduser()
    if not raw.name or raw.name in {".", ".."} or ".." in raw.parts:
        return None
    candidates = [raw] if raw.is_absolute() else [project / raw, rules / raw]
    project_root, rules_root = project.resolve(), rules.resolve()
    selection = None
    if NativeProbe.available():
        selection = NativeProbe.request("--completion-probe", "verification-target-resolve", {
            "mode": "skill_bundle_new", "candidate_owner": True,
            "project": str(project_root), "rules": str(rules_root), "target": str(raw),
        })
        if type(selection) is dict and set(selection) == {"found"} and selection["found"] is False:
            return None
    for index, candidate in enumerate(candidates):
        try:
            # An existing file was already considered, including symlinks outside the owner.
            if candidate.exists() or candidate.is_symlink():
                continue
            ancestor = candidate.parent
            tail: list[str] = [candidate.name]
            while not ancestor.exists() and not ancestor.is_symlink() and ancestor != ancestor.parent:
                tail.append(ancestor.name)
                ancestor = ancestor.parent
            if not ancestor.is_dir() or ancestor.is_symlink():
                continue
            resolved_ancestor = ancestor.resolve()
        except OSError:
            continue
        resolved = resolved_ancestor.joinpath(*reversed(tail))
        if (type(selection) is dict and set(selection) == {"index", "owner"}
                and type(selection["index"]) is int and selection["index"] == index
                and selection["owner"] in ("rules", "project")):
            bound = _bound_target_owner(resolved, project_root, rules_root, selection["owner"])
            if bound is not None:
                return bound
        for scope in ("rules", "project"):
            bound = _bound_target_owner(resolved, project_root, rules_root, scope)
            if bound is not None:
                return bound
        if raw.is_absolute():
            wt_root = _linked_rules_worktree_root(resolved_ancestor, rules.resolve())
            if wt_root is not None:
                return resolved, "rules", resolved.relative_to(wt_root).as_posix(), wt_root
    return None


def _linked_rules_worktree_root(target: Path, rules: Path) -> Path | None:
    """Return the linked worktree root if target sits inside a linked Git worktree of rules."""

    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "verification-target-resolve", {
            "mode": "linked_worktree",
            "target": str(target),
            "rules": str(rules),
        })
        if isinstance(reply, dict) and set(reply) == {"root"}:
            root = reply["root"]
            if root is None:
                return None
            # A suggested root alone cannot establish shared Git ownership.

    from support.bounded_git import run_git

    current = target if target.is_dir() else target.parent
    for parent in (current, *current.parents):
        git_marker = parent / ".git"
        try:
            if git_marker.is_symlink():
                return None
            if not git_marker.exists():
                continue
            if not git_marker.is_file():
                return None
            identities = []
            for repo in (parent, rules):
                res = run_git(
                    ["git", "-C", str(repo), "rev-parse", "--show-toplevel", "--git-common-dir"],
                    capture_output=True, text=True,
                )
                if res.returncode != 0:
                    return None
                top, common = res.stdout.strip().splitlines()
                if Path(top).resolve() != repo.resolve():
                    return None
                identities.append((repo.resolve() / common).resolve())
            return parent.resolve() if identities[0] == identities[1] else None
        except (OSError, RuntimeError, ValueError):
            return None
    return None


def verification_target_is_changed(
    root: Path,
    target: Path,
    *,
    preflight: dict[str, Any] | None = None,
    target_relative: str = "",
) -> bool:
    try:
        relative = target.relative_to(root)
    except ValueError:
        return False
    result = run_verification_command(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", relative.as_posix()],
        root,
    )
    if result["returncode"] == 0 and bool(str(result.get("stdout") or "").strip()):
        return True
    if preflight is None or not target_relative:
        return False
    required_docs = (preflight.get("execution_snapshot") or {}).get("required_docs") or []
    baseline = next(
        (
            item
            for item in required_docs
            if isinstance(item, dict) and item.get("path") == target_relative
        ),
        None,
    )
    baseline_sha256 = str((baseline or {}).get("sha256") or "")
    # No snapshot or file probe is needed for an ordinary clean Git target.
    rc = int(result.get("returncode", 1))
    if not baseline_sha256 and rc == 0:
        return False
    if not baseline_sha256 and not _eligible_non_git_root(root, preflight):
        return False
    if NativeProbe.available():
        snapshot = [{"path": target_relative, "sha256": baseline_sha256}] if baseline_sha256 else []
        native = NativeProbe.request("--completion-probe", "verification-target-changed", {
            "root": str(root), "target": str(target), "target_relative": target_relative,
            "git_status_returncode": rc, "git_status_stdout": "", "include_digest": True,
            "preflight": {
                "execution_snapshot": {"required_docs": snapshot},
                "project": preflight.get("project"), "timestamp": preflight.get("timestamp"),
                "git_status": {"review_only": (preflight.get("git_status") or {}).get("review_only") is True},
            },
        })
        if isinstance(native, dict) and type(native.get("changed")) is bool:
            digest = native.get("current_sha256")
            if (baseline_sha256 and type(digest) is str and len(digest) == 64
                    and all(char in "0123456789abcdef" for char in digest)
                    and native["changed"] == (digest != baseline_sha256)):
                return native["changed"]
            if (not baseline_sha256 and type(native.get("modified_ns")) is int
                    and native.get("timestamp") == str(preflight.get("timestamp") or "").strip()):
                try:
                    metadata = target.stat()
                    if metadata.st_mtime_ns == native["modified_ns"]:
                        expected = _modified_after(metadata.st_mtime, native["timestamp"])
                        if native["changed"] == expected:
                            return native["changed"]
                except OSError:
                    return False
    if baseline_sha256:
        current_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
        return current_sha256 != baseline_sha256
    return non_git_target_changed_after_preflight(
        root,
        target,
        preflight,
        git_status_returncode=int(result.get("returncode", 1)),
    )


def _eligible_non_git_root(root, preflight):
    project = str(preflight.get("project") or "").strip()
    if not project:
        return False
    project_root = Path(project).expanduser().resolve()
    if root.resolve() == project_root:
        git_status = preflight.get("git_status") or {}
        if git_status.get("review_only") is not True:
            return False
    return bool(str(preflight.get("timestamp") or "").strip())


def non_git_target_changed_after_preflight(
    root: Path,
    target: Path,
    preflight: dict[str, Any],
    *,
    git_status_returncode: int,
) -> bool:
    if git_status_returncode == 0 or not _eligible_non_git_root(root, preflight):
        return False
    timestamp = str(preflight.get("timestamp") or "").strip()
    if not timestamp:
        return False
    try:
        return _modified_after(target.stat().st_mtime, timestamp)
    except OSError:
        return False


def _modified_after(mtime: float, timestamp: str) -> bool:
    try:
        started_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        modified_at = datetime.fromtimestamp(mtime, tz=timezone.utc)
        return modified_at > started_at.astimezone(timezone.utc)
    except (OSError, ValueError, OverflowError):
        return False


def verification_command(
    *,
    project: Path,
    rules: Path,
    target: Path,
    verification_kind: str,
    test_selector: str,
) -> list[str]:
    if verification_kind == "workflow_validate":
        wt_root = _linked_rules_worktree_root(target, rules.resolve())
        script = (wt_root or rules) / "scripts" / "workflow.py"
        return [sys.executable, str(script), "validate"] if script.is_file() else []
    if verification_kind == "unittest":
        native = NativeProbe.request("--completion-probe", "repair-command-eligibility", {
            "kind": verification_kind, "selector": test_selector,
        }) if type(test_selector) is str else None
        if native is not None and set(native) == {"valid"} and type(native["valid"]) is bool:
            return [sys.executable, "-m", "unittest", test_selector] if native["valid"] else []
        return (
            [sys.executable, "-m", "unittest", test_selector]
            if UNITTEST_SELECTOR_RE.fullmatch(test_selector)
            else []
        )
    if verification_kind == "py_compile":
        return [sys.executable, "-m", "py_compile", str(target)] if target.suffix == ".py" else []
    if verification_kind == "vibeguard":
        binary = shutil.which("vibeguard")
        if binary:
            return [binary, "audit", str(project), "--rules", str(rules)]
        return ["npx", "--yes", "@taehwandev/vibeguard", "audit", str(project), "--rules", str(rules)]
    return []


def run_verification_command(command: list[str], cwd: Path) -> dict[str, Any]:
    """Run one allowlisted check, and let it fail only for what it checks.

    The environment is inherited except for the bytecode cache location. The
    default interpreter on a macOS host is Xcode's Python, whose
    `sys.pycache_prefix` is an absolute path under the user's Library rather
    than a `__pycache__` beside the source; where a sandbox denies that path,
    `py_compile` exits non-zero with a PermissionError and a syntactically
    perfect file is recorded as a failed verification. `unittest` never showed
    this because bytecode written at import is best-effort -- only `py_compile`
    treats the write as the job, so only it turns a denied cache into a verdict.

    A private cache directory removes the dependency without hiding anything:
    `PYTHONDONTWRITEBYTECODE` cannot be used here, because suppressing the write
    is suppressing the check.

    That directory is this function's only filesystem write, and it is the one
    thing that could make the function raise. Every caller reads a returncode
    and none guards the call, so a denied temp location must degrade to the
    inherited environment -- the behaviour before the cache was isolated -- and
    never become a hook that stops instead of a check that fails.
    """

    try:
        cache = tempfile.mkdtemp(prefix="moru-verify-cache-")
    except OSError:
        return _run_with_cache(command, cwd, None)
    # Creation and cleanup are separated on purpose. Wrapping both in one try
    # would re-run the command when cleanup failed, and running a verification
    # twice is worse than leaving a directory behind.
    try:
        return _run_with_cache(command, cwd, cache)
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def _run_with_cache(command: list[str], cwd: Path, cache: str | None) -> dict[str, Any]:
    environment = dict(os.environ)
    if cache is not None:
        environment["PYTHONPYCACHEPREFIX"] = cache
    result = subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env=environment,
    )
    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }
