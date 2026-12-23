"""Find attested pre-commit checks in registered worktrees of the same repo."""

from __future__ import annotations

from copy import copy
from pathlib import Path
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


def _parse_worktree_roots(listing: bytes) -> list[Path] | None:
    # Only Git can select source worktrees. Bound the list before resolving any path.
    roots = []
    for part in listing.split(b'\0'):
        if part.startswith(b'worktree '):
            root = Path(part[9:].decode())
            if len(roots) == 64 or not root.is_absolute() or '..' in root.parts:
                return None
            roots.append(root)
    return [root.resolve() for root in roots if not root.is_symlink()]


def _same_inputs(left, right) -> bool:
    # JSON booleans must not match integer limits or permission bits.
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_inputs(value, right[key]) for key, value in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_inputs(a, b) for a, b in zip(left, right))
    return left == right


def _matching_candidate_indices(current: dict, entries: list[tuple[Path, Path, dict]]) -> list[int]:
    # Native matching can narrow a batch, never authorize reuse on its own.
    indices = list(range(len(entries)))
    if 2 <= len(entries) <= 64 and NativeProbe.available():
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
            indices = reply["matched_indices"]
    ignored = {'project', 'head', 'scope', 'paths', 'base'}
    if not isinstance(current.get('base'), str) or not current['base'] or not isinstance(current.get('files'), dict):
        return []
    expected = {k: v for k, v in current.items() if k not in ignored}
    matched: list[int] = []
    for index in indices:
        root, _path, snapshot = entries[index]
        if snapshot.get('project') != str(root) or snapshot.get('scope') != 'working-tree':
            continue
        if snapshot.get('head') != current['base']:
            continue
        # Empty paths means the whole diff; partial reviews cannot
        # authorize omitted files just because their bytes were hashed.
        paths = snapshot.get('paths')
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            continue
        if paths and sorted(paths) != sorted(current['files']):
            continue
        if not _same_inputs({k: v for k, v in snapshot.items() if k not in ignored}, expected):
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
                if path.parent.is_symlink() or path.is_symlink():
                    continue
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
