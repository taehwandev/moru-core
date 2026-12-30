"""Commit an approved, finished sub run onto the target repository's default branch.

Owner: `agent_sub_run.py land --commit`. The HQ leader may not run Git itself, so this command carries the whole
step: it checks the recorded approval and the sub run's finished Moru run, commits what the checkout left
uncommitted, then fast-forwards (or merges) the primary checkout. An overlapping fast-forward uses the exact
checkout recovery path. It never pushes or rewrites history.
Allowed imports: standard library, agent_sub_run, and the read-only run registry and checkout judgment modules.
Forbidden imports: lifecycle writers, provider runtimes.
Callers/tests: agent_sub_run.main; tests/test_agent_land_commit.py.
Verification: python3 -m unittest tests.test_agent_land_commit.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import agent_sub_run as sub
from agent_checkout_judgment import default_integration_ref
from agent_integrate_ff import integrate
from agent_linked_checkout import require_quiet
from agent_run_states import SETTLED_RUN_STATES
from agent_state_read import read_json_object, registry_path

COMMIT_EFFECTS = frozenset({"git_write", "external_write", "destructive"})
# Commit and merge run the repository's own hooks, which may test or audit for minutes.
HOOKED_GIT_TIMEOUT = 600


def _run(cwd: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)


def _require_commit_approval(project: Path, lineage: list[str]) -> None:
    """The latest effect recorded on the request chain must cover a commit; a later, narrower one withdraws it."""
    paths = sub._processed_requests(sub._hq(project) / "sub-requests")
    found = {record["runId"]: record for record in map(sub._read, paths)
             if record and record.get("runId") in lineage and isinstance(record.get("approvedEffect"), str)}
    declared = [found[run]["approvedEffect"] for run in lineage if run in found]
    if not declared or declared[-1] not in COMMIT_EFFECTS:
        raise ValueError("this request has no recorded git_write approval, so nothing was committed; after the owner "
                         "approves the commit, send `followup --requested-effect git_write --approved-effect git_write`")


def _require_finished_run(work: Path, lineage: list[str]) -> None:
    runs = read_json_object(registry_path(work)).get("runs")
    if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
        raise ValueError("the sub run's checkout has no readable Moru run record; nothing was committed")
    unsettled = sorted({str(run.get("state")) for run in runs if run.get("state") not in SETTLED_RUN_STATES})
    if unsettled:
        raise ValueError(f"the sub run's checkout has a Moru run that is not finished ({', '.join(unsettled)}); "
                         "follow up so it finishes, then land again")
    if not any(run.get("state") == "completed" and run.get("hq_run_id") in lineage for run in runs):
        raise ValueError("no finished Moru run of this sub run vouches for its changes; nothing was committed")


def _require_target_ready(target: Path) -> None:
    branch = _run(target, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    ref = default_integration_ref(target)
    defaults = ({ref.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/")} if ref
                else {"main", "master", "trunk"})
    if branch not in defaults:
        raise ValueError(f"the project is on `{branch or 'a detached HEAD'}`, not its default branch "
                         f"({', '.join(sorted(defaults))}); nothing was committed")
    if _run(target, "rev-parse", "--quiet", "--verify", "MERGE_HEAD").returncode == 0:
        raise ValueError("the project has a merge in progress; nothing was committed")


def _commit_checkout(work: Path, message: str | None) -> None:
    """Commit what the sub run left uncommitted, on its own branch."""
    paths = sub._git(work, "ls-files", "-z", "--modified", "--others", "--exclude-standard",
                     "--", ".", ":(exclude).moru")
    if not paths and _run(work, "diff", "--cached", "--quiet").returncode == 0:
        return
    if not (message or "").strip():
        raise ValueError("the sub run left uncommitted changes; pass --message with the commit message")
    if paths:
        sub._git(work, "--literal-pathspecs", "add", "-A", "--pathspec-from-file=-",
                 "--pathspec-file-nul", stdin=paths)
    if sub._git(work, "diff", "--cached", "--name-only", "--", ".moru"):
        raise ValueError("the sub run staged `.moru/` state; nothing was committed")
    done = _run(work, "commit", "-m", message, timeout=HOOKED_GIT_TIMEOUT)
    if done.returncode != 0:
        raise RuntimeError(f"git commit failed in the sub run's checkout; the project is unchanged: "
                           f"{(done.stderr or done.stdout).strip()[:300]}")


def land_commit(project: Path, run_id: str, *, message: str | None = None, remove: bool = True) -> dict[str, Any]:
    """Bring a finished, commit-approved worktree sub run onto the target's default branch as commits."""
    landing = sub._landing_checkout(project, run_id)
    if "result" in landing:
        return landing["result"]
    target, work, branch = landing["target"], landing["work"], landing["branch"]
    lineage = sub._run_lineage(project, landing["runId"])
    _require_commit_approval(project, lineage)
    _require_finished_run(work, lineage)
    _require_target_ready(target)
    before = sub._git(target, "rev-parse", "HEAD").decode().strip()
    staged = _run(target, "diff", "--cached", "--quiet").returncode != 0
    dirty = _dirty_paths(target)
    if staged or dirty:
        staged_paths = sub._git(work, "diff", "--cached", "--no-renames", "--name-only", "-z")
        pending = _dirty_paths(work) | set(staged_paths.split(b"\0")[:-1])
        if pending:
            current = sub._git(work, "rev-parse", "HEAD").decode().strip()
            planned = pending | _integration_paths(target, before, current)
            if staged or _overlaps(dirty, planned):
                raise ValueError("staged changes or overlapping edits require an already committed task checkout")
    _commit_checkout(work, message)
    tip = sub._git(work, "rev-parse", "HEAD").decode().strip()
    if sub._git(target, "diff", "--name-only", f"{before}...{tip}", "--", ".moru"):
        raise ValueError("the sub run's commits carry `.moru/` state; the project is unchanged")
    files = sub._git(target, "diff", "--name-status", f"{before}...{tip}").decode().splitlines()
    mode = None
    if _run(target, "merge-base", "--is-ancestor", tip, before).returncode != 0:
        mode = "ff" if _run(target, "merge-base", "--is-ancestor", before, tip).returncode == 0 else "merge"
    if staged and mode != "ff":
        raise ValueError("staged changes require an exact linear fast-forward")
    recovery = _merge_checkout(target, work, before, tip, mode, message) if mode else None
    removed = False
    if remove:
        try:
            removed = sub._retire_landed_checkout(target, work, branch, tip, b"", owner=(project, landing["runId"]))
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            # The commit landed; a cleanup refusal keeps the checkout for later retirement.
            removed = False
        sub._sweep_archives(target)
    return {"runId": landing["runId"], "landed": mode is not None, "mode": mode,
            "commit": sub._git(target, "rev-parse", "HEAD").decode().strip(), "files": files,
            "worktreeRemoved": removed, **({"recoveryRef": recovery} if recovery else {})}


def _dirty_paths(root):
    return set(sub._git(root, "ls-files", "-z", "--modified", "--others", "--exclude-standard").split(b"\0")[:-1])


def _overlaps(dirty, changed):
    return any(path == other or path.startswith(other + b"/") or other.startswith(path + b"/")
               for path in dirty for other in changed)


def _integration_paths(target, before, tip):
    ends = [f"{before}...{tip}"]
    if before != tip and _run(target, "merge-base", "--is-ancestor", before, tip).returncode == 0:
        first = sub._git(target, "rev-list", "--first-parent", "--reverse", f"{before}..{tip}").splitlines()[0]
        ends.append(f"{before}..{first.decode()}")
    return {name for span in ends
            for name in sub._git(target, "diff", "--no-renames", "--name-only", "-z", span).split(b"\0")[:-1]}


def _merge_checkout(target, work, before, tip, mode, message):
    staged = _run(target, "diff", "--cached", "--quiet").returncode != 0
    dirty = _dirty_paths(target)
    if staged or (dirty and _overlaps(dirty, _integration_paths(target, before, tip))):
        if mode != "ff":
            raise ValueError("dirty overlapping changes require an exact linear fast-forward")
        require_quiet(work)
        return integrate(target, tip)
    how = ["--ff-only"] if mode == "ff" else ["--no-ff", "--no-edit", *(["-m", message] if message else [])]
    done = _run(target, "merge", "--no-autostash", "--no-overwrite-ignore", *how, tip, timeout=HOOKED_GIT_TIMEOUT)
    if done.returncode != 0:
        if _run(target, "rev-parse", "--quiet", "--verify", "MERGE_HEAD").returncode == 0:
            _run(target, "merge", "--abort")
        raise RuntimeError(f"the sub run's commits do not merge into the project: "
                           f"{(done.stderr or done.stdout).strip()[:300]}")
    return None
