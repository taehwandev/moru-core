"""Durable review operation record; stdlib plus bounded native journal transport.

Owner: atomic local record and process-scoped exclusion for one review output.
Caller: agent_review_acp CLI. Verification: test_agent_review_journal.py.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time

from support.native_probe_transport import NativeProbe

_BINDING_KEYS = frozenset({'project', 'request_digest', 'runtime_path', 'runtime_digest'})
_BINDING_ERRORS = frozenset({'invalid_review_record', 'review_runtime_changed', 'review_inputs_changed'})


def _compute_binding_python(project, request_digest, runtime):
    digest = hashlib.sha256()
    with runtime.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return {
        'project': str(Path(project).resolve()),
        'request_digest': request_digest,
        'runtime_path': str(runtime),
        'runtime_digest': digest.hexdigest(),
    }


def _native_journal_binding(output, project, request_digest, runtime):
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request('--completion-probe', 'review-journal-binding', {
        'output': str(output),
        'project': str(project),
        'request_digest': request_digest,
        'executable': str(runtime),
    })
    if type(reply) is not dict:
        return None
    if (set(reply) == {'ok', 'error'} and reply['ok'] is False
            and isinstance(reply['error'], str) and reply['error'] in _BINDING_ERRORS):
        raise ValueError(reply['error'])
    if (
        set(reply) == {'ok', 'binding', 'exists', 'state'}
        and reply['ok'] is True
        and type(reply['binding']) is dict
        and set(reply['binding']) == _BINDING_KEYS
        and all(type(v) is str and v for v in reply['binding'].values())
        and reply['binding']['project'] == str(Path(project).resolve())
        and reply['binding']['runtime_path'] == str(runtime)
        and reply['binding']['request_digest'] == request_digest
        and len(reply['binding']['runtime_digest']) == 64
        and all(c in '0123456789abcdef' for c in reply['binding']['runtime_digest'])
        and type(reply['exists']) is bool
        and type(reply['state']) is dict
        and (all(reply['state'].get(k) == v for k, v in reply['binding'].items())
             if reply['exists'] else not reply['state'])
    ):
        return reply['binding'], reply['exists'], reply['state']
    return None


def _native_journal_update(path, state, patch, binding, updated_at):
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request('--completion-probe', 'review-journal-update', {
        'path': str(path),
        'state': state,
        'patch': patch,
        'binding': binding,
        'updated_at': updated_at,
        # Older writers require exactly five fields and decline before creating a file.
        'private_mode': 0o600,
    })
    if reply is None:
        return None
    if reply == {'ok': False, 'error': 'review_trace_full_or_invalid'}:
        raise ValueError('review_trace_full_or_invalid')
    if (type(reply) is dict and set(reply) == {'ok', 'state'} and reply['ok'] is True
            and type(reply['state']) is dict and reply['state'].get('updated_at') == updated_at
            and all(reply['state'].get(k) == v for k, v in binding.items())):
        return reply['state']
    # A writer may already have published the file. Never replay an uncertain update.
    raise OSError('invalid native review journal write receipt')


def _journal_exists(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise ValueError('invalid_review_record')
    return True


def _read_journal(path):
    # Keep large existing reviews readable without ever waiting on a pipe.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'r', encoding='utf-8') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('invalid_review_record')
        return json.load(stream)


class ReviewJournal:
    def __init__(self, output, project, prompt, executable):
        self.path = Path(output)
        self._project = project
        self._request_digest = hashlib.sha256(prompt.encode()).hexdigest()
        self._runtime = Path(executable).resolve(strict=True)
        self.binding = {}
        self.state = {}

    def __enter__(self):
        lock_path = self.path.with_suffix(self.path.suffix + '.lock')
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        self.lock = os.fdopen(os.open(lock_path, flags, 0o600), 'a')
        try:
            if not stat.S_ISREG(os.fstat(self.lock.fileno()).st_mode):
                raise ValueError('invalid_review_record')
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('review_already_running') from error
            exists = _journal_exists(self.path)
            native = _native_journal_binding(self.path, self._project, self._request_digest, self._runtime)
            if native is not None and native[1] == exists:
                self.binding, _, self.state = native
            else:
                self.binding = _compute_binding_python(self._project, self._request_digest, self._runtime)
                if exists:
                    self.state = _read_journal(self.path)
            if exists:
                if not isinstance(self.state, dict):
                    raise ValueError('invalid_review_record')
                if any(self.state.get(k) != self.binding[k] for k in ('runtime_path', 'runtime_digest')):
                    raise ValueError('review_runtime_changed')
                if any(self.state.get(k) != v for k, v in self.binding.items()):
                    raise ValueError('review_inputs_changed')
            else:
                if _journal_exists(self.path):
                    raise ValueError('review_inputs_changed')
                self.update({'phase': 'initializing', 'status': 'running',
                             '_event': 'review.record_initialized'})
            return self
        except BaseException:
            self.lock.close()
            raise

    def update(self, state):
        patch = dict(state)
        now = time.time()
        updated = _native_journal_update(self.path, self.state, patch, self.binding, now)
        if updated is not None:
            self.state = updated
            return
        event_type = patch.pop('_event', None)
        if event_type:
            events = self.state.setdefault('events', [])
            if not isinstance(events, list) or len(events) >= 2048:
                raise ValueError('review_trace_full_or_invalid')
            event = {'event_type': event_type}
            if event_type == 'review.finished':
                event['status'] = patch['status']
            events.append(event)
        self.state.update(patch)
        self.state.update(self.binding, updated_at=now)
        fd, name = tempfile.mkstemp(prefix=self.path.name + '.', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(self.state, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def __exit__(self, *exc):
        self.lock.close()  # Kernel releases flock even after SIGKILL; no stale-lock deletion.
