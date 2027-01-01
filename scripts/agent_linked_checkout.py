"""Owner: registered task checkout identity. Allowed imports: stdlib and Git readers.
Forbidden imports: mutation or lifecycle writers. Callers/tests: cleanup, leader,
sub-run preflight and retirement; verification: test_registered_task_checkout.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from agent_cleanup_path import _git


def _matches_paths(work: Path, common: Path) -> bool:
    # rev-parse emits one raw line per query. Keep separate answers when a
    # path itself contains a newline, and scope --path-format to the common dir.
    if "\n" in str(work) or "\n" in str(common):
        return (_git(work, "rev-parse", "--path-format=absolute", "--git-common-dir") == str(common)
                and _git(work, "rev-parse", "--show-toplevel") == str(work))
    paths = _git(work, "rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir")
    return paths == f"{work}\n{common}"


def registered_task(root: Path, work: Path) -> tuple[str, str]:
    """Prove both sides of the registration, never trusting a .git file by itself."""
    from agent_approved_recovery import _GIT_REDIRECTS
    if _GIT_REDIRECTS & os.environ.keys():
        raise ValueError("Git redirection variables are set")
    if (not root.is_absolute() or not work.is_absolute() or root == work or work in root.parents
            or root.resolve(strict=True) != root or work.resolve(strict=True) != work
            or not work.is_dir() or (work / ".git").is_symlink() or not (work / ".git").is_file()):
        raise ValueError("expected a canonical linked worktree")
    common = root / ".git"
    if (not common.is_dir() or common.resolve(strict=True) != common
            or _git(root, "rev-parse", "--git-common-dir", "--is-bare-repository").splitlines()[-1] != "false"):
        raise ValueError("expected a primary checkout")
    blocks = _git(root, "worktree", "list", "--porcelain", "-z").split("\0\0")
    if not blocks[0].startswith(f"worktree {root}\0"):
        raise ValueError("not the primary checkout")
    fields, = (b.split("\0") for b in blocks[1:] if b.startswith(f"worktree {work}\0"))
    if any(f.startswith(("locked", "prunable")) for f in fields):
        raise ValueError("locked or prunable worktree")
    branch, = (f.removeprefix("branch refs/heads/") for f in fields if f.startswith("branch refs/heads/"))
    head, = (f[5:] for f in fields if f.startswith("HEAD "))
    if work.is_relative_to(common) or (work.is_relative_to(root) and _git(
            root, "--literal-pathspecs", "ls-files", "-z", "--", str(work))):
        raise ValueError("checkout overlaps repository data")
    if not branch or sum(f"branch refs/heads/{branch}" in b.split("\0") for b in blocks) != 1:
        raise ValueError("ambiguous task branch")
    admin = Path(_git(work, "rev-parse", "--absolute-git-dir"))
    if (admin.parent != common / "worktrees" or admin.resolve(strict=True) != admin
            or any((admin / f).is_symlink() for f in ("gitdir", "HEAD", "commondir"))
            or not _matches_paths(work, common)
            or _git(work, "symbolic-ref", "HEAD") != "refs/heads/" + branch
            or _git(work, "rev-parse", "--verify", "HEAD^{commit}") != head
            or _git(root, "show-ref", "--verify", "--hash", "refs/heads/" + branch) != head):
        raise ValueError("checkout registration, branch or tip changed")
    return branch, head


def authenticated_owner(root: Path) -> str:
    """Use the authenticated account on this remote's host, never the repository owner."""
    url = _git(root, "remote", "get-url", "--all", "origin")
    if not re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)[\w.-]+/[\w.-]+", url):
        raise ValueError("no verifiable account for this origin")
    try:
        return subprocess.run(["gh", "api", "--hostname", "github.com", "user", "--jq", ".login"],
                          cwd=root, capture_output=True, text=True, check=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("cannot verify authenticated account") from error


def require_owned(root: Path, branch: str) -> None:
    from agent_checkout_judgment import default_integration_ref, protected_branch
    owner, sep, task = branch.partition("/")
    if (not owner or not sep or not task or branch.startswith("release/") or branch == "develop"
            or protected_branch(root, branch, default_integration_ref(root))
            or owner != authenticated_owner(root)):
        raise ValueError("protected or unverified branch owner")


def _pid_alive(pid: object) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False


def _shell_run_is_active(payload: dict) -> bool:
    if payload.get("state") not in {"starting", "queued", "running", "waiting", "stopping"}:
        return False
    pids = [pid for pid in (payload.get("pid"), payload.get("ownerPid")) if type(pid) is int and pid > 0]
    return not pids or any(_pid_alive(pid) for pid in pids)


def require_quiet(work: Path) -> None:
    """A tracked build can be queued before it has a process or open file."""
    folder = work / ".moru/shell-runs"
    if folder.resolve() != folder:
        raise ValueError("unsafe build state")
    if folder.exists():
        for child in folder.iterdir():
            status = child / "status.json"
            if child.is_symlink() or status.is_symlink():
                raise ValueError("unsafe build state")
            if status.is_file() and _shell_run_is_active(json.loads(status.read_text())):
                raise ValueError("active build")
    if any(not row.startswith("H ") for row in _git(work, "ls-files", "-v", "-z").split("\0") if row):
        raise ValueError("hidden or unresolved index entries")
    if _git(work, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        raise ValueError("uncommitted or untracked changes")
