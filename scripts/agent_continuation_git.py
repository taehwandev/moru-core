"""One edit's Git observations inside the checkpoint transaction.

owner: continuation mutation snapshots; allowed imports: worktree fingerprint, bounded_git, stdlib;
forbidden imports: lifecycle actions, global read scopes, policy or state writers;
callers/tests: agent_continuation_checkpoint, test_agent_continuation_git;
verification: compare strong states, inject HEAD and content changes and count Git processes.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import NamedTuple

from agent_worktree_fingerprint import (
    MAX_CAPTURE_ATTEMPTS, _capture_status, _new_budget, _python_snapshot,
)
from support.bounded_git import GIT_STREAM_TIMEOUT_SECONDS, run_git


class MutationSnapshot(NamedTuple):
    states: tuple[dict[str, str], dict[str, str]]
    closing: bytes


def _root_reported(trace: bytes, root: Path) -> bool:
    """Require Git itself to identify the worktree, even with core.worktree overrides."""
    try:
        reports = [json.loads(line) for line in trace.splitlines() if b'"def_repo"' in line]
    except (ValueError, RecursionError):
        return False
    return (
        len(reports) == 1 and isinstance(reports[0], dict)
        and reports[0].get("event") == "def_repo" and reports[0].get("repo") == 1
        and reports[0].get("worktree") == str(root)
    )


def _status(root: Path) -> bytes | None:
    # Branch headers give the OID, not the top level. Ask the same process
    # for its Trace2 repository definition on a private pipe. Never log it.
    result = run_git(
        ["git", "status", "--porcelain=v2", "-z", "--untracked-files=all",
         "--branch", "--no-ahead-behind"],
        cwd=root, env={**os.environ, "GIT_TRACE2_EVENT": "1", "GIT_TRACE2_EVENT_NESTING": "0"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=GIT_STREAM_TIMEOUT_SECONDS,
    )
    if result.returncode:
        raise RuntimeError("cannot capture checkpoint Git status")
    if not _root_reported(result.stderr, root) or not result.stdout.startswith(b"# branch.oid "):
        return None
    return result.stdout


def mutation_snapshot(
    root: Path, opening: bytes | None, *, rules: Path | None = None,
) -> MutationSnapshot | None:
    for attempt in range(MAX_CAPTURE_ATTEMPTS):
        if attempt:
            opening = _status(root)
        if opening is None:
            return None
        head, snapshot = _python_snapshot(root, None, with_head=True, porcelain=opening)
        state = {"head": head, "worktree_fingerprint": snapshot.fingerprint,
                 "worktree_signature": snapshot.signature}
        shared = state
        if rules is not None and rules != root:
            observed = mutation_snapshot(rules, _status(rules))
            if observed is None:
                return None
            shared = observed.states[0]
        # The closing status brackets the immutable-OID diff and the rules
        # observation. A retry must replace the entire candidate, including
        # the porcelain records used to build the mutation sidecar.
        closing = _status(root)
        if closing is None:
            return None
        signature = hashlib.sha256()
        end = _capture_status(root, None, signature, _new_budget(), with_head=True, porcelain=closing)
        if end == head and signature.hexdigest() == snapshot.signature:
            return MutationSnapshot((state, shared), closing)
    raise RuntimeError("HEAD or worktree changed during execution-capsule fingerprint capture")


def opening_status(project: Path, rules: Path) -> bytes | None:
    """Leave subdirectories, non-Git workspaces and existing tracing to the general reader."""
    if any(key.startswith("GIT_TRACE2") for key in os.environ):
        return None
    if any(root != root.resolve() or not (root / ".git").exists() for root in (project, rules)):
        return None
    return _status(project)
