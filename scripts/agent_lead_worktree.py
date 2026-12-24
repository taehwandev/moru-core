"""Remove one merged or owner-discarded task worktree directly from an HQ leader session.

Owner: `agent_sub_run.py retire-worktree`. An HQ leader may not run Git or `rm`, so this command proves the whole
step itself: the caller leads the requesting project, the target is that project or a registered repository, and
the worktree is an idle, unlocked task checkout registered by the target repository. A branch is deleted only
while an integration branch holds its work; `--discard` gives up uncommitted files, never commits.
Allowed imports: standard library, leader identity and registry readers, checkout judgment, archive and
retirement helpers.
Forbidden imports: claude_pretool_*, lifecycle writers, provider runtimes.
Callers/tests: agent_sub_run.main; tests/test_agent_lead_worktree.py.
Verification: python3 -m unittest tests.test_agent_lead_worktree.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from agent_approved_recovery import _GIT_REDIRECTS, _idle_sibling, _integration_refs, approved_worktrees
from agent_checkout_archive import archive_checkout_evidence, checkout_leftovers
from agent_checkout_judgment import default_integration_ref, integration_evidence
from agent_checkout_retirement import record_removal_attempt
from agent_linked_checkout import registered_task, require_owned, require_quiet
from agent_delivery_retention import DeliveryRetention
from agent_project_search import load_registry, registry_project_path
from moru_project_leader import leader_project

# Removing a checkout with large build output can take minutes; an interrupted removal would leave half of it.
REMOVE_TIMEOUT = 600
_LISTED = 50


def _git(cwd: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    done = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=cwd, env=env,
                          capture_output=True, timeout=REMOVE_TIMEOUT)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return done.stdout


def _target(project: Path, raw: str) -> Path:
    """The requesting project itself, or a registered repository's primary checkout, spelled canonically."""
    target = Path(raw)
    if not target.is_absolute() or ".." in target.parts or target.resolve(strict=True) != target:
        raise ValueError("--target must be the literal absolute path of a primary checkout")
    if target == project:
        return target
    registry = load_registry()
    entries = [*registry["projects"], *(member for group in registry["workspace_groups"] if isinstance(group, dict)
                                        for member in group.get("members") or [])]
    if not any(path is not None and path.resolve() == target for path in map(registry_project_path, entries)):
        raise ValueError("--target is neither the requesting project nor a registered repository")
    return target


def _bound(root: Path, value: str) -> tuple[Path, dict[str, str]]:
    try:
        path = Path(value) if "/" in value else root / ".moru/worktrees" / value
        branch, head = registered_task(root, path)
        require_owned(root, branch)
        return path, {"branch": branch, "head": head}
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise ValueError("--worktree requires an unlocked registered task checkout on your own "
                         "unprotected branch") from error


def _require_idle(root: Path, work: Path) -> None:
    if not _idle_sibling(root, work):
        raise ValueError("the worktree is in use by a running or unsettled Moru run, a process or a Git operation")


def _merged_into(root: Path, head: str) -> str:
    base = default_integration_ref(root)
    refs = _integration_refs(root)
    if base and base != "refs/heads/main":
        refs = [base, base.replace("refs/remotes/origin/", "refs/heads/", 1)]
    return next((ref for ref in refs if integration_evidence(root, head, ref)), "")


def _require_nothing_lost(root: Path, work: Path, head: str) -> None:
    if not _merged_into(root, head):
        raise ValueError("the branch is not merged into an integration branch")
    # Flags that hide edits from Git would hide them from the status below too.
    if any(row and not row.startswith(b"H ") for row in _git(work, "ls-files", "-v", "-z").split(b"\0")):
        raise ValueError("the worktree has hidden or unresolved index entries")
    if leftovers := checkout_leftovers(work, _git):
        raise ValueError(f"the worktree holds {len(leftovers)} uncommitted or unknown ignored paths; "
                         "use --discard only after the owner approved discarding this worktree")
    if reason := DeliveryRetention.reason(work):
        raise ValueError(reason)


def _size(work: Path) -> int:
    done = subprocess.run(["du", "-sk", str(work)], capture_output=True, text=True, timeout=REMOVE_TIMEOUT)
    return int(done.stdout.split()[0]) * 1024 if done.stdout.strip() else 0


def _archive(root: Path, work: Path, discard: bool) -> str | None:
    try:
        archive = archive_checkout_evidence(root, work, _git)
    except ValueError:
        # Unrecognized `.moru` content is part of what the owner agreed to discard.
        if not discard:
            raise
        return None
    return str(archive) if archive else None


def _remove_branch(root: Path, bound: dict[str, str]) -> str:
    """Delete the freed branch at exactly its judged tip; otherwise say why it stays."""
    ref = f"refs/heads/{bound['branch']}"
    if not _merged_into(root, bound["head"]):
        return "the branch has commits outside the integration history"
    if f"branch {ref}".encode() in _git(root, "worktree", "list", "--porcelain", "-z").split(b"\0"):
        return "another worktree uses the branch"
    try:
        _git(root, "update-ref", "--no-deref", "-d", ref, bound["head"])
    except RuntimeError:
        return "the branch moved during removal"
    return ""


def retire_worktree(project: Path, target: str, worktree: str, *, discard: bool = False) -> dict[str, Any]:
    """Remove the worktree, then its integrated branch. A refused check raises before the checkout changes."""
    if _GIT_REDIRECTS & os.environ.keys():
        raise ValueError("Git redirection variables are set")
    if leader_project(os.environ, project) != project:
        raise ValueError("only this project's running HQ leader session may retire a worktree directly")
    root = _target(project, target)
    work, bound = _bound(root, worktree)
    if discard:
        approved_worktrees([worktree], root, "destructive", "cleanup", "worktree")
    _require_idle(root, work)
    if not discard:
        _require_nothing_lost(root, work, bound["head"])
    changes = checkout_leftovers(work, _git)
    size = _size(work)
    # Measuring takes time: prove the same tip, the same files and no new user right before the removal.
    if _bound(root, worktree) != (work, bound) or checkout_leftovers(work, _git) != changes:
        raise ValueError("the worktree changed during inspection")
    _require_idle(root, work)
    if not discard:
        require_quiet(work)
    archive = _archive(root, work, discard)
    if archive:
        size = max(0, size - _size(Path(archive)))
    if not discard:
        require_quiet(work)
        _require_nothing_lost(root, work, bound["head"])
    if registered_task(root, work) != (bound["branch"], bound["head"]):
        raise ValueError("worktree changed before removal")
    record_removal_attempt(root, work, "HQ leader owner-approved discard" if discard else "HQ leader merged checkout",
                           _git)
    _git(root, "worktree", "remove", *(["--force"] if discard else []), str(work))
    kept = _remove_branch(root, bound)
    return {"worktree": str(work), "worktreeRemoved": not os.path.lexists(work), "branch": bound["branch"],
            "head": bound["head"], "branchRemoved": not kept, **({"branchKept": kept} if kept else {}),
            "freedBytes": size, "discarded": changes[:_LISTED], "discardedCount": len(changes), "archive": archive}
