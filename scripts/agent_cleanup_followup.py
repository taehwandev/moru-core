"""Owner: carrying one approved cleanup binding into that run's own follow-up.

Moru Control preflights a follow-up under the first request id and passes neither
``approvedPath`` nor ``approvedDiscard``, so the new run would lose the grant. Only
the targets the previous run bound are carried, never more, and only while the
queued follow-up restates destructive approval for the same chain, checkout and
target. The gate still rechecks each target when it is used.
Allowed imports: stdlib and agent_cleanup_path. Forbidden imports: gate, mutation
and lifecycle writers. Callers/tests: agent_sub_run_preflight;
tests/test_agent_cleanup_followup.py.
Verification: python3 -m unittest tests.test_agent_cleanup_followup.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

from agent_cleanup_path import _git, validate_path

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _require(ok) -> None:
    if not ok:
        raise ValueError("cleanup follow-up binding is missing or inconsistent")


def _read(path: Path) -> dict:
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve(strict=True) == path)
    data = json.loads(path.read_text(encoding="utf-8"))
    _require(isinstance(data, dict))
    return data


def _queued_predecessor(project: Path, target: Path, work: Path, req_id: str) -> dict:
    """The unsettled run that exactly one queued destructive follow-up continues."""
    found = []
    folder = project / ".moru/hq/sub-requests"
    for path in folder.glob("subreq-*.json"):
        stem = path.name[:-len(".json")]
        if "." in stem or any((folder / f"{stem}.{end}.json").exists() for end in ("processed", "failed")):
            continue
        request = _read(path)
        previous = request.get("previousRunId")
        if not previous:
            continue
        _require(isinstance(previous, str) and _ID.fullmatch(previous))
        status = _read(project / ".moru/hq/runs" / previous / "status.json")
        if status.get("hqTaskId") != req_id:
            continue
        _require(request.get("reqId") == stem
                 and request.get("requestedEffect") == request.get("approvedEffect") == "destructive"
                 and request.get("targetRepo") in (None, str(target))
                 and status.get("runId") == previous and status.get("origin") == "lead_sub"
                 and not status.get("continuedBy") and status.get("workDir") == str(work)
                 and status.get("targetRepo") == str(target))
        found.append(status)
    _require(len(found) == 1)
    return found[0]


def _previous_binding(work: Path, core: str) -> tuple[dict, int]:
    """The previous run's own marker, backed by its destructive cleanup evidence."""
    _require(isinstance(core, str) and _ID.fullmatch(core))
    run = work / ".moru/runs" / core
    record, marker = _read(run / "preflight.json"), _read(run / "sub-run-binding.json")
    envelope = record["route"]["request_classification"]["intent_envelope"]
    _require(record["agent_run_id"] == marker.get("coreRunId") == core
             and record["project"] == marker.get("workDir") == str(work)
             and record["route"]["command"] == "cleanup"
             and not record.get("execution_mode", {}).get("read_only")
             and envelope["authority"] == "envelope" and envelope["schema_valid"] is True
             and envelope["failures"] == [] and envelope["effective_effect"] == "destructive")
    return marker, (run / "sub-run-binding.json").stat().st_mtime_ns


def _same_checkout(work: Path, bound_at: int) -> bool:
    link = work / ".git"
    # A newer link file means another checkout was created at this path after the approval.
    return work.resolve() == work and link.is_file() and not link.is_symlink() and link.stat().st_mtime_ns <= bound_at


def _same_path_target(root: Path, path: str, bound_at: int) -> bool:
    validate_path(path, "destructive", "cleanup", "worktree")
    target = Path(path)
    if not os.path.lexists(target) or target.resolve() != target:
        return False
    base = root / ".moru/worktrees"
    if target.is_relative_to(base):
        parts = target.relative_to(base).parts
        if len(parts) < 2 or not _same_checkout(base / parts[0], bound_at):
            return False
    # A regenerated cache directory stays covered; a file written since is a different record.
    return target.is_dir() or target.stat().st_mtime_ns <= bound_at


def _same_worktree(target: Path, path: str, bound: dict, bound_at: int) -> bool:
    work = Path(path)
    if work.parent != target / ".moru/worktrees":
        return False
    # Gone already: the entry only lets its integrated branch be removed at the bound tip.
    if not os.path.lexists(work):
        return True
    return (_same_checkout(work, bound_at)
            and _git(work, "symbolic-ref", "HEAD") == "refs/heads/" + bound["branch"]
            and _git(work, "rev-parse", "HEAD") == bound["head"])


def inherited_grant(project: Path, target: Path, work: Path, req_id: str | None,
                    effect: str, route: str, isolation: str, key: str) -> dict:
    """``{"approvedPath": path}``, ``{key: worktrees}`` or ``{}`` for this preflight."""
    if not req_id or not _ID.fullmatch(req_id) or (effect, route, isolation) != ("destructive", "cleanup", "worktree"):
        return {}
    try:
        previous = _queued_predecessor(project, target, work, req_id)
        marker, bound_at = _previous_binding(work, previous.get("coreRunId"))
        # The marker sits in the worker's checkout; the lead's own first request caps what it may carry.
        original = _read(project / ".moru/hq/sub-requests" / f"{req_id}.processed.json")
        path = marker.get("approvedPath")
        if path:
            same = path == original.get("approvedPath") and _same_path_target(target, path, bound_at)
            return {"approvedPath": path} if same else {}
        named = original.get("approvedDiscard") or []
        worktrees = {path: bound for path, bound in (marker.get(key) or {}).items()
                     if path in named and _same_worktree(target, path, bound, bound_at)}
        return {key: worktrees} if worktrees else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return {}
