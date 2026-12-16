"""Find attested pre-commit checks in registered worktrees of the same repo."""

from __future__ import annotations

from copy import copy
from pathlib import Path
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


def _parse_worktree_roots(listing: bytes) -> list[Path] | None:
    porcelain = listing.decode()
    if NativeProbe.available() and len(porcelain) <= 256 * 1024:
        reply = NativeProbe.request("--completion-probe", "review-integration-reuse-match", {
            "mode": "parse-worktrees",
            "porcelain": porcelain,
        })
        if (
            type(reply) is dict
            and set(reply) == {"too_many", "roots"}
            and type(reply["too_many"]) is bool
            and type(reply["roots"]) is list
            and all(type(item) is str for item in reply["roots"])
        ):
            if reply["too_many"]:
                return None
            return [Path(item).resolve() for item in reply["roots"]]
    roots = [Path(part[9:].decode()).resolve() for part in listing.split(b'\0') if part.startswith(b'worktree ')]
    return None if len(roots) > 64 else roots


def _matching_candidate_indices(current: dict, entries: list[tuple[Path, Path, dict]]) -> list[int]:
    if NativeProbe.available() and entries and len(entries) <= 64:
        reply = NativeProbe.request("--completion-probe", "review-integration-reuse-match", {
            "mode": "match-snapshots",
            "current": current,
            "candidates": [{"root": str(root), "snapshot": snapshot} for root, _path, snapshot in entries],
        })
        if (
            type(reply) is dict
            and set(reply) == {"matched_indices"}
            and type(reply["matched_indices"]) is list
            and all(type(i) is int and 0 <= i < len(entries) for i in reply["matched_indices"])
            and reply["matched_indices"] == sorted(set(reply["matched_indices"]))
        ):
            return reply["matched_indices"]
    ignored = {'project', 'head', 'scope', 'paths', 'base'}
    matched: list[int] = []
    for index, (root, _path, snapshot) in enumerate(entries):
        if snapshot.get('project') != str(root) or snapshot.get('scope') != 'working-tree':
            continue
        if snapshot.get('head') != current['base']:
            continue
        # Empty paths means the whole diff; partial reviews cannot
        # authorize omitted files just because their bytes were hashed.
        if snapshot.get('paths') and sorted(snapshot['paths']) != sorted(current['files']):
            continue
        if {k: v for k, v in snapshot.items() if k not in ignored} != {k: v for k, v in current.items() if k not in ignored}:
            continue
        matched.append(index)
    return matched


def reuse_committed_review(reuse, validate):
    """Reuse machine checks only; target review still owns authority and audit.

    owner: exact single-commit review matching; allowed imports: receipt reader
    and validator supplied by ReviewReuse; forbidden imports: gate mutation or
    external services; callers/tests: ReviewReuse and integration reuse tests;
    verification: immutable commit bytes plus original attestation and ledger.
    """
    try:
        listing = reuse.git(reuse.project, 'worktree', 'list', '--porcelain', '-z')
        roots = _parse_worktree_roots(listing)
        if roots is None:
            return None
        current = reuse.before
        entries: list[tuple[Path, Path, dict]] = []
        for root in roots:
            try:
                path = project_state_dir_target(root) / 'review-checks-latest.json'
                cached = reuse.read(path)
                snapshot = cached['snapshot']
                if isinstance(snapshot, dict):
                    entries.append((root, path, snapshot))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        for index in _matching_candidate_indices(current, entries):
            root, path, snapshot = entries[index]
            try:
                candidate = copy(reuse)
                candidate.project, candidate.state_dir, candidate.path = root, project_state_dir_target(root), path
                candidate.before, candidate.subject = snapshot, {'kind': 'working-tree'}
                checks = validate(candidate, require_fully_staged=False, require_commit_route=False)
                if checks is not None:
                    reuse.reused = candidate.reused
                    return checks
            except (OSError, ValueError, TypeError, KeyError):
                continue
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        pass
    return None
