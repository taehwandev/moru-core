#!/usr/bin/env python3
"""Read-only ACP review; processing activity is distinct from a final answer.

Owner: one bounded review turn over an existing local ACP runtime.
Allowed imports: stdlib. Forbidden: workflow state, provider SDKs, credentials.
Caller: orchestration CLI below. Tests: test_agent_review_acp.py (real child).
Cleanup failures retain response/session evidence as needs_inspection. The CLI
reuses that record without launching again until the owned process is inspected.
An empty public-input provider cwd is not a writable Git task. The lead retains
the source acceptance boundary and owns the local review journal.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import threading
import time

from support.native_probe_transport import NativeProbe


def _native_acp_setup(payload):
    if not NativeProbe.available():
        return None
    return NativeProbe.request('--completion-probe', 'review-acp-setup-validate', payload)


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_acp_policy(operation, payload, fallback):
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request('--completion-probe', operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _validate_cli_policy(executable, idle_timeout, max_seconds, cancel_timeout=15):
    exec_ok = bool(executable)
    idle_f, max_f, cancel_f = (math.isfinite(v) for v in (idle_timeout, max_seconds, cancel_timeout))
    if not exec_ok:
        fb = {'valid': False, 'error_kind': 'missing_executable',
              'error': 'an existing ACP executable is required; no runtime is installed automatically'}
    elif not (idle_f and max_f and cancel_f and idle_timeout > 0 and max_seconds > 0 and cancel_timeout > 0):
        fb = {'valid': False, 'error_kind': 'invalid_time_limits',
              'error': 'time limits must be finite and positive'}
    else:
        fb = {'valid': True, 'error_kind': None, 'error': ''}
    return _exact_acp_policy('review-acp-cli-validate', {
        'executable_present': exec_ok,
        'idle_timeout_finite': idle_f, 'idle_timeout': float(idle_timeout) if idle_f else 0.0,
        'max_seconds_finite': max_f, 'max_seconds': float(max_seconds) if max_f else 0.0,
        'cancel_timeout_finite': cancel_f, 'cancel_timeout': float(cancel_timeout) if cancel_f else 0.0,
    }, fb)


def _classify_acp_frame(session_id, expected_request_id, response_len, message, *, max_response_chars=65536):
    def _frame(kind, activity_delta=0, append_text='', error=None, error_code=None, reply_frame=None):
        return {'kind': kind, 'activity_delta': activity_delta, 'append_text': append_text,
                'error': error, 'error_code': error_code, 'reply_frame': reply_frame}
    if not isinstance(message, dict):
        return _frame('ignore')
    if message.get('method') == 'session/update':
        params = message.get('params', {})
        update = params.get('update', {}) if isinstance(params, dict) else {}
        content = update.get('content', {}) if isinstance(update, dict) else {}
        kind = update.get('sessionUpdate') if isinstance(update, dict) else None
        text = content.get('text') if isinstance(content, dict) else None
        if (isinstance(params, dict) and params.get('sessionId') == session_id
                and kind in {'agent_message_chunk', 'agent_thought_chunk'}
                and isinstance(content, dict) and content.get('type') == 'text'
                and isinstance(text, str) and text):
            if kind == 'agent_message_chunk':
                fb = (_frame('error', 1, '', 'review_response_too_large')
                      if response_len + len(text) > max_response_chars
                      else _frame('progress', 1, text))
            else:
                fb = _frame('progress', 1, '')
        else:
            fb = _frame('ignore')
    elif message.get('method') and 'id' in message:
        if message['method'] == 'session/request_permission':
            fb = _frame('permission_denied', reply_frame={
                'jsonrpc': '2.0', 'id': message['id'], 'result': {'outcome': {'outcome': 'cancelled'}}})
        else:
            fb = _frame('method_disabled', reply_frame={
                'jsonrpc': '2.0', 'id': message['id'],
                'error': {'code': -32601, 'message': 'Review tools disabled'}})
    elif message.get('id') == expected_request_id:
        if isinstance(message.get('result'), dict):
            fb = _frame('response')
        else:
            err = message.get('error', {})
            code = err['code'] if isinstance(err, dict) and type(err.get('code')) is int else None
            fb = _frame('protocol_error', error='protocol_error', error_code=code)
    else:
        fb = _frame('ignore')
    return _exact_acp_policy('review-acp-frame-policy', {
        'session_id': session_id, 'expected_request_id': expected_request_id,
        'response_len': response_len, 'max_response_chars': max_response_chars, 'message': message,
    }, fb)


def _retry_cleanup_policy(mode, payload, fallback):
    return _exact_acp_policy('review-acp-retry-cleanup', {'mode': mode, **payload}, fallback)


def _cli_output_policy(mode, payload, fallback):
    return _exact_acp_policy('review-acp-cli-output', {'mode': mode, **payload}, fallback)


def _validate_time_limits(idle_timeout, max_seconds, cancel_timeout):
    for value in (idle_timeout, max_seconds, cancel_timeout):
        if not math.isfinite(value) or value <= 0:
            raise ValueError('time limits must be finite and positive')


def _validate_initialize(initial, resume_session):
    version = initial.get('protocolVersion') if isinstance(initial, dict) else None
    capabilities = initial.get('agentCapabilities') if isinstance(initial, dict) else None
    load = isinstance(capabilities, dict) and capabilities.get('loadSession') is True
    resume = bool(resume_session)
    # Non-integer versions retain the Python reference's equality semantics.
    if type(version) is int:
        reply = _native_acp_setup({
            'mode': 'initialize', 'protocol_one': version == 1,
            'resume_requested': resume, 'load_session': load,
        })
        if (type(reply) is dict and len(reply) == 1 and reply.get('ok') is True
                and version == 1 and (not resume or load)):
            return
    if version != 1:
        raise ValueError('unsupported_protocol')
    if resume and not load:
        raise ValueError('session_observation_unavailable')


def _validate_session_new(result, client, checkpoint):
    # Bind the original session before checking its modes, even on rejection.
    client.session = result.get('sessionId')
    if not isinstance(client.session, str) or not client.session:
        raise ValueError('missing_session')
    if checkpoint:
        checkpoint({'session_id': client.session, 'phase': 'prepared', 'status': 'running'})
    modes = result.get('modes', {})
    available = modes.get('availableModes') if isinstance(modes, dict) else None
    if isinstance(available, list) and 0 < len(available) <= 256:
        ids = [m.get('id') if isinstance(m, dict) else None for m in available]
        if all(type(mode) is str and len(mode) <= 128 for mode in ids):
            reply = _native_acp_setup({'mode': 'session-new-plan', 'ids': ids})
            if type(reply) is dict and set(reply) == {'plan_index'}:
                index = reply['plan_index']
                if type(index) is int and 0 <= index < len(ids) and ids[index] == 'plan':
                    return
    if not isinstance(available, list) or not any(
        isinstance(m, dict) and m.get('id') == 'plan'
        for m in available
    ):
        raise ValueError('read_only_mode_unavailable')


def _turn_decision(stop_reason, response_nonempty, permissions_denied, prompt_sent):
    event = None
    if stop_reason == 'cancelled':
        event = 'review.cancel_confirmed'
    elif prompt_sent and stop_reason != 'end_turn':
        event = 'review.submission_ambiguous'
    elif stop_reason == 'end_turn' and not response_nonempty:
        event = 'review.empty_result'

    if permissions_denied:
        changes = dict(status='blocked', failure_code='permission_denied',
                       next_action='review_supplied_source_without_tools')
    elif stop_reason == 'end_turn' and response_nonempty:
        changes = dict(status='ok', failure_code='', next_action='inspect_review_findings')
    elif stop_reason == 'end_turn':
        changes = dict(status='needs_inspection', failure_code='missing_final_response',
                       next_action='inspect_completed_session')
    elif stop_reason == 'cancelled':
        changes = dict(next_action='narrow_review_or_use_available_evidence')
    elif prompt_sent:
        changes = dict(status='needs_inspection', next_action='observe_existing_session')
    else:
        changes = {}
    return {'changes': changes, 'checkpoint_event': event}


def _apply_turn_verdict(result, stopped, client, checkpoint):
    if result.get('cleanup_error'):
        return
    reason = stopped.get('stopReason')
    observations = {
        'stop_reason': reason if reason in ('cancelled', 'end_turn') else None,
        'response_nonempty': bool(result['response'].strip()),
        'permissions_denied': bool(result['permissions_denied']),
        'prompt_sent': client is not None and bool(client.prompt_sent),
    }
    decision = _turn_decision(**observations)
    if NativeProbe.available() and (reason is None or isinstance(reason, str)):
        reply = NativeProbe.request('--completion-probe', 'review-acp-turn-verdict', observations)
        # Only accept the exact event and partial update justified by this turn.
        # No session data, prior failure codes or response text cross the probe.
        if type(reply) is dict and reply == decision:
            decision = reply
    result['cancellation_confirmed'] = reason == 'cancelled'
    if checkpoint and decision['checkpoint_event']:
        checkpoint({'_event': decision['checkpoint_event']})
    result.update(decision['changes'])


def _should_launch_review(state):
    cleanup_error = bool(state.get('cleanup_error'))
    finished = state.get('phase') == 'finished'
    inspection = state.get('status') == 'needs_inspection'
    reply = _native_acp_setup({
        'mode': 'should-launch',
        'cleanup_error': cleanup_error,
        'phase': 'finished' if finished else '',
        'status': 'needs_inspection' if inspection else '',
    })
    expected = not cleanup_error and (not finished or inspection)
    if type(reply) is dict and len(reply) == 1 and reply.get('launch') is expected:
        return reply['launch']
    return expected


class _TransportError(Exception):
    pass


def _update(client, message):
    params = message.get('params', {})
    if not isinstance(params, dict) or params.get('sessionId') != client.session:
        return False
    update = params.get('update', {})
    if not isinstance(update, dict):
        return False
    content = update.get('content', {})
    kind = update.get('sessionUpdate')
    if kind not in {'agent_message_chunk', 'agent_thought_chunk'}:
        return False
    if not isinstance(content, dict) or content.get('type') != 'text':
        return False
    text = content.get('text')
    if not isinstance(text, str) or not text:
        return False
    client.activity += 1
    if kind == 'agent_message_chunk':
        if len(client.response) + len(text) > 65536:
            raise ValueError('review_response_too_large')
        client.response += text
    return True


class _Client:
    def __init__(self, command, cwd):
        self.proc = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, start_new_session=True)
        self.messages = queue.Queue(maxsize=64)
        self.closed = threading.Event()
        self.session = ''
        self.prompt_sent = False
        self.response = ''
        self.activity = 0
        self.denied = 0
        self.error_code = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while not self.closed.is_set():
                line = self.proc.stdout.readline(1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 1024 * 1024:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    break
                if not isinstance(message, dict):
                    break
                while not self.closed.is_set():
                    try:
                        self.messages.put(message, timeout=.1)
                        break
                    except queue.Full:
                        continue
        finally:
            self.closed.set()

    def send(self, method, params, request_id=None):
        message = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if request_id is not None:
            message['id'] = request_id
        self._write(message)

    def _write(self, message):
        try:
            self.proc.stdin.write(json.dumps(message) + '\n')
            self.proc.stdin.flush()
        except (OSError, ValueError) as error:
            raise _TransportError() from error

    def wait(self, request_id, idle_timeout, max_seconds):
        start = last_progress = time.monotonic()
        while True:
            now = time.monotonic()
            if now - start >= max_seconds:
                raise TimeoutError('total_timeout')
            if now - last_progress >= idle_timeout:
                raise TimeoutError('idle_timeout')
            try:
                message = self.messages.get(timeout=min(.05, idle_timeout, max_seconds))
            except queue.Empty:
                if self.closed.is_set():
                    raise _TransportError()
                continue
            if message.get('method') == 'session/update':
                if _update(self, message):
                    last_progress = time.monotonic()
            elif message.get('method') and 'id' in message:
                if message['method'] == 'session/request_permission':
                    self.denied += 1
                    self._write({'jsonrpc': '2.0', 'id': message['id'],
                                 'result': {'outcome': {'outcome': 'cancelled'}}})
                else:
                    self._write({'jsonrpc': '2.0', 'id': message['id'],
                                 'error': {'code': -32601, 'message': 'Review tools disabled'}})
            elif message.get('id') == request_id:
                if not isinstance(message.get('result'), dict):
                    error = message.get('error', {})
                    if isinstance(error, dict) and type(error.get('code')) is int:
                        self.error_code = error['code']
                    raise ValueError('protocol_error')
                return message['result']

    def cancel(self, seconds):
        try:
            self.send('session/cancel', {'sessionId': self.session})
            return self.wait(4, seconds, seconds)
        except (_TransportError, TimeoutError, ValueError):
            return {}

    def close(self):
        self.closed.set()
        try:
            self.proc.stdin.close()
        except OSError:
            pass  # A dead transport is already represented in the result.
        error = ''
        for action in (None, signal.SIGTERM, signal.SIGKILL):
            try:
                if action is not None:
                    _signal_owned(self.proc.pid, action)
                self.proc.wait(timeout=1)
                error = ''
                break
            except subprocess.TimeoutExpired:
                error = 'exit_timeout'
            except PermissionError:
                error = 'permission_denied'
                break
        self.reader.join(timeout=1)
        if not self.reader.is_alive():
            self.proc.stdout.close()
        elif not error:
            error = 'reader_timeout'
        return error


def _signal_owned(pid, sig):
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass  # The owned child exited between wait and signal.


def _setup_requests(resume):
    requests = [
        {'id': 1, 'method': 'initialize', 'params': {'protocolVersion': 1, 'clientCapabilities': {}}},
        {'id': 2, 'method': 'session/load' if resume else 'session/new', 'params': {'mcpServers': []}},
    ]
    if not resume:
        requests.append({'id': 3, 'method': 'session/set_mode', 'params': {'modeId': 'plan'}})
    try:
        plan = _exact_acp_policy('review-acp-setup-requests', {'resume': resume}, {'requests': requests})
    except (OSError, subprocess.TimeoutExpired, TypeError, ValueError):
        return requests
    return plan['requests']


def _setup(client, cwd, checkpoint, resume_session):
    initialize, session, *modes = _setup_requests(bool(resume_session))
    params = initialize['params']
    client.send(initialize['method'], {'protocolVersion': params['protocolVersion'],
                                       'clientCapabilities': params['clientCapabilities']}, initialize['id'])
    initial = client.wait(initialize['id'], 30, 30)
    if resume_session:
        client.session = resume_session
    _validate_initialize(initial, resume_session)
    identity = {'sessionId': resume_session} if resume_session else {}
    client.send(session['method'], {**identity, 'cwd': str(cwd), **session['params']}, session['id'])
    result = client.wait(session['id'], 30, 30)
    if resume_session:
        return
    _validate_session_new(result, client, checkpoint)
    mode, = modes
    client.send(mode['method'], {'sessionId': client.session, **mode['params']}, mode['id'])
    client.wait(mode['id'], 30, 30)


def _cancel_plan(error, client):
    if isinstance(error, KeyboardInterrupt):
        failure = 'interrupt'
    elif isinstance(error, TimeoutError):
        failure = 'timeout'
    else:
        failure = 'invalid'
    sent = client is not None and bool(client.prompt_sent)
    expected = {
        'cancel': sent,
        'checkpoint_event': 'review.cancel_requested' if sent else None,
        'failure_code': 'interrupted' if failure == 'interrupt' else None,
    }
    try:
        return _exact_acp_policy('review-acp-cancel-plan', {
            'failure': failure, 'client_created': client is not None, 'prompt_sent': sent,
        }, expected)
    except (OSError, subprocess.TimeoutExpired, TypeError, ValueError):
        return expected


def run_review(command, cwd, prompt, *, idle_timeout=120, max_seconds=900, cancel_timeout=15,
               checkpoint=None, resume_session=''):
    """Retry startup once; never replay an accepted or ambiguously submitted turn."""
    _validate_time_limits(idle_timeout, max_seconds, cancel_timeout)
    cwd = Path(cwd).resolve(strict=True)
    result = {'status': 'blocked', 'failure_code': '', 'response': '', 'session_id': '',
              'activity_events': 0, 'permissions_denied': 0, 'cancellation_confirmed': False,
              'next_action': 'correct_review_invocation', 'launch_attempts': 0}
    for attempt in range(2):
        client = None
        stopped = {}
        retry_startup = False
        result['launch_attempts'] = attempt + 1
        try:
            client = _Client(command, cwd)
            _setup(client, cwd, checkpoint, resume_session)
            if resume_session:
                if checkpoint:
                    checkpoint({'_event': 'review.session_observed'})
                result.update(status='needs_inspection', next_action='inspect_existing_session')
                return result  # History replay is observation, not a new end_turn receipt.
            if checkpoint:
                checkpoint({'session_id': client.session, 'phase': 'submitted', 'status': 'running',
                            '_event': 'review.prompt_submitted'})
            client.prompt_sent = True  # Set before write: partial delivery is ambiguous.
            client.send('session/prompt', {'sessionId': client.session,
                        'prompt': [{'type': 'text', 'text': prompt}]}, 4)
            stopped = client.wait(4, idle_timeout, max_seconds)
        except _TransportError:
            result['failure_code'] = 'transport_failure'
            if client is not None and not client.prompt_sent and not resume_session and attempt == 0:
                retry_startup = True
        except (TimeoutError, ValueError, KeyboardInterrupt) as error:
            plan = _cancel_plan(error, client)
            result['failure_code'] = plan['failure_code'] or str(error)
            if plan['cancel']:
                if checkpoint:
                    checkpoint({'_event': plan['checkpoint_event']})
                stopped = client.cancel(cancel_timeout)
        except OSError:
            result['failure_code'] = 'runtime_unavailable'
        finally:
            if client is not None:
                result.update(session_id=client.session, response=client.response,
                              activity_events=client.activity, permissions_denied=client.denied,
                              protocol_error_code=client.error_code)
                try:
                    cleanup_error = client.close()
                except OSError as error:
                    cleanup_error = 'permission_denied' if isinstance(error, PermissionError) else 'io_error'
                if cleanup_error:
                    result.update(status='needs_inspection', next_action='inspect_owned_process',
                                  cleanup_error=cleanup_error, cleanup_process_id=client.proc.pid,
                                  end_turn_observed=stopped.get('stopReason') == 'end_turn')
                    result['failure_code'] = result['failure_code'] or 'cleanup_' + cleanup_error
        if result.get('cleanup_error'):
            return result  # Never retry while the previous owned process is unconfirmed.
        if retry_startup:
            if checkpoint:
                checkpoint({'_event': 'review.startup_retry'})
            continue
        _apply_turn_verdict(result, stopped, client, checkpoint)
        return result


def _main():
    from agent_review_journal import ReviewJournal
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--prompt-file', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', default=shutil.which('agy-real'))
    parser.add_argument('--idle-timeout', type=float, default=120)
    parser.add_argument('--max-seconds', type=float, default=900)
    args = parser.parse_args()
    cli_check = _validate_cli_policy(args.executable, args.idle_timeout, args.max_seconds)
    if not cli_check['valid'] and cli_check['error_kind'] == 'missing_executable':
        parser.error(cli_check['error'])
    prompt = args.prompt_file.read_text()
    try:
        executable = str(Path(args.executable).resolve(strict=True))
        with ReviewJournal(args.output, args.project, prompt, executable) as journal:
            result = journal.state
            if _should_launch_review(result):
                result = run_review([executable, 'acp', '--sandbox'], args.project,
                                    prompt, idle_timeout=args.idle_timeout, max_seconds=args.max_seconds,
                                    checkpoint=journal.update, resume_session=journal.state.get('session_id', ''))
                if result['status'] == 'ok':
                    journal.update({'_event': 'review.completed'})
                journal.update({**result, 'phase': 'finished', '_event': 'review.finished'})
    except (ValueError, OSError) as error:
        is_val = type(error) is ValueError
        msg = str(error)
        code = msg if is_val else 'review_record_unavailable'
        result = _cli_output_policy('error_result', {
            'is_value_error': is_val, 'error_message': msg,
        }, {'status': 'blocked', 'failure_code': code, 'next_action': 'inspect_existing_record'})
    projected = _cli_output_policy('project_output', {'result': result}, {
        'stdout_payload': {k: v for k, v in result.items() if k != 'response'},
        'exit_code': 0 if result['status'] == 'ok' else 1,
    })
    print(json.dumps(projected['stdout_payload']))
    return projected['exit_code']


if __name__ == '__main__':
    raise SystemExit(_main())
