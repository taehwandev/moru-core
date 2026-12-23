"""Owner: safe detached checkout reclamation.

Allowed imports: stdlib and read-only checkout/state readers.
Forbidden imports: scheduler mutation and provider execution.
Callers: HQ dispatcher; verification: test_agent_aux_worktrees.
"""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from agent_checkout_judgment import default_integration_ref, integration_evidence
from agent_checkout_retirement import record_removal_attempt
from agent_repository_checkouts import checkout_removal_hazard
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe

_PREVIEW_THRESHOLD = 512


def _git(root, *args):
    return subprocess.check_output(
        ['git', '--no-optional-locks', '-C', str(root), *args],
        text=True, stderr=subprocess.PIPE, timeout=10,
    ).strip()


def _marker(work):
    return Path(_git(work, 'rev-parse', '--absolute-git-dir')) / 'moru-owner.json'


def record_owner(work, project, run_id):
    _marker(work).write_text(json.dumps({'project': str(project), 'run_id': run_id}), encoding='utf-8')


def _owner_finished(work):
    marker = _marker(work)
    if not marker.exists():
        return None
    owner = json.loads(marker.read_text())
    registry = project_state_dir_target(Path(owner['project'])) / 'run-registry.json'
    runs = json.loads(registry.read_text())['runs']
    return any(run['run_id'] == owner['run_id'] and run['state'] in
               {'completed', 'cancelled'} for run in runs)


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


def _reason(work, minimum_age, *, dry_run=False):
    if _git(work, 'status', '--porcelain', '--untracked-files=all', '--ignored'):
        return 'dirty or ignored files'
    if checkout_removal_hazard(work):
        return 'unsettled run or retained delivery'
    if not integration_evidence(work, 'HEAD', default_integration_ref(work)):
        return 'HEAD is not merged into the default integration branch'
    owner_finished = _owner_finished(work)
    if owner_finished is False:
        return 'owning run is unsettled'
    if owner_finished is None and _recent(work, time.time() - minimum_age, dry_run=dry_run):
        return 'recent modification'
    if any(path == work or path.is_relative_to(work) for path in _cwd_paths()):
        return 'process cwd in use'
    return ''


def reclaim(project, minimum_age=7200, *, dry_run=False):
    project = Path(project).resolve()
    root = project / '.moru' / 'worktrees'
    rows = []
    if not root.is_dir() or root.resolve() != root:
        return rows
    listing = _git(project, 'worktree', 'list', '--porcelain', '-z')
    for block in listing.split('\0\0'):
        fields = block.split('\0')
        if not fields[0].startswith('worktree '):
            continue
        work = Path(fields[0][9:])
        if work.parent != root or 'detached' not in fields:
            continue
        reason = ''
        try:
            if work.resolve() != work or not work.is_dir() or any(
                field.startswith(('locked', 'prunable')) for field in fields
            ):
                reason = 'locked, missing or unsafe path'
            else:
                reason = _reason(work, minimum_age, dry_run=dry_run)
            if not reason and not dry_run:
                record_removal_attempt(project, work, "unused integrated detached checkout", _git)
                _git(project, 'worktree', 'remove', str(work))
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
            reason = 'safety check or removal failed'
        rows.append({'path': str(work), 'removed': not reason and not dry_run,
                     'kept': reason or ('eligible' if dry_run else '')})
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('--minimum-age', type=int, default=7200)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--create', metavar='NAME')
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
        print(json.dumps(reclaim(args.project, args.minimum_age, dry_run=args.dry_run)))
        if not args.dry_run:
            # The HQ tick reads the worktree rows above; archive retirement adds no output.
            try:
                from agent_retire_archives import retire_archives
                retire_archives(args.project)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
