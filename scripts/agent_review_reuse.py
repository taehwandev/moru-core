"""Derived reuse of machine review checks; attestation and ledger own proof."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_execution_capsule_state import atomic_write_json
from agent_gate_evidence import gate_evidence_path_for_preflight
from agent_review_attestation import ReviewAttestation, _attestation_id, _record_shape_failures
from agent_route_state import route_fingerprint
from support.bounded_git import run_git
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths
from support.stage_timing import stage
from agent_review_integration_reuse import reuse_committed_review
from agent_review_scope_inputs import scoped_review_binding, scoped_review_digest


# A file whose last change is this close to the moment it was hashed is "racy"
# in Git's sense: a later write could land in the same timestamp tick and leave
# every stat field unchanged. Such files are never memoized. Two seconds covers
# the coarsest common timestamp granularity (FAT) with room to spare.
RACY_WINDOW_NS = 2_000_000_000


class _SnapshotGitReadFailure(ValueError):
    def __init__(self, operation: str, returncode: int):
        super().__init__('review snapshot unavailable')
        allowed = {'rev-parse', 'rev-list', 'status', 'diff', 'ls-files'}
        self.operation = operation if operation in allowed else 'local-read'
        self.returncode = returncode


class ReviewReuse:
    """Cache structure/workflow checks for identical reviewed bytes.

    Owner: derived review acceleration. Imports: filesystem, Git reads and
    attestation/ledger readers. No authority, gate mutation, or test execution.
    Callers/tests: agent_review_hook and test_agent_review_reuse.
    """

    def __init__(self, args: Any, paths: list[str], subject: dict[str, Any]):
        self.args, self.paths, self.subject = args, paths, subject
        self.project, self.rules = args.project.resolve(), args.rules.resolve()
        self.state_dir = project_state_dir_target(self.project)
        self.evidence = args.evidence or self.state_dir / 'preflight.json'
        self.path = self.state_dir / 'review-checks-latest.json'
        # complete() captures again to prove nothing moved while the hook ran.
        # Rules and checker files are ~1100 unchanged reads the second time, so
        # it reuses their hashes while every stat field still matches.
        self.hash_memo: dict[tuple[Any, ...], dict[str, Any]] = _load_persistent_hash_memo()
        self._memo_initial_size = len(self.hash_memo)
        self.capture_failure: dict[str, Any] | None = None
        self.before = self.capture()
        if len(self.hash_memo) > self._memo_initial_size:
            _save_persistent_hash_memo(self.hash_memo)
            self._memo_initial_size = len(self.hash_memo)
        self.reused: dict[str, Any] | None = None

    @staticmethod
    def digest(value: Any) -> str:
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()

    @staticmethod
    def read(path: Path) -> dict[str, Any]:
        if path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError('oversized review receipt')
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError('invalid review receipt')
        return value

    @staticmethod
    def git(project: Path, *args: str) -> bytes:
        result = run_git(['git', *args], cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            raise _SnapshotGitReadFailure(args[0] if args else 'local-read', result.returncode)
        return result.stdout

    def capture(self) -> dict[str, Any] | None:
        with stage('review_snapshot'):
            self.capture_failure = None
            return _capture(self)

    def load(self, *, require_fully_staged: bool = True, require_commit_route: bool = True) -> dict[str, Any] | None:
        with stage('review_reuse_lookup'):
            return _load(self, require_fully_staged=require_fully_staged, require_commit_route=require_commit_route)

    @classmethod
    def publication_candidate(cls, evidence: Path) -> dict[str, Any] | None:
        """Describe exact prior review coverage before publication staging.

        The result is advisory. The review hook still performs its staged-scope
        and drift checks after staging; any mismatch falls back to full review.
        """
        return _publication_candidate(cls, evidence)

    def complete(self, checks: dict[str, Any], failures: list[str]) -> None:
        _complete_reuse(self, checks, failures)

    def publish(self, checks: dict[str, Any]) -> None:
        if not checks.get('review_checks') or self.before is None:
            return
        try:
            # This is a derived cache, not current-run proof. complete() already
            # checked stability; a later change makes the consumer snapshot miss.
            attestation = self.read(ReviewAttestation.path(self.evidence))
            if attestation.get('review_checks') != checks['review_checks']:
                return
            atomic_write_json(self.path, {
                'schema_version': 2, 'snapshot': self.before,
                'checks': _reusable_checks(checks),
                'evidence': self.evidence.resolve().relative_to(self.state_dir.resolve()).as_posix(),
                'attestation_id': attestation['attestation_id'],
            })
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            pass


def _publication_candidate(
    reuse_type: type[ReviewReuse],
    evidence: Path,
) -> dict[str, Any] | None:
    try:
        preflight = reuse_type.read(evidence)
        if ((preflight.get('route') or {}).get('command') not in {'commit', 'git_commit'}
                and not (preflight.get('work') or {}).get('previous_action')):
            return None
        project = Path(preflight['project']).resolve()
        rules = Path(preflight['rules']).resolve()
        state_dir = project_state_dir_target(project)
        evidence.resolve().relative_to((state_dir / 'runs').resolve())
        cached = reuse_type.read(state_dir / 'review-checks-latest.json')
        snapshot = cached.get('snapshot')
        if not isinstance(snapshot, dict):
            return None
        paths = snapshot.get('paths')
        limits = snapshot.get('limits')
        if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
            return None
        expected_limits = {
            'max_source_file_lines', 'max_function_lines',
            'max_added_lines', 'max_changed_paths',
        }
        if not isinstance(limits, dict) or set(limits) != expected_limits:
            return None
        args = SimpleNamespace(
            project=project,
            rules=rules,
            evidence=evidence,
            review_scope=snapshot.get('scope', 'working-tree'),
            **limits,
        )
        reuse = reuse_type(args, paths, {'kind': 'working-tree'})
        if reuse.load(require_fully_staged=False) is None or reuse.before is None:
            return None
        return {
            'scope': reuse.before['scope'],
            'changed_paths': sorted(reuse.before['files']),
            'limits': dict(limits),
            'review_input': dict((cached.get('checks') or {}).get('review_input') or {}),
        }
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _complete_reuse(reuse: ReviewReuse, checks: dict[str, Any], failures: list[str]) -> None:
    if reuse.before is None:
        return
    after = reuse.capture()
    if not _try_native_snapshot_stability(reuse.before, after, reuse.capture_failure, checks, failures):
        if after != reuse.before:
            checks['review_snapshot_stability'] = {
                'status': 'FAIL',
                'snapshot_available': after is not None,
                'changed_fields': sorted(
                    key for key in reuse.before if after is not None and reuse.before[key] != after.get(key)
                ),
            }
            if after is None:
                if reuse.capture_failure:
                    checks['review_snapshot_stability']['cause'] = dict(reuse.capture_failure)
                failures.append('review snapshot unavailable after checks; byte stability cannot be verified'
                                + _snapshot_failure_suffix(reuse.capture_failure))
            else:
                fields = ', '.join(checks['review_snapshot_stability']['changed_fields'])
                failures.append(f'reviewed bytes changed while the review hook was running (changed fields: {fields})')
            return
    elif after != reuse.before:
        return
    if failures:
        return
    if reuse.before.get('scope') == 'pathspec' and reuse.paths:
        closing = scoped_review_binding(reuse.project, reuse.paths, include_index=True)
        source = {key: value for key, value in closing.items() if key != 'index_sha256'}
        if reuse.digest(source) != reuse.before.get('scope_inputs'):
            failures.append('reviewed scoped inputs changed before attestation')
            return
        checks['scoped_review_inputs'] = reuse.digest(closing)
    results = _reusable_checks(checks)
    checks['review_checks'] = {
        'snapshot_sha256': reuse.digest(reuse.before), 'results_sha256': reuse.digest(results),
        'source_attestation': reuse.reused['attestation_id'] if reuse.reused else '',
    }


def _try_native_snapshot_stability(
    before: dict[str, Any],
    after: dict[str, Any] | None,
    capture_failure: dict[str, Any] | None,
    checks: dict[str, Any],
    failures: list[str],
) -> bool:
    if not NativeProbe.available():
        return False
    reply = NativeProbe.request("--completion-probe", "hook-review-attestation-projection", {
        "kind": "snapshot_stability", "before": before, "after": after, "capture_failure": capture_failure,
    })
    if type(reply) is not dict:
        return False
    same = after == before
    if same:
        return reply == {"stable": True}
    if (
        set(reply) != {"stable", "review_snapshot_stability", "failure"}
        or reply["stable"] is not False
        or type(reply["review_snapshot_stability"]) is not dict
        or type(reply["failure"]) is not str or not reply["failure"]
    ):
        return False
    expected_changed = sorted(k for k in before if after is not None and before[k] != after.get(k))
    stab = reply["review_snapshot_stability"]
    if (
        stab.get("status") != "FAIL"
        or stab.get("snapshot_available") is not (after is not None)
        or stab.get("changed_fields") != expected_changed
    ):
        return False
    checks["review_snapshot_stability"] = stab
    failures.append(reply["failure"])
    return True


def inherit_publication_defaults(args: Any) -> None:
    """Carry attested changed-path limit and structure evidence into a reuse-eligible review."""
    evidence = getattr(args, 'evidence', None)
    if not isinstance(evidence, Path):
        return
    candidate = ReviewReuse.publication_candidate(evidence)
    if not isinstance(candidate, dict):
        return
    limits = candidate.get('limits') or {}
    cached_max_paths = limits.get('max_changed_paths')
    review_input = candidate.get('review_input') or {}
    cur_max = getattr(args, 'max_changed_paths', 25)
    cur_struct = str(getattr(args, 'structure_review_evidence', '') or '')
    cached_struct = str(review_input.get('structure_review_evidence') or '')
    if NativeProbe.available() and type(cur_max) is int and isinstance(limits, dict):
        reply = NativeProbe.request("--completion-probe", "hook-review-scope-rules", {
            "kind": "budget_override", "route_command": "", "max_changed_paths": cur_max,
            "repo_max_paths": None, "cached_limits": limits,
            "current_limits": {
                "max_source_file_lines": getattr(args, 'max_source_file_lines', 500),
                "max_function_lines": getattr(args, 'max_function_lines', 120),
                "max_added_lines": getattr(args, 'max_added_lines', 300),
            },
            "structure_review_evidence": cur_struct, "cached_structure_evidence": cached_struct,
        })
        if (
            type(reply) is dict
            and set(reply) == {"max_changed_paths", "small_change_path_cap", "structure_review_evidence"}
            and type(reply["max_changed_paths"]) is int
            and reply["small_change_path_cap"] is False
            and type(reply["structure_review_evidence"]) is str
            and (reply["max_changed_paths"] == cur_max or (
                cur_max == 25 and type(cached_max_paths) is int and cached_max_paths > 25
                and reply["max_changed_paths"] == cached_max_paths
                and getattr(args, 'max_source_file_lines', 500) == limits.get('max_source_file_lines', 500)
                and getattr(args, 'max_function_lines', 120) == limits.get('max_function_lines', 120)
                and getattr(args, 'max_added_lines', 300) == limits.get('max_added_lines', 300)
            ))
            and (not cur_struct.strip() or reply["structure_review_evidence"] == cur_struct)
            and (cur_struct.strip() or reply["structure_review_evidence"] == cached_struct.strip())
        ):
            if reply["max_changed_paths"] != cur_max:
                args.max_changed_paths = reply["max_changed_paths"]
            if not cur_struct.strip() and reply["structure_review_evidence"]:
                args.structure_review_evidence = reply["structure_review_evidence"]
            return
    if (
        getattr(args, 'max_changed_paths', 25) == 25
        and isinstance(cached_max_paths, int)
        and cached_max_paths > 25
        and getattr(args, 'max_source_file_lines', 500) == limits.get('max_source_file_lines', 500)
        and getattr(args, 'max_function_lines', 120) == limits.get('max_function_lines', 120)
        and getattr(args, 'max_added_lines', 300) == limits.get('max_added_lines', 300)
    ):
        args.max_changed_paths = cached_max_paths
    if not str(getattr(args, 'structure_review_evidence', '') or '').strip():
        cached_structure = str(review_input.get('structure_review_evidence') or '').strip()
        if cached_structure:
            args.structure_review_evidence = cached_structure


def _file_records(
    root: Path,
    paths: list[str],
    *,
    follow_rules: bool = False,
    memo: dict[tuple[Any, ...], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    records: dict[str, Any] = {}
    resolved_root = root.resolve()
    budget = [0, 0]

    def regular(path: Path, info: os.stat_result) -> dict[str, Any]:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('unsupported review file kind')
        budget[1] += info.st_size
        if budget[1] > 256 * 1024 * 1024:
            raise ValueError('review snapshot byte budget exceeded')
        # ctime is in the key because no caller can set it back: any write, or
        # a utime that restores mtime, moves it and so misses the memo.
        key = (str(path), info.st_dev, info.st_ino, info.st_mode, info.st_size,
               info.st_mtime_ns, info.st_ctime_ns)
        if memo is not None and key in memo:
            return dict(memo[key])
        hashed_at = time.time_ns()
        data = path.read_bytes()
        record = {'mode': '100755' if info.st_mode & 0o111 else '100644',
                  'permissions': stat.S_IMODE(info.st_mode), 'sha256': hashlib.sha256(data).hexdigest(),
                  'blob': hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()}
        if memo is not None and max(info.st_mtime_ns, info.st_ctime_ns) < hashed_at - RACY_WINDOW_NS:
            memo[key] = dict(record)
        return record

    if len(paths) > 10000:
        raise ValueError('review snapshot file budget exceeded')
    verified_parents: set[Path] = set()
    for relative in sorted(set(paths)):
        budget[0] += 1
        if budget[0] > 10000:
            raise ValueError('review snapshot file budget exceeded')
        path = root / relative
        if Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('foreign snapshot path')
        parent = path.parent
        if parent not in verified_parents:
            parent.resolve().relative_to(resolved_root)
            if _symlinked_parent(root, path):
                raise ValueError('symlinked review parent')
            verified_parents.add(parent)
        try:
            info = path.lstat()
        except FileNotFoundError:
            records[relative] = None
            continue
        if not (follow_rules and stat.S_ISLNK(info.st_mode)):
            records[relative] = regular(path, info)
            continue
        target = path.resolve(strict=True)
        target_relative = target.relative_to(resolved_root).as_posix()
        contents = {}
        pending = [target]
        while pending:
            candidate = pending.pop()
            budget[0] += 1
            if budget[0] > 10000:
                raise ValueError('review snapshot file budget exceeded')
            metadata = candidate.lstat()
            key = candidate.relative_to(target).as_posix()
            if stat.S_ISDIR(metadata.st_mode):
                contents[key] = {'directory': stat.S_IMODE(metadata.st_mode)}
                for child in candidate.iterdir():
                    if child.name == '__pycache__' or child.suffix in {'.pyc', '.pyo'}:
                        continue
                    if len(pending) + budget[0] >= 10000:
                        raise ValueError('review snapshot file budget exceeded')
                    pending.append(child)
            else:
                # Nested links are refused; there is no recursive alias graph.
                contents[key] = regular(candidate, metadata)
        records[relative] = {'link': os.readlink(path), 'target': target_relative,
                             'permissions': stat.S_IMODE(info.st_mode), 'contents': contents}
    return records


_PERSISTENT_MEMO_LIMIT = 6000


def _persistent_memo_path() -> Path:
    from support.global_state import global_state_dir

    return global_state_dir() / 'cache' / 'review-hash-memo.json'


def _load_persistent_hash_memo() -> dict[tuple[Any, ...], dict[str, Any]]:
    if os.environ.get('MORU_NO_HASH_MEMO', '').strip() == '1':
        return {}
    path = _persistent_memo_path()
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, list):
            return {}
        memo: dict[tuple[Any, ...], dict[str, Any]] = {}
        for item in raw:
            if isinstance(item, list) and len(item) == 2 and isinstance(item[0], list) and len(item[0]) == 7 and isinstance(item[1], dict):
                memo[tuple(item[0])] = item[1]
        return memo
    except (OSError, ValueError, TypeError):
        return {}


def _save_persistent_hash_memo(memo: dict[tuple[Any, ...], dict[str, Any]]) -> None:
    if os.environ.get('MORU_NO_HASH_MEMO', '').strip() == '1':
        return
    try:
        path = _persistent_memo_path()
        items = list(memo.items())[-_PERSISTENT_MEMO_LIMIT:]
        atomic_write_json(path, [[list(k), v] for k, v in items])
    except (OSError, ValueError, TypeError):
        pass


def _symlinked_parent(root: Path, path: Path) -> bool:
    """Whether a directory between ``root`` (exclusive) and ``path`` is a symlink.

    ``path`` is ``root / relative`` with no ``..`` and no absolute part, so its
    lexical ancestors reach ``root`` exactly. Walking up to it checks the same
    directories as testing ``root in parent.parents`` for each ancestor, in one
    pass instead of rebuilding every ancestor chain for every file.
    """
    parent = path.parent
    while parent != root and parent != parent.parent:
        if parent.is_symlink():
            return True
        parent = parent.parent
    return False


def _snapshot_failure_cause(error: BaseException) -> dict[str, Any]:
    if isinstance(error, _SnapshotGitReadFailure):
        return {'kind': 'git_read_failed', 'operation': error.operation, 'returncode': error.returncode}
    if isinstance(error, OSError):
        return {'kind': 'filesystem_read_failed', 'errno': error.errno or 0}
    return {'kind': 'invalid_snapshot_state', 'exception_type': type(error).__name__}


def _snapshot_failure_suffix(cause: dict[str, Any] | None) -> str:
    if not cause:
        return ''
    if cause['kind'] == 'git_read_failed':
        return f" (local Git {cause['operation']} exited {cause['returncode']})"
    if cause['kind'] == 'filesystem_read_failed':
        return f" (filesystem read failed with errno {cause['errno']})"
    return f" (invalid snapshot state: {cause['exception_type']})"


_ORIG_RUN_GIT = run_git
_ORIG_FILE_RECORDS = _file_records


def _native_reuse_enabled() -> bool:
    return (
        NativeProbe.available()
        and run_git is _ORIG_RUN_GIT
        and _file_records is _ORIG_FILE_RECORDS
        and RACY_WINDOW_NS == 2_000_000_000
    )


def _capture(reuse: ReviewReuse) -> dict[str, Any] | None:
    kind = reuse.subject.get('kind')
    if kind not in {'working-tree', 'commit-range'}:
        return None
    if _native_reuse_enabled() and type(reuse).git is ReviewReuse.git:
        scope = getattr(reuse.args, 'review_scope', 'working-tree')
        memo_path = None if os.environ.get('MORU_NO_HASH_MEMO', '').strip() == '1' else str(_persistent_memo_path())
        reply = NativeProbe.request('--completion-probe', 'review-reuse-capture', {
            'project': str(reuse.project),
            'rules': str(reuse.rules),
            'checker_dir': str(Path(__file__).resolve().parent),
            'subject': reuse.subject,
            'scope': scope,
            'paths': list(reuse.paths),
            'python': sys.version,
            'limits': {name: getattr(reuse.args, name, default) for name, default in (
                ('max_source_file_lines', 500), ('max_function_lines', 120),
                ('max_added_lines', 300), ('max_changed_paths', 25),
            )},
            'memo_path': memo_path,
        })
        if isinstance(reply, dict) and 'snapshot' in reply:
            snap = reply['snapshot']
            if isinstance(snap, dict):
                return snap
            if snap is None:
                failure = reply.get('failure')
                if isinstance(failure, dict):
                    reuse.capture_failure = failure
                return None
    try:
        scope = getattr(reuse.args, 'review_scope', 'working-tree')
        scoped = kind == 'working-tree' and scope == 'pathspec' and bool(reuse.paths)
        selected = reuse.paths if scoped else []
        head = reuse.git(reuse.project, 'rev-parse', '--verify', 'HEAD').decode().strip()
        if kind == 'commit-range':
            base = reuse.subject['base_sha']
            if head != reuse.subject['head_sha'] or reuse.git(reuse.project, 'status', '--porcelain'):
                return None
            if reuse.git(reuse.project, 'rev-list', '--parents', '-n', '1', head).decode().split() != [head, base]:
                return None
            names = reuse.git(reuse.project, 'diff', '--name-only', '-z', '--no-renames', base, head, '--')
        else:
            names = reuse.git(reuse.project, 'diff', '--name-only', '-z', '--no-renames', 'HEAD', '--', *selected)
        names += reuse.git(reuse.project, 'ls-files', '--others', '--exclude-standard', '-z', '--', *selected)
        changed = sorted(set(os.fsdecode(p) for p in names.split(b'\0') if p))
        files = _file_records(reuse.project, changed)
        staged = set(reuse.git(reuse.project, 'diff', '--cached', '--name-only', '-z', '--no-renames', 'HEAD', '--', *selected).split(b'\0'))
        index = reuse.git(reuse.project, 'ls-files', '--stage', '-z')
        indexed = set()
        for entry in index.split(b'\0'):
            if not entry:
                continue
            metadata, name = entry.split(b'\t', 1)
            indexed.add(name)
            mode, oid, stage = metadata.decode().split()
            if stage != '0':
                raise ValueError('unmerged review index')
            if name not in staged:
                continue
            record = files.get(os.fsdecode(name))
            if not record or record['mode'] != mode or record['blob'] != oid:
                raise ValueError('partially staged review bytes')
        if any(files.get(os.fsdecode(name)) is not None for name in staged - indexed if name):
            raise ValueError('staged deletion differs from working bytes')
        rules_names = reuse.git(reuse.rules, 'ls-files', '--cached', '--others', '--exclude-standard', '-z')
        memo = getattr(reuse, 'hash_memo', None)
        rules_files = _file_records(reuse.rules, [os.fsdecode(p) for p in rules_names.split(b'\0') if p],
                                    follow_rules=True, memo=memo)
        checker = Path(__file__).resolve().parent
        sources = ordered_paths(checker, "*.py", recursive=True)
        checker_files = _file_records(checker, [p.relative_to(checker).as_posix() for p in sources], memo=memo)
        binding = {'head': head, 'rules_head': reuse.git(reuse.rules, 'rev-parse', '--verify', 'HEAD').decode().strip()}
        if scoped:
            binding = {'scope_inputs': scoped_review_digest(reuse.project, selected)}
        return {
            **({'base': base} if kind == 'commit-range' else {}),
            'project': str(reuse.project), **binding, 'files': files,
            'scope': scope, 'paths': reuse.paths,
            'rules': str(reuse.rules),
            'rules_sha256': reuse.digest(rules_files), 'checker_sha256': reuse.digest(checker_files),
            'python': sys.version,
            'limits': {name: getattr(reuse.args, name, default) for name, default in (
                ('max_source_file_lines', 500), ('max_function_lines', 120),
                ('max_added_lines', 300), ('max_changed_paths', 25),
            )},
        }
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as error:
        reuse.capture_failure = _snapshot_failure_cause(error)
        return None


def _load(
    reuse: ReviewReuse,
    *,
    require_fully_staged: bool = True,
    require_commit_route: bool = True,
) -> dict[str, Any] | None:
    if reuse.before is None:
        return None
    if (
        reuse.subject.get('kind') != 'commit-range'
        and _native_reuse_enabled()
        and type(reuse).git is ReviewReuse.git
        and type(reuse).read is ReviewReuse.read
    ):
        reply = NativeProbe.request('--completion-probe', 'review-reuse-verify', {
            'project': str(reuse.project),
            'rules': str(reuse.rules),
            'state_dir': str(reuse.state_dir),
            'evidence': str(reuse.evidence),
            'cache_path': str(reuse.path),
            'before': reuse.before,
            'paths': list(reuse.paths),
            'require_fully_staged': require_fully_staged,
            'require_commit_route': require_commit_route,
        })
        if isinstance(reply, dict) and set(reply) == {'reused', 'attestation'}:
            cached, attestation = reply['reused'], reply['attestation']
            if cached is None and attestation is None:
                return None
            if (
                isinstance(cached, dict)
                and isinstance(attestation, dict)
                and not _record_shape_failures(attestation)
                and isinstance(cached.get('checks'), dict)
            ):
                reuse.reused = cached
                return cached['checks']
    try:
        current = reuse.read(reuse.evidence)
        command = (current.get('route') or {}).get('command')
        linked = bool((current.get('work') or {}).get('previous_action'))
        if require_commit_route and command not in {'commit', 'git_commit'} and not linked:
            return None
        if reuse.subject.get('kind') == 'commit-range':
            return reuse_committed_review(reuse, _load)
        needs_staging = require_fully_staged and not (
            linked and require_commit_route and command not in {'commit', 'git_commit'}
        )
        selected = reuse.paths if reuse.before.get('scope') == 'pathspec' else []
        if needs_staging and (
            reuse.git(reuse.project, 'diff', '--name-only', '-z', '--', *selected)
            or reuse.git(reuse.project, 'ls-files', '--others', '--exclude-standard', '-z', '--', *selected)
        ):
            return None
        cached = reuse.read(reuse.path)
        if set(cached) != {'schema_version', 'snapshot', 'checks', 'evidence', 'attestation_id'}:
            return None
        if cached['schema_version'] not in {1, 2} or cached['snapshot'] != reuse.before:
            return None
        source = (reuse.state_dir / cached['evidence']).resolve()
        source.relative_to(reuse.state_dir.resolve())
        attestation = reuse.read(ReviewAttestation.path(source))
        if _record_shape_failures(attestation) or _attestation_id(attestation) != cached['attestation_id']:
            return None
        if attestation['attestation_id'] != cached['attestation_id']:
            return None
        preflight = reuse.read(source)
        if linked and (
            (current.get('work') or {}).get('id') != (preflight.get('work') or {}).get('id', preflight.get('agent_run_id'))
            or not (current.get('runtime_session') or {}).get('session_id')
            or current.get('runtime_session') != preflight.get('runtime_session')
        ):
            return None
        if Path(preflight['project']).resolve() != reuse.project or Path(preflight['rules']).resolve() != reuse.rules:
            return None
        if attestation['preflight_evidence'] != {'path': cached['evidence'], 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}:
            return None
        if attestation['route_fingerprint'] != route_fingerprint(preflight['route']) or attestation['agent_run_id'] != preflight.get('agent_run_id'):
            return None
        receipt = attestation.get('review_checks') or {}
        if receipt.get('snapshot_sha256') != reuse.digest(reuse.before) or receipt.get('results_sha256') != reuse.digest(cached['checks']):
            return None
        ledger = reuse.read(gate_evidence_path_for_preflight(source))
        if ledger.get('preflight_evidence_sha256') != attestation['preflight_evidence']['sha256'] or ledger.get('route_fingerprint') != attestation['route_fingerprint']:
            return None
        if ledger.get('schema_version') != 1 or Path(ledger.get('preflight_evidence', '')).resolve() != source:
            return None
        entry = next((e for e in reversed(ledger.get('entries') or []) if e.get('gate') == 'review hook'), {})
        if entry.get('status') != 'SUCCESS' or entry.get('source') != 'review':
            return None
        if any((entry.get('fields') or {}).get(k) != v for k, v in ReviewAttestation.ledger_fields(attestation).items()):
            return None
        checks = cached['checks']
        expected = {'structure_review', 'workflow_validate'}
        if cached['schema_version'] == 2:
            expected.add('review_input')
        if set(checks) != expected or checks['structure_review'].get('failures') != [] or checks['workflow_validate'].get('returncode') != 0:
            return None
        reuse.reused = cached
        return checks
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _reusable_checks(checks: dict[str, Any]) -> dict[str, Any]:
    """Bind review narratives to the same attested digest as machine results."""
    return {
        **{name: checks[name] for name in ('structure_review', 'workflow_validate')},
        'review_input': {name: str(checks.get(name) or '') for name in (
            'code_review_evidence', 'docs_freshness_evidence',
            'structure_review_evidence', 'boundary_plan_evidence',
            'side_effect_audit_evidence',
        )},
    }
