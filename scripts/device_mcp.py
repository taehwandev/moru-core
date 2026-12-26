"""Prepare an operator-configured device MCP without adding per-task daemons."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit
from support.global_state import global_state_dir

_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_CLI_FLAGS = ("--help", "--runtime", "--registry")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_device_mcp_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request('--completion-probe', operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _ensure_plan(state: str, runtime: str) -> dict[str, Any]:
    if state == 'ready':
        expected = {'action': 'return', 'result': {'status': 'ready', 'changed': False, 'runtime': runtime}}
    elif state in {'missing_runtime', 'registration_conflict'}:
        expected = {'action': 'block', 'error': state}
    else:
        expected = {'action': 'setup'}
    return _exact_device_mcp_policy('device-mcp-ensure', {'state': state, 'runtime': runtime}, expected)


def _registration_plan(registration: str, runtime: str) -> dict[str, Any]:
    if registration in ('missing_registration', 'registered'):
        expected = {
            'action': 'register' if registration == 'missing_registration' else 'verify',
            'on_ready': {'status': 'ready', 'changed': True, 'runtime': runtime,
                         'next': 'Reconnect the host MCP client, then verify device evidence.'},
        }
    else:
        expected = {'action': 'block', 'error': registration}
        if registration not in ('missing_runtime', 'registration_conflict'):
            return expected
    try:
        return _exact_device_mcp_policy('device-mcp-registration-plan', {
            'registration': registration, 'runtime': runtime,
        }, expected)
    except (OSError, ValueError, RuntimeError):
        return expected


def _match_cli_flag(name: str) -> tuple[str, str | None]:
    if len(name) < 3 or not name.startswith('--'):
        return 'none', None
    if name in _CLI_FLAGS:
        return 'unique', name
    matches = [flag for flag in _CLI_FLAGS if flag.startswith(name)]
    return ('unique', matches[0]) if len(matches) == 1 else (('ambiguous', None) if matches else ('none', None))


def _ordinary_val(value: str) -> bool:
    return not value.startswith('-') or value == '-' or bool(_NEGATIVE_NUM_RE.match(value))


def _cli_reply(status: str, *, action=None, runtime=None, registry=None, exit_code=0, error_kind=None, error_detail=None):
    return {
        'status': status, 'action': action, 'runtime': runtime, 'registry': registry,
        'exit_code': exit_code, 'error_kind': error_kind, 'error_detail': error_detail,
    }


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any]:
    action = runtime = registry = None
    extras: list[str] = []
    after_dd, idx = False, 0
    while idx < len(argv):
        tok = argv[idx]
        idx += 1
        if after_dd:
            if action is None:
                action = tok
            else:
                extras.append(tok)
            continue
        if tok == '--':
            after_dd = True
            continue
        if tok == '-h':
            return _cli_reply('help')
        if tok.startswith('-h'):
            return _cli_reply('error', exit_code=2, error_kind='ignored_argument', error_detail='-h/--help')
        name, sep, inline = tok.partition('=')
        kind, matched = _match_cli_flag(name)
        if kind == 'ambiguous':
            return _cli_reply('error', exit_code=2, error_kind='ambiguous_option', error_detail=name)
        if kind == 'none':
            if not tok.startswith('-') and action is None:
                action = tok
            else:
                extras.append(tok)
            continue
        if matched == '--help':
            return (_cli_reply('error', exit_code=2, error_kind='ignored_argument', error_detail='-h/--help')
                    if sep else _cli_reply('help'))
        if sep:
            val = inline
        elif idx < len(argv) and _ordinary_val(argv[idx]):
            val, idx = argv[idx], idx + 1
        else:
            return _cli_reply('error', exit_code=2, error_kind='expected_argument', error_detail=matched)
        if matched == '--runtime':
            if val not in ('codex', 'claude'):
                return _cli_reply('error', exit_code=2, error_kind='invalid_choice', error_detail='--runtime')
            runtime = val
        else:
            registry = val
    if action is None:
        return _cli_reply('error', exit_code=2, error_kind='missing_required', error_detail='action')
    if action not in ('status', 'ensure'):
        return _cli_reply('error', exit_code=2, error_kind='invalid_choice', error_detail='action')
    if runtime is None:
        return _cli_reply('error', exit_code=2, error_kind='missing_required', error_detail='--runtime')
    if extras:
        return _cli_reply('error', exit_code=2, error_kind='unrecognized_arguments', error_detail=' '.join(extras))
    return _cli_reply('ok', action=action, runtime=runtime, registry=registry)


def _parse_cli_args(argv: list[str]) -> dict[str, Any]:
    fallback = _parse_cli_args_python(argv)
    if not all(type(x) is str for x in argv):
        return fallback
    return _exact_device_mcp_policy('device-mcp-cli-parse', {'argv': list(argv)}, fallback)


def _validate_spec_policy(runtime: str, spec: Any, checkout_is_absolute: bool, entrypoint_within_checkout: bool) -> dict[str, Any]:
    def _fail(msg: str) -> dict[str, Any]:
        return {'valid': False, 'error': msg, 'name': None, 'env': {}, 'modules': []}

    if runtime not in {'codex', 'claude'}:
        fallback = _fail('unsupported runtime')
    elif not isinstance(spec, dict) or type(spec.get('schema_version')) is bool or spec.get('schema_version') != 1:
        fallback = _fail('unsupported device MCP registry schema')
    elif not isinstance(spec.get('name'), str) or not re.fullmatch(r'[a-z][a-z0-9_-]*', spec['name']):
        fallback = _fail('invalid MCP name')
    elif not checkout_is_absolute:
        fallback = _fail('checkout must be an absolute operator-selected path')
    elif not entrypoint_within_checkout:
        fallback = _fail('entrypoint escapes checkout')
    else:
        env = spec.get('env', {})
        modules = spec.get('health_imports', ['mcp'])
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            fallback = _fail('env must contain string values')
        elif any(re.search(r'KEY|TOKEN|SECRET|PASSWORD', k, re.I) for k in env):
            fallback = _fail('device MCP registry must not contain credentials')
        elif (not isinstance(modules, list) or not modules
              or not all(isinstance(m, str) and re.fullmatch(r'[A-Za-z_]\w*(\.[A-Za-z_]\w*)*', m) for m in modules)):
            fallback = _fail('health_imports must name Python modules')
        else:
            fallback = {'valid': True, 'error': None, 'name': spec['name'], 'env': dict(env), 'modules': list(modules)}
    return _exact_device_mcp_policy('device-mcp-spec-validate', {
        'runtime': runtime, 'spec': spec,
        'checkout_is_absolute': checkout_is_absolute,
        'entrypoint_within_checkout': entrypoint_within_checkout,
    }, fallback)


def _plan_clone_policy(url: str, revision: str, checkout: str) -> dict[str, Any]:
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        fallback: dict[str, Any] = {'valid': False, 'error': 'fresh installation requires an operator-approved HTTPS repository', 'commands': []}
    elif not re.fullmatch(r'[0-9a-f]{40}', revision):
        fallback = {'valid': False, 'error': 'fresh installation requires a full pinned commit', 'commands': []}
    else:
        fallback = {'valid': True, 'error': None, 'commands': [
            ['git', 'clone', '--no-checkout', url, checkout],
            ['git', '-C', checkout, 'checkout', '--detach', revision],
        ]}
    return _exact_device_mcp_policy('device-mcp-install-plan', {
        'mode': 'clone', 'repository': url, 'revision': revision, 'checkout': checkout,
    }, fallback)


def _plan_sync_policy(python_version: str, python_exists: bool) -> list[str]:
    cmd = ['uv', 'sync', '--frozen', '--no-dev', '--python', python_version]
    if python_exists:
        cmd.append('--reinstall')
    return _exact_device_mcp_policy('device-mcp-install-plan', {
        'mode': 'sync', 'python_version': python_version, 'python_exists': python_exists,
    }, {'command': cmd})['command']


def _plan_register_policy(runtime: str, name: str, python: str, entrypoint: str, env: dict[str, str]) -> list[str]:
    cmd = (['codex', 'mcp', 'add', name] if runtime == 'codex'
           else ['claude', 'mcp', 'add', '--scope', 'user', '--transport', 'stdio', name])
    for key, value in env.items():
        cmd += ['--env', f'{key}={value}']
    cmd += ['--', python, '-B', entrypoint]
    return _exact_device_mcp_policy('device-mcp-install-plan', {
        'mode': 'register', 'runtime': runtime, 'name': name,
        'python': python, 'entrypoint': entrypoint, 'env': env,
    }, {'command': cmd})['command']


def _evaluate_status_policy(registration: str, checkout_is_dir: bool, healthy: bool) -> dict[str, Any]:
    if registration in {'missing_runtime', 'registration_conflict'}:
        state = registration
    elif not checkout_is_dir:
        state = 'missing_checkout'
    elif not healthy:
        state = 'missing_installation'
    else:
        state = 'ready' if registration == 'registered' else registration
    fallback = {'status': state, 'exit_code': 0 if state == 'ready' else 1}
    return _exact_device_mcp_policy('device-mcp-status-policy', {
        'mode': 'status', 'registration': registration, 'checkout_is_dir': checkout_is_dir, 'healthy': healthy,
    }, fallback)


def _evaluate_host_record_policy(
    runtime: str, expected: dict[str, Any], *, returncode: int = 0, stderr: str = '', record: Any = None,
) -> dict[str, Any]:
    if runtime == 'codex':
        if returncode:
            if 'not found' in stderr.lower() or 'no mcp server named' in stderr.lower():
                fallback: dict[str, Any] = {'state': 'missing_registration', 'error': None}
            else:
                fallback = {'state': None, 'error': 'Codex registration lookup failed'}
        elif isinstance(record, dict) and record.get('enabled') is False:
            fallback = {'state': 'registration_conflict', 'error': None}
        else:
            transport = record.get('transport', {}) if isinstance(record, dict) else {}
            bad = (not isinstance(transport, dict) or transport.get('type', 'stdio') != 'stdio'
                   or any(transport.get(k, {} if k == 'env' else None) != v for k, v in expected.items()))
            fallback = {'state': 'registration_conflict' if bad else 'registered', 'error': None}
    elif record is None:
        fallback = {'state': 'missing_registration', 'error': None}
    else:
        bad = (not isinstance(record, dict) or record.get('type', 'stdio') != 'stdio'
               or any(record.get(k, {} if k == 'env' else None) != v for k, v in expected.items()))
        fallback = {'state': 'registration_conflict' if bad else 'registered', 'error': None}
    return _exact_device_mcp_policy('device-mcp-status-policy', {
        'mode': 'host_record', 'runtime': runtime, 'returncode': returncode,
        'stderr': stderr, 'record': record, 'expected': expected,
    }, fallback)


class DeviceMcpSetup:
    """Own the local tool registry, bounded installation and host registration."""

    def __init__(self, registry: Path, runtime: str):
        self.registry = registry.expanduser().resolve()
        self.runtime = runtime
        if runtime not in {'codex', 'claude'}:
            raise ValueError('unsupported runtime')
        self.spec = json.loads(self.registry.read_text(encoding='utf-8'))
        if self.spec.get('schema_version') != 1:
            raise ValueError('unsupported device MCP registry schema')
        self.name = self.spec['name']
        self.checkout = Path(self.spec['checkout']).expanduser()
        self.entrypoint = self.checkout / self.spec['entrypoint']
        within = True
        try:
            self.entrypoint.resolve().relative_to(self.checkout.resolve())
        except ValueError:
            within = False
        checked = _validate_spec_policy(runtime, self.spec, self.checkout.is_absolute(), within)
        if not checked['valid']:
            raise ValueError(checked['error'])
        self.python = self.checkout / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        self.env = checked['env']
        self.modules = checked['modules']

    def _run(self, argv, *, check=True, cwd=None, timeout=60):
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(f'{Path(argv[0]).name} exited {result.returncode}')
        return result

    def _expected(self):
        return {'command': str(self.python), 'args': ['-B', str(self.entrypoint)], 'env': self.env}

    def _registration(self):
        return _host_registration(self)

    def _healthy(self):
        if not self.python.is_file() or not self.entrypoint.is_file():
            return False
        code = 'import importlib; [importlib.import_module(n) for n in ' + repr(self.modules) + ']'
        return self._run([str(self.python), '-I', '-B', '-c', code], check=False).returncode == 0

    def status(self, *, probe_registration=False):
        registration = (_host_registration(self, probe=True)
                        if probe_registration and self.runtime == 'claude' else self._registration())
        if registration in {'missing_runtime', 'registration_conflict'}:
            return registration
        if not self.checkout.is_dir():
            return 'missing_checkout'
        if not self._healthy():
            return 'missing_installation'
        return 'ready' if registration == 'registered' else registration

    def _install(self):
        if not self.checkout.exists():
            plan = _plan_clone_policy(self.spec.get('repository', ''), self.spec.get('revision', ''), str(self.checkout))
            if not plan['valid']:
                raise ValueError(plan['error'])
            self._run(plan['commands'][0], timeout=180)
            self._run(plan['commands'][1])
        if not self.entrypoint.is_file():
            raise RuntimeError('configured entrypoint missing; existing checkout was not replaced')
        if not self._healthy():
            if not shutil.which('uv'):
                raise RuntimeError('uv is required; use the approved platform installer')
            command = _plan_sync_policy(self.spec.get('python_version', '3.12'), self.python.exists())
            self._run(command, cwd=str(self.checkout), timeout=300)
            if not self._healthy():
                raise RuntimeError('installation health check failed')

    def _register(self):
        command = _plan_register_policy(self.runtime, self.name, str(self.python), str(self.entrypoint), self.env)
        self._run(command)

    def ensure(self):
        plan = _ensure_plan(self.status(), self.runtime)
        if plan['action'] == 'return':
            # Preserve CLI JSON key order even when the transport sorts keys.
            return {key: plan['result'][key] for key in ('status', 'changed', 'runtime')}
        if plan['action'] == 'block':
            raise RuntimeError(plan['error'])
        lock = self.registry.with_suffix('.lock')
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise RuntimeError('setup_busy; do not start a concurrent installer') from exc
        try:
            os.write(fd, str(os.getpid()).encode('ascii'))
            os.close(fd)
            self._install()
            registration = _registration_plan(self._registration(), self.runtime)
            if registration['action'] == 'register':
                self._register()
            elif registration['action'] != 'verify':
                raise RuntimeError(registration['error'])
            if self.status() != 'ready':
                raise RuntimeError('registration verification failed')
            return {key: registration['on_ready'][key] for key in ('status', 'changed', 'runtime', 'next')}
        finally:
            lock.unlink()


def _probe_registration(setup, config):
    """Only the read-only CLI can delegate a large, default-host lookup."""
    if setup.env or 'claude_config' in setup.spec:
        return None
    try:
        before = config.lstat()
        if not stat.S_ISREG(before.st_mode) or not 256 * 1024 <= before.st_size <= 16 * 1024 * 1024:
            return None
        from support.native_probe_transport import NativeProbe
        stamp = [before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns]
        reply = NativeProbe.request('--completion-probe', 'device-mcp-registration', {
            'name': setup.name, 'command': str(setup.python), 'entrypoint': str(setup.entrypoint),
            'stamp': stamp,
        })
        if (type(reply) is not dict or set(reply) != {'name', 'registration'}
                or reply['name'] != setup.name
                or reply['registration'] not in ('registered', 'registration_conflict', 'missing_registration')):
            return None
        after = config.lstat()
        if (stat.S_ISREG(after.st_mode)
                and stamp == [after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns]):
            return reply['registration']
    except OSError:
        pass
    return None


def _host_registration(self, *, probe=False):
    if self.runtime == 'codex':
        if not shutil.which('codex'):
            return 'missing_runtime'
        result = self._run(['codex', 'mcp', 'get', self.name, '--json'], check=False)
        record = None if result.returncode else json.loads(result.stdout)
        checked = _evaluate_host_record_policy(
            'codex', self._expected(), returncode=result.returncode, stderr=result.stderr, record=record,
        )
        if checked['error'] is not None:
            raise RuntimeError(checked['error'])
        return checked['state']
    if not shutil.which('claude'):
        return 'missing_runtime'
    config = Path(self.spec.get('claude_config', str(Path.home() / '.claude.json'))).expanduser()
    if probe and (registration := _probe_registration(self, config)) is not None:
        return registration
    data = json.loads(config.read_text(encoding='utf-8')) if config.exists() else {}
    record = data.get('mcpServers', {}).get(self.name)
    if record is None:
        return 'missing_registration'
    expected = self._expected()
    if record.get('type', 'stdio') != 'stdio' or any(record.get(k, {} if k == 'env' else None) != v for k, v in expected.items()):
        return 'registration_conflict'
    return 'registered'


def _main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    pre = _parse_cli_args_python(raw_argv)
    if (pre['status'], pre['action'], pre['runtime']) != ('ok', 'status', 'claude'):
        _parse_cli_args(raw_argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'ensure'])
    parser.add_argument('--runtime', required=True, choices=['codex', 'claude'])
    parser.add_argument('--registry', type=Path, default=global_state_dir() / 'device-mcp.json')
    args = parser.parse_args(argv)
    try:
        setup = DeviceMcpSetup(args.registry, args.runtime)
        result = (setup.ensure() if args.action == 'ensure'
                  else {'status': setup.status(probe_registration=True), 'runtime': args.runtime})
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({'status': 'blocked', 'reason': str(exc)}))
        return 1
    print(json.dumps(result))
    return 0 if result['status'] == 'ready' else 1
