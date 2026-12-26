"""Owner: owned worker process lifetime; allowed imports: stdlib/state reads.
Forbidden: retries, provider calls and scheduler writes. Caller: dispatch launch.
Tests: test_workflow_dispatch_process; verification: real-child cancellation.
"""
import os
import errno
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from agent_state_read import read_json_object, scheduler_path
from support.native_probe_transport import NativeProbe
from workflow_dispatch_execution import admit_execution

_GUARDIAN_BOOTSTRAP_ENV = {key: value for key, value in os.environ.items()
    if key in {'LC_ALL', 'LC_CTYPE', 'LANG', '__CF_USER_TEXT_ENCODING', 'HOME'}
    or key.startswith(('PYTHON', '_PYTHON'))}
_GUARDIAN_BOOTSTRAP_FLAGS = frozenset({'PYTHONUTF8', 'PYTHONCOERCECLOCALE',
    'PYTHONDONTWRITEBYTECODE', 'PYTHONNOUSERSITE'})
_GUARDIAN_BOOTSTRAP_KEYS = (
    'LC_ALL', 'LC_CTYPE', 'LANG', '__CF_USER_TEXT_ENCODING',
    'PYTHONUTF8', 'PYTHONCOERCECLOCALE', 'PYTHONDONTWRITEBYTECODE', 'PYTHONNOUSERSITE',
)
_GUARDIAN_RECEIPT_FIELDS = frozenset({'run_id', 'task_id', 'attempt', 'execution_id', 'state', 'returncode'})
_PAYLOAD_LIMIT = 2 * 1024 * 1024


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_guardian_policy(operation, payload, fallback):
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request('--completion-probe', operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def validate_guardian_profile(guardian, command, environment, state):
    """Pure fail-closed policy projection matching _guardian_command selection guards."""
    guardian_abs = isinstance(guardian, Path) and guardian.is_absolute()
    state_ok = _guardian_state_profile(state)
    cmd_ok = (type(command) in (list, tuple) and bool(command)
              and all(type(w) is str and '\0' not in w for w in command))
    env_is_map = type(environment) in (dict, type(os.environ))
    backend = environment.get('MORU_LAUNCHER_BACKEND', 'auto') if env_is_map else 'python'
    if type(backend) is not str:
        backend = 'python'
    fs_utf8 = sys.getfilesystemencoding().lower() == 'utf-8'
    has_site = any(name in sys.modules for name in ('sitecustomize', 'usercustomize'))
    disallowed_py = (
        any(type(k) is str and k.startswith(('PYTHON', '_PYTHON'))
            and k not in _GUARDIAN_BOOTSTRAP_FLAGS and os.environ[k] for k in os.environ)
        or (env_is_map and any(type(k) is str and k.startswith(('PYTHON', '_PYTHON'))
            and k not in _GUARDIAN_BOOTSTRAP_FLAGS and environment[k] for k in environment))
    )
    inherited = {k: _GUARDIAN_BOOTSTRAP_ENV.get(k) for k in (*_GUARDIAN_BOOTSTRAP_KEYS, 'HOME')}
    requested = ({k: environment.get(k) if type(environment.get(k)) is str else None
                  for k in (*_GUARDIAN_BOOTSTRAP_KEYS, 'HOME')} if env_is_map else {})
    if not guardian_abs:
        reason = 'relative_guardian'
    elif not state_ok:
        reason = 'invalid_state_profile'
    elif not cmd_ok:
        reason = 'invalid_command'
    elif backend not in ('auto', 'rust'):
        reason = 'backend_python'
    elif not fs_utf8 or has_site or disallowed_py:
        reason = 'unsupported_bootstrap_env'
    elif sys.platform == 'darwin' and not inherited.get('__CF_USER_TEXT_ENCODING'):
        reason = 'missing_darwin_encoding'
    else:
        no_user = requested.get('PYTHONNOUSERSITE') == '1'
        if not no_user and requested.get('HOME') != inherited.get('HOME'):
            reason = 'home_mismatch'
        elif any(requested.get(k) != inherited.get(k) for k in _GUARDIAN_BOOTSTRAP_KEYS
                 if not (no_user and k == 'PYTHONNOUSERSITE')):
            reason = 'bootstrap_env_mismatch'
        else:
            reason = None
    fallback = {'eligible': reason is None, 'reason': reason}
    if not env_is_map or not state_ok:
        return _exact_guardian_policy('dispatch-guardian-profile-validate', {
            'guardian_is_absolute': guardian_abs, 'fs_encoding_utf8': fs_utf8,
            'has_sitecustomize': has_site, 'platform': sys.platform, 'backend': backend,
            'inherited_env': inherited, 'requested_env': requested,
            'has_disallowed_python_env': disallowed_py,
            'state': state if type(state) is dict else None, 'command_valid': cmd_ok,
        }, fallback) if type(state) is dict and all(type(k) is str for k in state) else fallback
    return _exact_guardian_policy('dispatch-guardian-profile-validate', {
        'guardian_is_absolute': guardian_abs, 'fs_encoding_utf8': fs_utf8,
        'has_sitecustomize': has_site, 'platform': sys.platform, 'backend': backend,
        'inherited_env': inherited, 'requested_env': requested,
        'has_disallowed_python_env': disallowed_py, 'state': state, 'command_valid': cmd_ok,
    }, fallback)


def evaluate_guardian_ownership(tasks, task):
    task_id = task.get('task_id') if isinstance(task, dict) else None
    attempt = task.get('attempt', 1) if isinstance(task, dict) else None
    owned = isinstance(tasks, list) and any(
        isinstance(row, dict) and row.get('task_id') == task_id
        and row.get('state') == 'running'
        and type(row.get('attempt')) is int and row.get('attempt') == attempt for row in tasks
    )
    fallback = {'owned': owned}
    if not isinstance(tasks, list) or type(task_id) is not str or type(attempt) is not int:
        return fallback
    projected = [{'task_id': r.get('task_id'), 'state': r.get('state'), 'attempt': r.get('attempt')}
                 for r in tasks if isinstance(r, dict)]
    return _exact_guardian_policy('dispatch-guardian-ownership-check', {
        'task_id': task_id, 'attempt': attempt, 'tasks': projected,
    }, fallback)


def classify_guardian_outcome(mode, payload, fallback):
    return _exact_guardian_policy('dispatch-guardian-outcome-classify', {'mode': mode, **payload}, fallback)


def validate_prior_receipt_replay(prior, identity, *, prior_present=True, prior_within_limit=True):
    if not prior_present:
        fallback = {'allowed': True, 'error': ''}
    elif not prior_within_limit:
        fallback = {'allowed': False, 'error': 'worker_execution_needs_inspection'}
    else:
        ok = (
            isinstance(prior, dict) and not (set(prior) - _GUARDIAN_RECEIPT_FIELDS)
            and isinstance(prior.get('execution_id'), str) and bool(prior['execution_id'])
            and prior.get('run_id') == identity['run_id']
            and prior.get('task_id') == identity['task_id']
            and type(prior.get('attempt')) is int and prior['attempt'] + 1 == identity['attempt']
            and prior.get('state') == 'finished'
            and type(prior.get('returncode')) is int and prior['returncode'] != 0
        )
        fallback = {'allowed': ok, 'error': '' if ok else 'worker_execution_needs_inspection'}
    return _exact_guardian_policy('dispatch-guardian-replay-check', {
        'prior_present': prior_present, 'prior_within_limit': prior_within_limit,
        'prior': prior, 'expected_run_id': identity['run_id'],
        'expected_task_id': identity['task_id'], 'expected_attempt': identity['attempt'],
    }, fallback)


def _guardian_environment_profile(environment):
    """Only an established inherited bootstrap profile can omit Python."""
    if sys.getfilesystemencoding().lower() != 'utf-8':
        return False
    if any(name in sys.modules for name in ('sitecustomize', 'usercustomize')):
        return False
    for mapping in (os.environ, environment):
        if any(type(name) is str and name.startswith(('PYTHON', '_PYTHON'))
               and name not in _GUARDIAN_BOOTSTRAP_FLAGS and mapping[name]
               for name in mapping):
            return False
    names = {'LC_ALL', 'LC_CTYPE', 'LANG', '__CF_USER_TEXT_ENCODING',
             *_GUARDIAN_BOOTSTRAP_FLAGS}
    if environment.get('PYTHONNOUSERSITE') == '1':
        names.remove('PYTHONNOUSERSITE')
    elif environment.get('HOME') != _GUARDIAN_BOOTSTRAP_ENV.get('HOME'):
        return False
    if sys.platform == 'darwin' and not _GUARDIAN_BOOTSTRAP_ENV.get('__CF_USER_TEXT_ENCODING'):
        return False
    return all(environment.get(name) == _GUARDIAN_BOOTSTRAP_ENV.get(name) for name in names)


def owns_task(project, task):
    tasks = read_json_object(scheduler_path(project)).get("tasks", [])
    return isinstance(tasks, list) and any(
        isinstance(row, dict) and row.get("task_id") == task["task_id"]
        and row.get("state") == "running"
        and row.get("attempt") == task.get("attempt", 1) for row in tasks)


def _await_guardian(proc):
    deadline = time.monotonic() + 5
    while proc.poll() is None:
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired('worker guardian cleanup', 5)
        threading.Event().wait(.05)


def _guardian_state_profile(state):
    if (type(state) is not dict
            or set(state) != {'run_id', 'task_id', 'attempt', 'execution_id', 'state'}
            or type(state['attempt']) is not int or not 0 < state['attempt'] < 2**63
            or state['state'] != 'admitted'):
        return False
    return all(type(state[name]) is str and state[name]
               for name in ('run_id', 'task_id', 'execution_id', 'state'))


def _guardian_arguments(guardian):
    return {'legacy': [sys.executable, str(guardian)], 'native': [str(guardian), '--dispatch-guardian']}


def _guardian_launch_plan(guardian, payload):
    if len(payload) > _PAYLOAD_LIMIT:
        expected = {'valid': False, 'error': 'worker_launch_payload_too_large'}
    elif not payload.endswith(b'\n'):
        expected = {'valid': False, 'error': 'truncated_payload'}
    else:
        expected = {'valid': True, 'error': '', **_guardian_arguments(guardian)}
    try:
        return _exact_guardian_policy('dispatch-guardian-launch-plan', {
            'python': sys.executable, 'guardian': str(guardian),
            'payload_bytes': len(payload), 'ends_with_newline': payload.endswith(b'\n'),
        }, expected)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return expected


def _guardian_command(guardian, path, command, environment, state, *, launch=None):
    """Select once before spawn; stale or unsupported profiles keep Python."""
    arguments = launch if launch is not None else _guardian_arguments(guardian)
    legacy = [*arguments['legacy'], str(path)]
    if (not guardian.is_absolute() or not _guardian_state_profile(state) or type(command) not in (list, tuple)
            or type(environment) not in (dict, type(os.environ))
            or environment.get('MORU_LAUNCHER_BACKEND', 'auto') not in ('auto', 'rust')
            or not _guardian_environment_profile(environment)):
        return legacy
    try:
        words = [str(path), *command, *environment, *environment.values(),
                 *(state[name] for name in ('run_id', 'task_id', 'execution_id', 'state'))]
        for word in words:
            if type(word) is not str or '\0' in word:
                return legacy
            word.encode('utf-8')
        from support.native_launcher_install import artifact_plan
        plan = artifact_plan(guardian.parent.parent, guardian)
    except (OSError, ValueError, TypeError, UnicodeError):
        return legacy
    return ([str(plan['source']), *arguments['native'], str(path)]
            if plan is not None else legacy)


def run_worker(command, *, env, stdout, project, task, execution_key=None, before_start=None, working_dir=None):
    tasks = read_json_object(scheduler_path(project)).get("tasks", [])
    if not evaluate_guardian_ownership(tasks, task)['owned']:
        return subprocess.CompletedProcess(command, 130)
    payload = json.dumps({'command': command, 'env': dict(env)}).encode() + b'\n'
    guardian = Path(__file__).with_name('workflow_dispatch_guardian.py')
    launch = _guardian_launch_plan(guardian, payload)
    if not launch['valid']:
        raise ValueError(launch['error'])
    with admit_execution(project, task, execution_key) as (path, state, lock):
        if not shutil.which(command[0], path=env.get('PATH', os.defpath)):
            raise FileNotFoundError(errno.ENOENT, 'worker executable unavailable')
        if before_start:
            before_start()
        proc = subprocess.Popen(_guardian_command(guardian, path, command, env, state, launch=launch),
            stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.STDOUT,
            pass_fds=(lock,), close_fds=True, start_new_session=True, cwd=working_dir)
        try:
            proc.stdin.write(payload)
            proc.stdin.flush()  # Keep the only write end alive until exit/cancel.
            while proc.poll() is None:
                if not owns_task(project, task):
                    proc.stdin.close()
                    _await_guardian(proc)
                    return subprocess.CompletedProcess(command, 130)
                threading.Event().wait(.05)
            return subprocess.CompletedProcess(command, proc.returncode)
        finally:
            if not proc.stdin.closed:
                proc.stdin.close()
            _await_guardian(proc)  # EOF asks guardian to reap; never kill a stored PID.
