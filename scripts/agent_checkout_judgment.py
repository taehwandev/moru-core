"""Shared commit-retirement judgment; reads Git and bound run evidence only.

Owner: integration and named discard admission; allowed imports: stdlib and
runtime evidence reader; forbidden imports: mutation or approval creation.
Callers: checkout removal, HQ retirement, delivery cleanup. Tests: checkout removal.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


_LIST_DISCARD_DIRECTIVE = re.compile(
    r'(?:please\s+)?(?:discard|delete)(?:\s+(?:all|them|all of them|'
    r'(?:all\s+)?(?:these|the|listed)\s+branches))?[.!]*'
    r'|(?:(?:모두|전부|다|브랜치(?:를)?|목록의)\s+)*'
    r'(?:(?:정리|삭제)(?:\s*(?:해(?:\s*줘|주세요)?|부탁(?:합니다)?|하기))?'
    r'|(?:버려|지워)(?:\s*(?:줘|주세요))?)'
    r'(?:\s+좀)?(?:\s+제발)?[.!]*(?:\s+--\s+.*)?',
    re.IGNORECASE,
)


def _read_git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(['git', '--no-replace-objects', '-C', str(root), *args],
                                capture_output=True, text=True, timeout=15)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def default_integration_ref(root: Path) -> str | None:
    """Resolve the published default, or the local default in an offline repository."""
    remotes = _read_git(root, 'remote')
    if remotes is None:
        return None
    published = 'refs/remotes/origin/'
    refs = _read_git(root, 'for-each-ref', '--format=%(refname)', published)
    if refs is None:
        return None
    if 'origin' in remotes.splitlines() or refs:
        default = _read_git(root, 'symbolic-ref', '--quiet', published + 'HEAD')
        candidates = [default] if default and default.startswith(published) else [
            published + name for name in ('main', 'master', 'trunk')
        ]
    elif remotes:
        return None
    else:
        configured = _read_git(root, 'config', '--get', 'init.defaultBranch')
        candidates = ['refs/heads/' + name for name in
                      (configured, 'main', 'master', 'trunk') if name]
    return next((ref for ref in candidates if _read_git(root, 'rev-parse', '--verify',
                                                        ref + '^{commit}')), None)


def is_ancestor(root: Path, tip: str, integration: str | None) -> bool:
    return integration is not None and _read_git(
        root, 'merge-base', '--is-ancestor', tip, integration
    ) == ''


def integration_evidence(root: Path, tip: str, base: str | None) -> str | None:
    """Return the Git evidence that a tip's work is present in the integration ref."""
    head = _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
    integration = _read_git(root, 'rev-parse', '--verify', base + '^{commit}') if base else None
    if not head or not integration:
        return None
    if is_ancestor(root, head, integration):
        return 'ancestry'
    # Git cherry omits merges, whose conflict resolutions may contain unique work.
    merges = _read_git(root, 'rev-list', '--merges', f'{integration}..{head}')
    patches = _read_git(root, 'cherry', integration, head)
    if merges == '' and patches and all(line.startswith('- ') for line in patches.splitlines()):
        return 'patch equivalence'
    # A custom driver can discard branch content or execute arbitrary commands.
    drivers = _read_git(root, 'config', '--name-only', '--list')
    if drivers is None or any(key.startswith('merge.') and key.endswith('.driver')
                              for key in drivers.splitlines()):
        return None
    tree = _read_git(root, 'rev-parse', '--verify', integration + '^{tree}')
    if tree and _read_git(root, 'merge-tree', '--write-tree', integration, head) == tree:
        return 'unchanged merge tree'
    return None


def retirement_allowed(root: Path, tip: str, base: str, *, branch: str = '',
                       run_id: str = '', session: dict | None = None,
                       run_cwd: Path | None = None, branch_delete: bool = False) -> bool:
    """Require integration evidence or a bound named discard."""
    if integration_evidence(root, tip, base):
        return True
    if (not _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
            or not _read_git(root, 'rev-parse', '--verify', base + '^{commit}')):
        return False
    if not branch and not run_id:
        return False
    from agent_runtime_session import resolve_runtime_evidence, runtime_session
    from agent_run_states import ACTIVE_RUN_STATES
    try:
        identity = session if session is not None else runtime_session()
        if not identity.get('session_id'):
            return False
        project = root
        target_cleanup = False
        if run_cwd is not None:
            common_args = ('rev-parse', '--path-format=absolute', '--git-common-dir')
            common = _read_git(root, *common_args)
            if not common:
                return False
            if _read_git(run_cwd, *common_args) == common:
                top = _read_git(run_cwd, 'rev-parse', '--show-toplevel')
                if not top:
                    return False
                project = Path(top)
            else:
                # Only branch deletion can use a separate cleanup entry in
                # the target repository. Never consult the source repo's run.
                if not branch_delete or not branch or run_id:
                    return False
                target_cleanup = True
        path = resolve_runtime_evidence(project, identity, ACTIVE_RUN_STATES)
        if path is None:
            return False
        record = json.loads(path.read_text(encoding='utf-8'))
        cleanup = record['route'].get('command') == 'cleanup'
        if target_cleanup and not cleanup:
            return False
        classification = record['route']['request_classification']['intent_envelope']
        if (classification.get('authority') != 'envelope'
                or classification.get('effective_effect') != 'destructive'
                or classification.get('schema_valid') is not True
                or classification.get('failures') != []):
            return False
        lines = set(record['request_intake']['request'].splitlines())
        if ((branch and f'Discard branch {branch}' in lines)
                or (run_id and f'Discard run {run_id}' in lines)):
            return True
        # A list needs a separate affirmative directive in the same request.
        return bool(cleanup and branch and not run_id and branch in lines
                    and any(_LIST_DISCARD_DIRECTIVE.fullmatch(line.strip())
                            for line in lines - {branch}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
