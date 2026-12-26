"""Owner: safe detached checkout reclamation.

Allowed imports: stdlib and read-only checkout/state readers.
Forbidden imports: scheduler mutation and provider execution.
Callers: HQ dispatcher; verification: test_agent_aux_worktrees.
"""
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


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_aux_policy(operation, payload, expected):
    native = NativeProbe.request("--completion-probe", operation, payload)
    return native if isinstance(native, dict) and _same_json(native, expected) else expected


def _validate_provenance(sibling_ok, owner_name, source_val, tip_val, *, use_probe=True):
    if not sibling_ok or owner_name in {'', '.', '..'}:
        expected = {'valid': False, 'matched': False, 'error': 'owner is not a direct sibling'}
    elif source_val != owner_name:
        expected = {'valid': True, 'matched': False, 'error': None}
    elif not isinstance(tip_val, str) or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', tip_val):
        expected = {'valid': False, 'matched': False, 'error': 'invalid archive provenance'}
    else:
        expected = {'valid': True, 'matched': True, 'error': None}
    if not use_probe:
        return expected
    payload = {
        'kind': 'provenance', 'sibling_ok': bool(sibling_ok), 'owner_name': owner_name,
        'source': source_val if isinstance(source_val, str) else None,
        'tip': tip_val if isinstance(tip_val, str) else None,
    }
    return _exact_aux_policy('aux-worktree-owner-policy', payload, expected)


def _match_registry_runs(runs, run_id, mode):
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        return False
    if mode == 'settled':
        states = [run['state'] for run in runs if run['run_id'] == run_id]
        matched = states in (['completed'], ['cancelled'])
    else:
        matched = any(run['run_id'] == run_id and run['state'] == 'running' for run in runs)
    entries = [
        [run['run_id'] if isinstance(run['run_id'], str) else None,
         run['state'] if isinstance(run['state'], str) else None]
        for run in runs
    ]
    payload = {'kind': 'registry', 'mode': mode, 'run_id': run_id, 'entries': entries}
    return _exact_aux_policy('aux-worktree-owner-policy', payload, {'matched': matched})['matched']


def _classify_porcelain_block(fields, work, root, only, *, use_probe=True):
    parent_ok = work.parent == root
    only_ok = only is None or work.name == only
    is_cand = bool(fields and fields[0].startswith('worktree ') and parent_ok and 'detached' in fields and only_ok)
    resolved_same = work.resolve() == work if is_cand else False
    is_dir = work.is_dir() if is_cand else False
    if not is_cand:
        expected = {'candidate': False, 'reason': '', 'tip': None}
    elif not resolved_same or not is_dir or any(f.startswith(('locked', 'prunable')) for f in fields):
        expected = {'candidate': True, 'reason': 'locked, missing or unsafe path', 'tip': None}
    elif len(fields) != 3 or fields[2] != 'detached' or not re.fullmatch(r'HEAD [0-9a-f]{40}(?:[0-9a-f]{24})?', fields[1]):
        expected = {'candidate': True, 'reason': 'unverified detached registration', 'tip': None}
    else:
        expected = {'candidate': True, 'reason': '', 'tip': fields[1][5:]}
    if not use_probe:
        return expected
    payload = {
        'kind': 'porcelain_block', 'fields': list(fields), 'work_parent_matches': parent_ok,
        'only_matches': only_ok, 'work_is_dir': is_dir, 'work_resolved_same': resolved_same,
    }
    return _exact_aux_policy('aux-worktree-guard-policy', payload, expected)


def _cwd_in_use(work, paths, *, use_probe=True):
    in_use = any(path == work or path.is_relative_to(work) for path in paths)
    if not use_probe:
        return in_use
    payload = {'kind': 'in_use', 'work_parts': list(work.parts), 'cwd_paths_parts': [list(p.parts) for p in paths]}
    return _exact_aux_policy('aux-worktree-cwd-policy', payload, {'in_use': in_use})['in_use']


def _validate_cli(args, *, owner_running=None, work_parent_matches=None, work_resolved_same=None):
    error = None
    if args.minimum_age < 0:
        error = 'minimum age must be nonnegative'
    elif args.create and (not args.owner_project or not args.run_id or args.dry_run):
        error = 'creation requires owner project and run id'
    elif args.create and owner_running is False:
        error = 'owner must be a running Moru run'
    elif args.create and (work_parent_matches is False or work_resolved_same is False):
        error = 'creation requires a direct, canonical worktree name'
    payload = {
        'kind': 'validate_cli', 'minimum_age': args.minimum_age, 'create': args.create,
        'dry_run': bool(args.dry_run), 'has_owner_project': bool(args.owner_project),
        'has_run_id': bool(args.run_id), 'owner_running': owner_running,
        'work_parent_matches': work_parent_matches, 'work_resolved_same': work_resolved_same,
    }
    return _exact_aux_policy('aux-worktree-cli-policy', payload, {'valid': error is None, 'error': error})


def _format_reclaim_row(work, reason, dry_run, *, use_probe=True):
    expected = {'path': str(work), 'removed': not reason and not dry_run, 'kept': reason or ('eligible' if dry_run else '')}
    if not use_probe:
        return expected
    payload = {'kind': 'reclaim_row', 'path': str(work), 'reason': reason, 'dry_run': bool(dry_run)}
    return _exact_aux_policy('aux-worktree-cli-policy', payload, expected)


def _git(root, *args):
    return subprocess.check_output(
        ['git', '--no-optional-locks', '-C', str(root), *args],
        text=True, stderr=subprocess.PIPE, timeout=10,
    ).strip()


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


def _archive_index(owner, candidates, matches):
    index = matches[0] if len(matches) == 1 else None
    if not 1 <= len(candidates) <= 256:
        return index
    try:
        return _exact_aux_policy('aux-worktree-archive-select', {
            'owner': owner, 'candidates': candidates,
        }, {'index': index})['index']
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return index


def _archived_registry(work, project):
    sibling_ok = project.parent == work.parent and project.name not in {'', '.', '..'}
    if not sibling_ok:
        checked = _validate_provenance(False, project.name, None, None)
        raise ValueError(checked['error'] or 'owner is not a direct sibling')
    root = work.parent.parent / 'cleanup-archives'
    if root.resolve(strict=True) != root:
        raise ValueError('unsafe archive root')
    matches, candidates = {}, []
    items = (item for item in root.iterdir() if item.name.startswith(project.name + '-'))
    for position, item in enumerate(items):
        source = _evidence(item / PROVENANCE)
        checked = _validate_provenance(True, project.name, source.get('source'), source.get('tip'), use_probe=False)
        if not checked['valid']:
            raise ValueError(checked['error'])
        if checked['matched']:
            matches[position] = item / 'run-registry.json'
        # Unrelated provenance cannot match and need not cross the probe boundary.
        if len(candidates) <= 256:  # Keep one overflow sentinel for Python-only selection.
            candidates.append([project.name, source['tip']] if checked['matched'] else [None, None])
    index = _archive_index(project.name, candidates, list(matches))
    if index is None:
        raise ValueError('missing or ambiguous owner archive')
    return matches[index]


def _settled_owner(work):
    """Return a settled (project, run) binding, None for legacy, or False to retain."""
    marker = _marker(work)
    try:
        marker.lstat()
    except FileNotFoundError:
        return None
    owner = _evidence(marker)
    path, run_id = owner['project'], owner['run_id']
    path_ok = isinstance(path, str)
    project = Path(path) if path_ok else None
    is_abs = bool(project and project.is_absolute())
    canon_str = bool(project and str(project) == path)
    resolved_same = bool(project and is_abs and canon_str and project.resolve() == project)
    marker_ok = path_ok and isinstance(run_id, str) and bool(run_id.strip()) and is_abs and canon_str and resolved_same
    marker_payload = {
        'kind': 'marker', 'project': path if path_ok else None, 'run_id': run_id if isinstance(run_id, str) else None,
        'is_absolute': is_abs, 'canonical_str_match': canon_str, 'is_resolved_same': resolved_same,
    }
    if not _exact_aux_policy('aux-worktree-owner-policy', marker_payload, {'valid': marker_ok})['valid']:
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
    return (path, run_id) if _match_registry_runs(runs, run_id, 'settled') else False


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
    failed = bool(result.returncode or result.stderr.strip())
    raw_paths = [] if failed else [line[1:] for line in result.stdout.splitlines() if line.startswith('n/')]
    expected = {'ok': not failed, 'error': 'process cwd inspection unavailable' if failed else None, 'paths': raw_paths}
    payload = {'kind': 'parse_lsof', 'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
    parsed = _exact_aux_policy('aux-worktree-cwd-policy', payload, expected)
    if not parsed['ok']:
        raise RuntimeError(parsed['error'])
    return [Path(item).resolve() for item in parsed['paths']]


def _inspect(work, tip, minimum_age, *, dry_run=False):
    # Send only the observed prefix. Never run a later check after a blocker.
    checks = {}

    def verdict(reason, binding=None):
        if not dry_run:
            try:
                reason = _exact_aux_policy('aux-worktree-inspection', checks, {'reason': reason})['reason']
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
        return reason, binding

    checks['clean'] = not _git(work, 'status', '--porcelain', '--untracked-files=all', '--ignored')
    if not checks['clean']:
        return verdict('dirty or ignored files')
    checks['safe'] = not checkout_removal_hazard(work)
    if not checks['safe']:
        return verdict('unsettled run or retained delivery')
    checks['merged'] = bool(integration_evidence(work, tip, default_integration_ref(work)))
    if not checks['merged']:
        return verdict('HEAD is not merged into the default integration branch')
    owner = _settled_owner(work)
    checks['owner_ok'] = owner is not False
    if not checks['owner_ok']:
        return verdict('owning run is unsettled')
    checks['age_ok'] = owner is not None or not _recent(work, time.time() - minimum_age, dry_run=dry_run)
    if not checks['age_ok']:
        return verdict('recent modification')
    checks['cwd_free'] = not _cwd_in_use(work, _cwd_paths(), use_probe=not dry_run)
    if not checks['cwd_free']:
        return verdict('process cwd in use')
    return verdict('', owner)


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
    id_ok = entries == [block] and _checkout_identity(work) == identity
    owner_ok = (_settled_owner(work) == owner) if id_ok else True
    dirty = bool(_git(work, 'status', '--porcelain', '--untracked-files=all', '--ignored')) if (id_ok and owner_ok) else False
    reason = ('checkout changed during inspection' if not id_ok else
              'owning run changed during inspection' if not owner_ok else
              'dirty or ignored files' if dirty else '')
    payload = {
        'kind': 'removal_guard', 'current_listing': current, 'work_path': str(work),
        'expected_block': block, 'identity_matches': id_ok, 'owner_matches': owner_ok, 'status_dirty': dirty,
    }
    return _exact_aux_policy('aux-worktree-guard-policy', payload, {'reason': reason})['reason']


def reclaim(project, minimum_age=7200, *, dry_run=False, only=None, require_local_owner=False):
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
        reason = ''
        try:
            classified = _classify_porcelain_block(fields, work, root, only, use_probe=not dry_run)
            if not classified['candidate']:
                continue
            reason = classified['reason']
            if not reason:
                identity = None if dry_run else _checkout_identity(work)
                reason, owner = _inspect(work, classified['tip'], minimum_age, dry_run=dry_run)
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
        rows.append(_format_reclaim_row(work, reason, dry_run, use_probe=not dry_run))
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
    checked = _validate_cli(args)
    if not checked['valid']:
        parser.error(checked['error'])
    if args.create:
        project = Path(args.project).resolve()
        owner = Path(args.owner_project).resolve()
        registry = project_state_dir_target(owner) / 'run-registry.json'
        runs = json.loads(registry.read_text())['runs']
        owner_running = _match_registry_runs(runs, args.run_id, 'running')
        checked = _validate_cli(args, owner_running=owner_running)
        if not checked['valid']:
            parser.error(checked['error'])
        root = project / '.moru' / 'worktrees'
        work = root / args.create
        checked = _validate_cli(args, owner_running=True, work_parent_matches=work.parent == root,
                                work_resolved_same=work.resolve() == work)
        if not checked['valid']:
            parser.error(checked['error'])
        root.mkdir(parents=True, exist_ok=True)
        _git(project, 'worktree', 'add', '--detach', str(work), args.base)
        record_owner(work, owner, args.run_id)
        print(work)
    else:
        print(json.dumps(reclaim(args.project, args.minimum_age, dry_run=args.dry_run, only=args.only)))
        if not args.dry_run and args.only is None:
            # The HQ tick reads the worktree rows above; archive retirement adds no output.
            try:
                from agent_retire_archives import retire_archives
                retire_archives(args.project)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
