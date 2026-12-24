"""Find a repository's other checkouts that hold Moru run state.

Owner: the bounded list of checkouts a session-wide settle may look at, the
content-free question of whether a settled run's checkout still holds
unfinished work, and whether removing a checkout would lose work or a run.
Allowed imports: stdlib, directory reads, the shared state-root selector and the read-only
delivery-retention policy.
Forbidden here: direct registry/session-control imports or mutation. The
delivery reader may reuse public read-only binding/evidence discovery; it never
settles a run or delivery. The registry
file is read here directly, without its locks, because a removal check only
reads and must fail towards keeping the checkout.
Callers/tests: agent_runtime_session.settle_superseded_session_runs,
claude_pretool_checkout_removal, agent_worktree_session.remove_worker_worktree;
tests/test_settle_superseded_session_runs.py,
tests/test_claude_pretool_checkout_removal.py.
Verification: those test modules and the runtime-session suite.

A session that leaves a run paused in the main checkout and moves on to a
linked worktree never settled the paused run: supersession only scanned the
checkout the new start ran in. Git already registers every checkout of one
repository, so asking it -- rather than walking the filesystem -- keeps the
scan to that repository, and only checkouts that already carry a run registry
are worth opening at all.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_checkout_judgment import default_integration_ref, is_ancestor
from support.global_state import project_state_dir_target
from support.path_inventory import ordered_paths

# A repository with more registered checkouts than this is not one a start
# should walk on every call; the excess is left to its own sessions.
MAX_CHECKOUTS = 64
# agent_run_registry.SETTLED_RUN_STATES, repeated because that module may not
# be imported here; a test holds the two equal.
SETTLED_RUN_STATES = frozenset({"completed", "cancelled"})
# Unsettled states no agent is still working in: a stop, refusal or crash left
# them behind. Only these give way, and only for a clean, merged checkout.
STALE_RUN_STATES = frozenset({"interrupted", "blocked", "failed"})
_REAL_SUBPROCESS_RUN = subprocess.run
_GIT_ENV_OVERRIDES = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")


def _fast_worktree_roots(project: Path) -> list[Path] | None:
    """List repository checkouts directly from .git/worktrees when project is a checkout root."""
    if subprocess.run is not _REAL_SUBPROCESS_RUN or any(os.environ.get(k) for k in _GIT_ENV_OVERRIDES):
        return None
    own = _resolved(project)
    if own is None:
        return None
    dot_git = own / ".git"
    try:
        if dot_git.is_dir() and not dot_git.is_symlink() and (dot_git / "HEAD").is_file():
            common_dir = dot_git.resolve()
        elif dot_git.is_file() and not dot_git.is_symlink():
            first = dot_git.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
            if not first.startswith("gitdir:"):
                return None
            raw = Path(first[len("gitdir:"):].strip())
            gitdir = (own / raw).resolve() if not raw.is_absolute() else raw.resolve()
            commondir_file = gitdir / "commondir"
            if not commondir_file.is_file():
                return None
            rel = Path(commondir_file.read_text(encoding="utf-8", errors="ignore").strip())
            common_dir = (gitdir / rel).resolve() if not rel.is_absolute() else rel.resolve()
            if not common_dir.is_dir():
                return None
        else:
            return None
        roots: list[Path] = []
        main_root = _resolved(common_dir.parent)
        if main_root is not None and main_root.is_dir() and (main_root / ".git").exists():
            roots.append(main_root)
        wt_root = common_dir / "worktrees"
        if wt_root.is_dir():
            for entry in ordered_paths(wt_root):
                gitdir_file = entry / "gitdir"
                if not entry.is_dir() or not gitdir_file.is_file():
                    continue
                raw_wt = gitdir_file.read_text(encoding="utf-8", errors="ignore").strip()
                if not raw_wt:
                    continue
                wt_path = _resolved(Path(raw_wt).parent)
                if wt_path is not None and wt_path.is_dir():
                    roots.append(wt_path)
        return roots
    except (OSError, IndexError, ValueError):
        return None


def checkouts_with_run_state(project: Path) -> list[Path]:
    """Every other checkout of ``project``'s repository with a run registry."""

    own = _resolved(project)
    fast = _fast_worktree_roots(project)
    if fast is not None:
        found: list[Path] = []
        for candidate in fast:
            if candidate == own or candidate in found:
                continue
            if (project_state_dir_target(candidate) / "run-registry.json").is_file():
                found.append(candidate)
            if len(found) >= MAX_CHECKOUTS:
                break
        return found
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "worktree", "list", "--porcelain"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    found = []
    for line in result.stdout.splitlines():
        if not line.startswith("worktree "):
            continue
        candidate = _resolved(Path(line[len("worktree "):]))
        if candidate is None or candidate == own or candidate in found:
            continue
        if (project_state_dir_target(candidate) / "run-registry.json").is_file():
            found.append(candidate)
        if len(found) >= MAX_CHECKOUTS:
            break
    return found


def checkout_keeps_unfinished_work(
    checkout: Path, run_id: str, *, include_untracked: bool = False
) -> bool:
    """Whether settling ``run_id`` leaves work behind that someone must see.

    True when the checkout has uncommitted tracked changes (or non-ignored
    untracked files when ``include_untracked`` is set), or the run's
    continuation packet records changed scope, remaining work or a pending
    mutation. An unreadable status counts as work kept: the answer only
    decides whether to say so, and saying so needlessly costs one line.
    """

    untracked_flag = "--untracked-files=normal" if include_untracked else "--untracked-files=no"
    try:
        status = subprocess.run(
            ["git", "-C", str(checkout), "status", "--porcelain=v1", untracked_flag],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if status.returncode != 0 or status.stdout.strip():
        return True
    return _packet_records_unfinished_work(checkout, run_id)


def _packet_records_unfinished_work(checkout: Path, run_id: str) -> bool:
    packet_path = project_state_dir_target(checkout) / "runs" / run_id / "continuation.json"
    try:
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(packet, dict):
        return False
    work = packet.get("work") if isinstance(packet.get("work"), dict) else {}
    checkpoint = packet.get("checkpoint") if isinstance(packet.get("checkpoint"), dict) else {}
    return bool(
        work.get("changed_scope")
        or work.get("remaining_work")
        or checkpoint.get("mutation_pending") is not None
    )


def unsettled_run_states(checkout: Path) -> list[str]:
    """The states of runs in ``checkout``'s registry that still owe something.

    Anything but ``completed`` or ``cancelled`` -- running, paused, claiming,
    failed, blocked, interrupted, reconcile_required -- is somebody's open
    work. A registry that exists but cannot be read answers ``["unreadable"]``
    so a removal check keeps the checkout rather than guessing it is empty.
    """

    path = project_state_dir_target(checkout) / "run-registry.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        runs = payload.get("runs")
        if not isinstance(runs, list):
            raise ValueError("runs")
    except (OSError, ValueError, AttributeError):
        return ["unreadable"]
    states = {
        str(run.get("state"))
        for run in runs
        if isinstance(run, dict) and run.get("state") not in SETTLED_RUN_STATES
    }
    return sorted(states)


def hq_checkout_removal_hazard(checkout: Path) -> str:
    """Protect HQ attempts even before the checkout has a local run registry."""
    work = checkout.resolve()
    if (work / ".git").is_file():
        from agent_checkout_judgment import _read_git
        common = _read_git(work, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not common or Path(common).name != ".git":
            return "cannot verify HQ run location"
        history = Path(common).parent / ".moru/hq/runs"
    elif work.parent.name == "worktrees" and work.parent.parent.name == ".moru":
        history = work.parent.parent / "hq" / "runs"
    else:
        return ""
    terminal = {"done", "failed", "stopped", "superseded", "cancelled"}
    try:
        for status in history.glob("*/status.json"):
            try:
                row = json.loads(status.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            if not isinstance(row, dict):
                raise ValueError("HQ status")
            work_dir = row.get("workDir")
            if work_dir != str(work) and (work_dir or work.name != f"hq-{row.get('hqTaskId')}"):
                continue
            if row.get("state") not in terminal:
                return "it holds an unsettled HQ run"
            stamp = row.get("updatedAt") or row.get("finishedAt")
            if stamp:
                updated = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if datetime.now(timezone.utc) - updated > timedelta(minutes=30):
                    continue
            # ownerPid belongs to the shared dispatcher; only pid identifies this worker.
            pid = row.get("pid")
            if type(pid) is int and pid > 0:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    continue
                except PermissionError:
                    pass
                return "a live process owns this HQ worktree"
    except (OSError, ValueError, TypeError, AttributeError):
        return "HQ checkout activity could not be verified"
    return ""


def checkout_removal_hazard(checkout: Path, *, count_changes: bool = True) -> str:
    """Why deleting ``checkout`` would lose something, or "" when it would not.

    Two things are lost with a checkout and no branch keeps them: changes
    git has not committed (modified or untracked, not ignored) and a Moru run
    that is not yet settled. A branch that looks merged says nothing about
    either -- a task branch with no commits of its own sits at an ancestor of
    main from the moment it is created -- so neither is inferred from it.
    A status git cannot produce is no evidence of work, and stays silent.
    One exception: a run left interrupted, blocked or failed does not hold a
    clean checkout whose HEAD the remote integration branch already has.
    ``count_changes=False`` is for a checkout declared disposable, whose files
    are scratch by definition; its open run still counts.
    """

    if reason := hq_checkout_removal_hazard(checkout):
        return reason
    states = unsettled_run_states(checkout)
    if states and not (count_changes and _stale_run_on_merged_clean_checkout(checkout, states)):
        return f"it holds an unsettled Moru run ({', '.join(states)})"
    try:
        from agent_delivery_retention import DeliveryRetention
        if reason := DeliveryRetention.reason(checkout):
            return reason
    except (ImportError, AttributeError):
        return 'delivery inspection is unavailable; retain the checkout for inspection'
    if not count_changes:
        return ""
    try:
        status = subprocess.run(
            ["git", "-C", str(checkout), "status", "--porcelain=v1", "--untracked-files=normal"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if status.returncode == 0 and status.stdout.strip():
        return "it has uncommitted or untracked changes"
    return ""


def _stale_run_on_merged_clean_checkout(checkout: Path, states: list[str]) -> bool:
    """True when the only open runs are stale and git keeps everything: the checkout is clean and its HEAD is
    already in the remote integration branch. A running, paused or claiming run, an unreadable registry, local
    changes, or a HEAD the remote does not have keep the checkout."""
    if not set(states) <= STALE_RUN_STATES:
        return False

    def git(*args: str) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(["git", "-C", str(checkout), *args], check=False,
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None

    status = git("status", "--porcelain=v1", "--untracked-files=normal")
    if status is None or status.returncode != 0 or status.stdout.strip():
        return False
    ref = default_integration_ref(checkout)
    return bool(ref and ref.startswith("refs/remotes/origin/") and is_ancestor(checkout, "HEAD", ref))


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except OSError:
        return None
