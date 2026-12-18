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


def retirement_allowed(root: Path, tip: str, base: str, *, branch: str = '',
                       run_id: str = '', session: dict | None = None) -> bool:
    """Require ancestry, complete patch equivalence, or a bound named discard."""
    head = _read_git(root, 'rev-parse', '--verify', tip + '^{commit}')
    integration = _read_git(root, 'rev-parse', '--verify', base + '^{commit}')
    if not head or not integration:
        return False
    if _read_git(root, 'merge-base', '--is-ancestor', head, integration) == '':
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
