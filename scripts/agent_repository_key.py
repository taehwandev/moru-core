"""Repository identity shared by read-only cards and project memory.

Owner: repository-key lookup. Allowed: stdlib and the existing per-call Git memo.
Forbidden: memory persistence, evidence capture and lifecycle imports.
Callers/tests: project memory and work cards; test_agent_repository_key.
Verification: linked-worktree identity, Git failure/timeout and scope memo parity.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess

from support.git_read_scope import stable_read

_GIT_ENV_OVERRIDES = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")
_REAL_SUBPROCESS_RUN = subprocess.run


def _fast_git_common_dir(project: Path) -> str | None:
    """Resolve --git-common-dir without spawning git when project is a repo or worktree root."""
    if subprocess.run is not _REAL_SUBPROCESS_RUN or any(os.environ.get(name) for name in _GIT_ENV_OVERRIDES):
        return None
    try:
        resolved = project.resolve()
        dot_git = resolved / ".git"
        if dot_git.is_dir() and not dot_git.is_symlink():
            if (dot_git / "HEAD").is_file() and (dot_git / "objects").is_dir():
                return str(dot_git.resolve())
        elif dot_git.is_file() and not dot_git.is_symlink():
            line = dot_git.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
            if line.startswith("gitdir:"):
                raw_dir = line[len("gitdir:"):].strip()
                gitdir = Path(raw_dir)
                if not gitdir.is_absolute():
                    gitdir = (resolved / gitdir).resolve()
                else:
                    gitdir = gitdir.resolve()
                commondir_file = gitdir / "commondir"
                if commondir_file.is_file():
                    common_rel = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
                    common = Path(common_rel)
                    common = (gitdir / common).resolve() if not common.is_absolute() else common.resolve()
                    if common.is_dir():
                        return str(common)
                elif (gitdir / "HEAD").is_file() and (gitdir / "objects").is_dir():
                    return str(gitdir)
    except (OSError, IndexError, ValueError):
        return None
    return None


def repository_key(project: Path) -> str:
    """Name one repository the same way from every one of its worktrees."""
    return stable_read(("repository-key", str(project.resolve())), lambda: _repository_key(project))


def parse_gitfile_pointer_policy(first_line: str) -> str | None:
    """Parse a linked-worktree `.git` file's `gitdir:` pointer with native policy parity."""
    from support.native_probe_transport import NativeProbe

    trimmed = first_line.strip()
    raw = trimmed[len("gitdir:"):].strip() if trimmed.startswith("gitdir:") else ""
    fallback: dict[str, object] = {"valid": bool(raw), "raw_gitdir": raw or None}
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "doctor-validation-policy", {
            "mode": "repo_identity_key", "submode": "parse_gitfile", "first_line": first_line,
        })
        if isinstance(reply, dict) and reply == fallback and type(reply.get("valid")) is bool:
            return reply["raw_gitdir"] if reply["valid"] else None
    return raw or None


def resolve_repository_identity_policy(
    resolved_project: str,
    *,
    fast_common_dir: str | None = None,
    git_returncode: int | None = None,
    git_stdout: str | None = None,
) -> dict[str, str]:
    """Select canonical repository identity and 24-hex SHA-256 key with native parity."""
    from support.native_probe_transport import NativeProbe

    if fast_common_dir is not None:
        identity = fast_common_dir
    elif git_returncode == 0:
        identity = (git_stdout or "").strip()
    else:
        identity = resolved_project
    fallback = {
        "identity": identity,
        "repository_key": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24],
    }
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "doctor-validation-policy", {
            "mode": "repo_identity_key", "submode": "key_from_identity",
            "resolved_project": resolved_project, "fast_common_dir": fast_common_dir,
            "git_returncode": git_returncode, "git_stdout": git_stdout,
        })
        if isinstance(reply, dict) and reply == fallback:
            return reply
    return fallback


def _repository_key(project: Path) -> str:
    fast = _fast_git_common_dir(project) if shutil.which("git") else None
    if fast is not None:
        return hashlib.sha256(fast.encode("utf-8")).hexdigest()[:24]
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=False, timeout=2,
        )
        identity = result.stdout.strip() if result.returncode == 0 else str(project.resolve())
    except (OSError, subprocess.TimeoutExpired):
        identity = str(project.resolve())
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
