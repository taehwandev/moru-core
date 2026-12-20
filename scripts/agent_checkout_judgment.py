"""Shared commit-retirement judgment; reads Git and bound run evidence only.

Owner: integration and named discard admission; allowed imports: stdlib and
runtime evidence reader; forbidden imports: mutation or approval creation.
Callers: checkout removal, HQ retirement, delivery cleanup. Tests: checkout removal.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path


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


def retirement_allowed(root: Path, tip: str, base: str, *, branch: str = '',
                       run_id: str = '', session: dict | None = None) -> bool:
    """Require ancestry, complete patch equivalence, or a bound named discard."""
    head = _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
    integration = _read_git(root, 'rev-parse', '--verify', base + '^{commit}')
    if not head or not integration:
        return False
    if is_ancestor(root, head, integration):
        return True
    # Git cherry omits merges, whose conflict resolutions may contain unique work.
    merges = _read_git(root, 'rev-list', '--merges', f'{integration}..{head}')
    patches = _read_git(root, 'cherry', integration, head)
    if merges == '' and patches and all(line.startswith('- ') for line in patches.splitlines()):
        return True
    if not branch and not run_id:
        return False
    from agent_runtime_session import resolve_runtime_evidence, runtime_session
    from agent_run_states import ACTIVE_RUN_STATES
    try:
        identity = session if session is not None else runtime_session()
        if not identity.get('session_id'):
            return False
        path = resolve_runtime_evidence(root, identity, ACTIVE_RUN_STATES)
        if path is None:
            return False
        record = json.loads(path.read_text(encoding='utf-8'))
        classification = record['route']['request_classification']['intent_envelope']
        if (classification.get('authority') != 'envelope'
                or classification.get('effective_effect') != 'destructive'
                or classification.get('schema_valid') is not True
                or classification.get('failures') != []):
            return False
        # Explicit, whole-line directives in the approved request avoid substring
        # matches, negated instructions, and incidental mentions of another ref.
        lines = set(record['request_intake']['request'].splitlines())
        return bool((branch and f'Discard branch {branch}' in lines)
                    or (run_id and f'Discard run {run_id}' in lines))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
