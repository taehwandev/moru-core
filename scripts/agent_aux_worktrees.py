"""Owner: safe detached checkout reclamation.

Allowed imports: stdlib and read-only checkout/state readers.
Forbidden imports: scheduler mutation and provider execution.
Callers: HQ dispatcher; verification: test_agent_aux_worktrees.
"""
from agent_aux_poll import git_output as _git, poll_listing

if __name__ == '__main__':
    _listing = poll_listing()
    if _listing == '':
        print('[]')
        raise SystemExit(0)

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path

from agent_checkout_archive import PROVENANCE
from agent_checkout_judgment import default_integration_ref, integration_evidence
from agent_checkout_retirement import record_removal_attempt
from agent_repository_checkouts import checkout_removal_hazard
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe

_PREVIEW_THRESHOLD = 512


def _marker(work):
    return Path(_git(work, 'rev-parse', '--absolute-git-dir')) / 'moru-owner.json'


def record_owner(work, project, run_id):
    _marker(work).write_text(json.dumps({'project': str(project), 'run_id': run_id}), encoding='utf-8')


def _evidence(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('duplicate evidence key')
        return obj

    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError('unsafe evidence path')
    data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError('invalid evidence')
    return data


def _archived_registry(work, project):
    if project.parent != work.parent or project.name in {'', '.', '..'}:
        raise ValueError('owner is not a direct sibling')
    root = work.parent.parent / 'cleanup-archives'
    if root.resolve(strict=True) != root:
        raise ValueError('unsafe archive root')
    matches = []
    for item in root.iterdir():
        if not item.name.startswith(project.name + '-'):
            continue
        source = _evidence(item / PROVENANCE)
        if source.get('source') == project.name:
            tip = source.get('tip')
            if not isinstance(tip, str) or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', tip):
                raise ValueError('invalid archive provenance')
            matches.append(item / 'run-registry.json')
    if len(matches) != 1:
        raise ValueError('missing or ambiguous owner archive')
    return matches[0]


def _settled_owner(work):
    """Return a settled (project, run) binding, None for legacy, or False to retain."""
    marker = _marker(work)
    try:
        marker.lstat()
    except FileNotFoundError:
        return None
    owner = _evidence(marker)
    path, run_id = owner['project'], owner['run_id']
    if not isinstance(path, str) or not isinstance(run_id, str) or not run_id.strip():
        return False
    project = Path(path)
    if not project.is_absolute() or str(project) != path or project.resolve() != project:
        return False
    try:
        project.lstat()
    except FileNotFoundError:
        runs = _evidence(_archived_registry(work, project))['runs']
        try:
            project.lstat()
            return False  # Owner was recreated while reading the archive.
        except FileNotFoundError:
            pass
    else:
        runs = _evidence(project_state_dir_target(project) / 'run-registry.json')['runs']
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        return False
    matches = [run['state'] for run in runs if run['run_id'] == run_id]
    return (path, run_id) if matches in (['completed'], ['cancelled']) else False


def _walk_error(exc):
    raise exc


def _preview_mtime(work):
    result = NativeProbe.request("--completion-probe", "checkout-retirement", {"preview_mtime_root": str(work)})
    if not isinstance(result, dict) or set(result) != {"root", "seconds", "nanoseconds"}:
        return None
    seconds, ns = result["seconds"], result["nanoseconds"]
    if (result["root"] != str(work) or type(seconds) is not int or not -(1 << 63) <= seconds < (1 << 63)
            or type(ns) is not int or not 0 <= ns < 1_000_000_000):
        return None
    return seconds + ns * 1e-9


def _recent(work, cutoff, *, dry_run=False):
    # Avoid starting a probe for small trees or when Python already found a recent entry.
    remaining = _PREVIEW_THRESHOLD if dry_run is True else 0
    for root, dirs, files in os.walk(work, followlinks=False, onerror=_walk_error):
        for name in [*dirs, *files]:
            if (Path(root) / name).lstat().st_mtime > cutoff:
                return True
            if remaining:
                remaining -= 1
                if not remaining:
                    latest = _preview_mtime(work)
                    if latest is not None:
                        return latest > cutoff
    return work.stat().st_mtime > cutoff


def _cwd_paths():
    result = subprocess.run(['lsof', '-nP', '-d', 'cwd', '-Fn'], capture_output=True,
                            text=True, timeout=15)
    if result.returncode or result.stderr.strip():
        raise RuntimeError('process cwd inspection unavailable')
    return [Path(line[1:]).resolve() for line in result.stdout.splitlines() if line.startswith('n/')]


def _inspect(work, tip, minimum_age, *, dry_run=False):
    if _git(work, 'status', '--porcelain', '--untracked-files=all', '--ignored'):
        return 'dirty or ignored files', None
    if checkout_removal_hazard(work):
        return 'unsettled run or retained delivery', None
    if not integration_evidence(work, tip, default_integration_ref(work)):
        return 'HEAD is not merged into the default integration branch', None
    owner = _settled_owner(work)
    if owner is False:
        return 'owning run is unsettled', None
    if owner is None and _recent(work, time.time() - minimum_age, dry_run=dry_run):
        return 'recent modification', None
    if any(path == work or path.is_relative_to(work) for path in _cwd_paths()):
        return 'process cwd in use', None
    if dry_run:
        from agent_checkout_usage import checkout_busy
        if checkout_busy(work):
            return 'checkout in use or process inspection unavailable', None
    return '', owner


def _checkout_identity(work):
    pointer = work / '.git'
    if work.resolve(strict=True) != work or pointer.is_symlink() or not pointer.is_file():
        raise ValueError('unsafe checkout path')
    directory, link = work.stat(), pointer.stat()
    return (directory.st_dev, directory.st_ino, link.st_dev, link.st_ino, link.st_ctime_ns)


def _removal_guard(project, work, block, identity, owner):
    # Both the process scan and the attempt log can race a checkout switch.
    # Require the same detached registration, including its exact HEAD and
    # absence of lock/prune flags, before trusting the original merge proof.
    current = _git(project, 'worktree', 'list', '--porcelain', '-z')
    entries = [entry for entry in current.split('\0\0') if entry.startswith(f'worktree {work}\0')]
    if entries != [block] or _checkout_identity(work) != identity:
        return 'checkout changed during inspection'
    # Neither the owner marker in Git metadata nor its external run registry
    # appears in status. A different settled owner is a new checkout claim.
    if _settled_owner(work) != owner:
        return 'owning run changed during inspection'
    # Git would discard ignored data even without --force.
    if _git(work, 'status', '--porcelain', '--untracked-files=all', '--ignored'):
        return 'dirty or ignored files'
    return ''


def reclaim(project, minimum_age=7200, *, dry_run=False, only=None, require_local_owner=False):
    return _reclaim(project, minimum_age, dry_run, only, require_local_owner, None)


def _reclaim(path, minimum_age, dry_run, only, require_local_owner, listing):
    project = Path(path).resolve()
    root = project / '.moru' / 'worktrees'
    rows = []
    if not root.is_dir() or root.resolve() != root:
        return rows
    if listing is None or str(project) != path:
        listing = _git(project, 'worktree', 'list', '--porcelain', '-z')
    for block in listing.split('\0\0'):
        fields = block.split('\0')
        if not fields[0].startswith('worktree '):
            continue
        work = Path(fields[0][9:])
        if work.parent != root or 'detached' not in fields or (only is not None and work.name != only):
            continue
        reason = ''
        try:
            if work.resolve() != work or not work.is_dir() or any(
                field.startswith(('locked', 'prunable')) for field in fields
            ):
                reason = 'locked, missing or unsafe path'
            elif (len(fields) != 3 or fields[2] != 'detached'
                  or not re.fullmatch(r'HEAD [0-9a-f]{40}(?:[0-9a-f]{24})?', fields[1])):
                reason = 'unverified detached registration'
            else:
                identity = None if dry_run else _checkout_identity(work)
                reason, owner = _inspect(work, fields[1][5:], minimum_age, dry_run=dry_run)
                if not reason and require_local_owner and (not owner or owner[0] != str(project)):
                    reason = 'missing or foreign auxiliary owner'
            if not reason and not dry_run:
                record_removal_attempt(project, work, "unused integrated detached checkout", _git)
                reason = _removal_guard(project, work, block, identity, owner)
                if not reason and require_local_owner and checkout_removal_hazard(project, count_changes=False):
                    reason = 'owning checkout became active'
            if not reason and not dry_run:
                _git(project, 'worktree', 'remove', str(work))
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
            reason = 'safety check or removal failed'
        rows.append({'path': str(work), 'removed': not reason and not dry_run,
                     'kept': reason or ('eligible' if dry_run else '')})
    return rows


def nested_retention_reason(work):
    """Called only after a terminal HQ checkout passes identity, activity and integration checks."""
    directory = work / '.moru' / 'worktrees'
    if not os.path.lexists(directory):
        return ''
    if directory.resolve() != directory or not directory.is_dir():
        return 'unsafe nested worktree directory'
    for row in reclaim(work, require_local_owner=True):
        if not row['removed']:
            return 'nested worktree retained: ' + row['kept']
    # Never archive a live Git checkout, an unregistered directory or other private data.
    # rmdir also fails closed if another child appears after the scan.
    try:
        directory.rmdir()
    except OSError:
        return 'nested worktree directory still in use'
    return ''


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('--minimum-age', type=int, default=7200)
    parser.add_argument('--dry-run', action='store_true')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--create', metavar='NAME')
    actions.add_argument('--only', metavar='NAME', help='limit reclamation to one detached checkout, keeping archives')
    parser.add_argument('--base', default='main')
    parser.add_argument('--owner-project')
    parser.add_argument('--run-id')
    args = parser.parse_args()
    if args.minimum_age < 0:
        parser.error('minimum age must be nonnegative')
    if args.create:
        if not args.owner_project or not args.run_id or args.dry_run:
            parser.error('creation requires owner project and run id')
        project = Path(args.project).resolve()
        owner = Path(args.owner_project).resolve()
        registry = project_state_dir_target(owner) / 'run-registry.json'
        runs = json.loads(registry.read_text())['runs']
        if not any(run['run_id'] == args.run_id and run['state'] == 'running' for run in runs):
            parser.error('owner must be a running Moru run')
        root = project / '.moru' / 'worktrees'
        work = root / args.create
        if work.parent != root or work.resolve() != work:
            parser.error('creation requires a direct, canonical worktree name')
        root.mkdir(parents=True, exist_ok=True)
        _git(project, 'worktree', 'add', '--detach', str(work), args.base)
        record_owner(work, owner, args.run_id)
        print(work)
    else:
        print(json.dumps(_reclaim(args.project, args.minimum_age, args.dry_run, args.only, False, _listing)))
        if not args.dry_run and args.only is None:
            # The HQ tick reads the worktree rows above; archive retirement adds no output.
            try:
                from agent_retire_archives import retire_archives
                retire_archives(args.project)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
