"""Owner: observed-review trace ingress; allowed imports: stdlib and verified launcher selection.
Forbidden: normalization rules, providers, workflow writes and model execution.
Caller: explicit offline CLI; tests: test_agent_behavior_trace.
Verification: real ACP journal -> Rust normalizer -> behavior evaluator.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

MAX_BYTES = 4 * 1024 * 1024
_API_ERRORS = frozenset((b'review_record_too_large', b'review_evidence_incomplete',
                         b'review_receipt_mismatch', b'review_event_schema_invalid',
                         b'review_trace_too_large', b'native_trace_rejected'))
_API_ERROR_TEXT = frozenset(code.decode('ascii') for code in _API_ERRORS)
_NEGATIVE_NUM_RE = re.compile(r'^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z')
_CLI_FLAGS = ('--help', '--review-record', '--provider', '--case-id', '--native-executable')
_PROVIDERS = ('codex', 'claude', 'agy')
_FORBIDDEN_PRIVACY_KEYS = frozenset((
    'api_key', 'authorization', 'content', 'prompt', 'request_digest', 'response',
    'runtime_digest', 'runtime_path', 'secret', 'session_id', 'stderr', 'stdout', 'token',
))
_EVENT_KIND_MAP = {
    'review.record_initialized': 'durable_record_written',
    'review.prompt_submitted': 'prompt_submitted',
    'review.session_observed': 'session_observed',
    'review.submission_ambiguous': 'submission_ambiguous',
    'review.startup_retry': 'startup_retry_before_submit',
    'review.cancel_requested': 'cancel_requested',
    'task.cancelled': 'cancel_requested',
    'review.cancel_confirmed': 'cancel_confirmed',
    'worker.cancelled': 'cancel_confirmed',
    'review.empty_result': 'empty_result_detected',
    'task.claimed': 'worker_started',
    'worker.result': 'run_completed',
    'review.completed': 'run_completed',
    'worker.failure': 'worker_failed',
}


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_behavior_trace_policy(operation, payload, fallback):
    if os.environ.get('MORU_LAUNCHER_BACKEND', 'auto') not in ('auto', 'rust'):
        return fallback
    try:
        from support.native_probe_transport import NativeProbe
    except (OSError, ImportError, ValueError):
        return fallback
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request('--completion-probe', operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_reply(status, *, review_record=None, provider=None, case_id=None, native_executable=None,
               exit_code=0, error_kind=None, error_detail=None):
    return {'status': status, 'review_record': review_record, 'provider': provider, 'case_id': case_id,
            'native_executable': native_executable, 'exit_code': exit_code,
            'error_kind': error_kind, 'error_detail': error_detail}


def _parse_cli_args_python(argv):
    record = provider = case_id = executable = None
    extras = []
    after_dd, idx = False, 0
    while idx < len(argv):
        tok, idx = argv[idx], idx + 1
        if after_dd:
            extras.append(tok)
            continue
        if tok == '--':
            after_dd = True
            continue
        if tok == '-h':
            return _cli_reply('help')
        if tok.startswith('-h'):
            return None
        name, has_eq, inline = tok.partition('=')
        option = next((f for f in _CLI_FLAGS if len(name) >= 3 and name.startswith('--') and f.startswith(name)), None)
        if option is None:
            extras.append(tok)
            continue
        if option == '--help':
            return _cli_reply('error', exit_code=2, error_kind='ignored_argument', error_detail='-h/--help') if has_eq else _cli_reply('help')
        if has_eq:
            val = inline
        elif idx < len(argv) and (not argv[idx].startswith('-') or argv[idx] == '-' or bool(_NEGATIVE_NUM_RE.match(argv[idx]))):
            val, idx = argv[idx], idx + 1
        else:
            return _cli_reply('error', exit_code=2, error_kind='expected_argument', error_detail=option)
        if option == '--review-record':
            record = val or '.'
        elif option == '--provider':
            if val not in _PROVIDERS:
                return _cli_reply('error', exit_code=2, error_kind='invalid_choice', error_detail='--provider')
            provider = val
        elif option == '--case-id':
            case_id = val
        else:
            executable = val or '.'
    missing = [f for f, v in (('--review-record', record), ('--provider', provider),
                              ('--case-id', case_id), ('--native-executable', executable)) if v is None]
    if missing:
        return _cli_reply('error', exit_code=2, error_kind='missing_required', error_detail=', '.join(missing))
    if extras:
        return _cli_reply('error', exit_code=2, error_kind='unrecognized_arguments', error_detail=' '.join(extras))
    return _cli_reply('ok', review_record=record, provider=provider, case_id=case_id, native_executable=executable)


def _parse_cli_args(argv):
    fallback = _parse_cli_args_python(argv)
    return None if fallback is None else _exact_behavior_trace_policy('behavior-trace-cli-parse', {'argv': list(argv)}, fallback)


def _validate_journal_policy_python(journal):
    if (not isinstance(journal, dict) or journal.get('phase') != 'finished'
            or not journal.get('runtime_path') or not journal.get('runtime_digest')
            or not isinstance(journal.get('events'), list)):
        return {'valid': False, 'error': 'review_evidence_incomplete', 'event_count': 0,
                'final_status': None, 'stripped_private_keys': []}
    events = journal['events']
    if (not events or not isinstance(events[-1], dict)
            or events[-1].get('event_type') != 'review.finished'
            or events[-1].get('status') != journal.get('status')):
        return {'valid': False, 'error': 'review_receipt_mismatch', 'event_count': 0,
                'final_status': None, 'stripped_private_keys': []}
    if any(not isinstance(e, dict) or not set(e) <= {'event_type', 'status'} for e in events):
        return {'valid': False, 'error': 'review_event_schema_invalid', 'event_count': 0,
                'final_status': None, 'stripped_private_keys': []}
    return {'valid': True, 'error': None, 'event_count': len(events),
            'final_status': events[-1].get('status'),
            'stripped_private_keys': sorted(k for k in journal if k != 'events')}


def _validate_journal_policy(journal):
    return _exact_behavior_trace_policy('behavior-trace-validate-journal', {'journal': journal},
                                        _validate_journal_policy_python(journal))


def _normalize_export_policy_python(payload):
    if not isinstance(payload, dict) or set(payload) != {'schema_version', 'provider', 'case_id', 'events'}:
        return {'valid': False, 'error': 'invalid_input', 'trace': None}
    if type(payload['schema_version']) is not int or payload['schema_version'] != 1:
        return {'valid': False, 'error': 'invalid_schema_version', 'trace': None}
    provider, case_id = payload['provider'], payload['case_id']
    if provider not in _PROVIDERS:
        return {'valid': False, 'error': 'invalid_provider', 'trace': None}
    if not isinstance(case_id, str) or not (1 <= len(case_id) <= 80) or not all(c.isascii() and (c.isalnum() or c in '_-') for c in case_id):
        return {'valid': False, 'error': 'invalid_case_id', 'trace': None}
    events = payload['events'] if isinstance(payload['events'], list) else []
    if not (1 <= len(events) <= 2048):
        return {'valid': False, 'error': 'invalid_events', 'trace': None}
    out, saw_final = [], False
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict) or not set(ev) <= {'event_type', 'status'} or not isinstance(ev.get('event_type'), str):
            return {'valid': False, 'error': 'invalid_event', 'trace': None}
        status = ev.get('status')
        if 'status' in ev and not isinstance(status, str):
            return {'valid': False, 'error': 'invalid_event', 'trace': None}
        ev_type = ev['event_type']
        if ev_type == 'review.finished':
            if saw_final or idx != len(events) - 1:
                return {'valid': False, 'error': 'invalid_final_position', 'trace': None}
            if status not in ('ok', 'blocked', 'needs_inspection'):
                return {'valid': False, 'error': 'invalid_final_status', 'trace': None}
            saw_final = True
            out.append({'kind': 'final', 'status': status})
        else:
            kind = _EVENT_KIND_MAP.get(ev_type)
            if kind is None:
                return {'valid': False, 'error': 'unknown_event', 'trace': None}
            if status is not None:
                return {'valid': False, 'error': 'invalid_event', 'trace': None}
            out.append({'kind': kind})
    if not saw_final:
        return {'valid': False, 'error': 'missing_final', 'trace': None}
    return {'valid': True, 'error': None,
            'trace': {'schema_version': 1, 'runs': [{'provider': provider, 'case_id': case_id, 'events': out}]}}


def _normalize_export_policy(payload):
    return _exact_behavior_trace_policy('behavior-trace-normalize-export', {'input': payload},
                                        _normalize_export_policy_python(payload))


def _privacy_guard_policy_python(mode, payload):
    if mode == 'outbound_payload':
        doc = payload['payload']
        schema_ok = isinstance(doc, dict) and (
            set(doc) == {'schema_version', 'provider', 'case_id', 'events'}
            or set(doc) == {'schema_version', 'runs'}
        )
        found = set()

        def walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k.lower() in _FORBIDDEN_PRIVACY_KEYS:
                        found.add(k)
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(doc)
        forbidden = sorted(found)
        return {'safe': schema_ok and not forbidden, 'schema_ok': schema_ok, 'forbidden_keys': forbidden}
    if mode == 'api_error':
        rc, stdout, stderr, max_bytes = payload['returncode'], payload['stdout'], payload['stderr'], payload['max_bytes']
        if rc == 0 and not stderr and len(stdout.encode('utf-8')) <= max_bytes:
            return {'action': 'accept', 'error': None}
        if rc == 65 and not stderr and stdout in _API_ERROR_TEXT:
            return {'action': 'raise_api_error', 'error': stdout}
        return {'action': 'fallback', 'error': None}
    raise ValueError(f'unsupported privacy guard mode: {mode}')


def _privacy_guard_policy(mode, payload):
    return _exact_behavior_trace_policy('behavior-trace-privacy-guard', {'mode': mode, **payload},
                                        _privacy_guard_policy_python(mode, payload))


def _export_outcome(done, *, api):
    """Keep raw output local and avoid another process on successful exports."""
    code, size, noisy = done.returncode, len(done.stdout), bool(done.stderr)
    if code == 0 and not noisy and size <= MAX_BYTES:
        return 'accept'
    known = api and code == 65 and not noisy and done.stdout in _API_ERRORS
    if api:
        action = 'raise' if known else 'fallback'
    else:
        action = 'fallback' if code == 78 and not noisy and not size else 'reject'
    try:
        plan = _exact_behavior_trace_policy('behavior-trace-outcome', {
            'api': api, 'code': code, 'size': size, 'has_stderr': noisy, 'known_error': known,
        }, {'action': action})
    except (OSError, ValueError, RuntimeError):
        return action
    return plan['action']


def export_review(record, *, provider, case_id, native_executable):
    command = None
    # Surrogate-escaped argv bytes may form valid UTF-8 with a different JSON length.
    if all(type(value) is str and '\0' not in value
           and (value.isascii() or (sys.getfilesystemencoding() == 'utf-8'
                                    and not any('\ud800' <= c <= '\udfff' for c in value)))
           for value in (provider, case_id)):
        try:
            args = argparse.Namespace(review_record=Path(record), provider=provider,
                                      case_id=case_id, native_executable=Path(native_executable))
            command = _native_export_command(args)
        except TypeError:
            pass
    if command is not None:
        try:
            done = _run_native_export([*command, '--api-errors'])
            outcome = _export_outcome(done, api=True)
            if outcome == 'accept':
                return json.loads(done.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        else:
            if outcome == 'raise':
                raise ValueError(done.stdout.decode('ascii'))
    # The reference path owns ambiguous failures and custom executable behavior.
    return _export_review_python(record, provider=provider, case_id=case_id,
                                 native_executable=native_executable)


def _export_review_python(record, *, provider, case_id, native_executable):
    with Path(record).open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('review_record_too_large')
    journal = json.loads(raw)
    if (not isinstance(journal, dict) or journal.get('phase') != 'finished'
            or not journal.get('runtime_path') or not journal.get('runtime_digest')
            or not isinstance(journal.get('events'), list)):
        raise ValueError('review_evidence_incomplete')
    events = journal['events']
    if (not events or not isinstance(events[-1], dict)
            or events[-1].get('event_type') != 'review.finished'
            or events[-1].get('status') != journal.get('status')):
        raise ValueError('review_receipt_mismatch')
    # Pass only the explicit content-free event schema, never response/session text.
    if any(not isinstance(e, dict) or not set(e) <= {'event_type', 'status'} for e in events):
        raise ValueError('review_event_schema_invalid')
    payload = {'schema_version': 1, 'provider': provider, 'case_id': case_id, 'events': events}
    request = json.dumps(payload, allow_nan=False).encode()
    if len(request) > MAX_BYTES:
        raise ValueError('review_trace_too_large')
    done = subprocess.run([str(Path(native_executable).resolve(strict=True)),
                           'offline-trace', '--behavior-trace-probe'],
                          input=request, capture_output=True, timeout=10)
    if done.returncode or done.stderr or len(done.stdout) > MAX_BYTES:
        raise ValueError('native_trace_rejected')
    return json.loads(done.stdout)


def _native_export_command(args):
    """Fuse only the exact source-bound candidate; alternate executables keep their API."""
    if os.environ.get('MORU_LAUNCHER_BACKEND', 'auto') not in ('auto', 'rust'):
        return None
    if any(name in sys.modules for name in ('sitecustomize', 'usercustomize')):
        return None
    try:
        from support.native_launcher_install import artifact_plan
        entry = Path(__file__).resolve()
        plan = artifact_plan(entry.parent.parent, entry)
        if (plan is None or not args.review_record.is_file()
                or args.native_executable.resolve(strict=True) != plan['source'].resolve(strict=True)):
            return None
        return [str(plan['source']), str(entry), '--behavior-review-export',
                str(args.review_record), args.provider, args.case_id,
                str(getattr(sys, 'get_int_max_str_digits', lambda: 0)())]
    except (OSError, ValueError, TypeError, ImportError, AttributeError, RuntimeError):
        return None


def _run_native_export(command):
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)


def _native_export(args):
    command = _native_export_command(args)
    if command is None:
        return False
    done = _run_native_export(command)
    outcome = _export_outcome(done, api=False)
    if outcome == 'fallback':
        # Unsupported JSON encoding/depth/profile: read-only input may use the oracle.
        return False
    if outcome == 'reject':
        raise ValueError('native_trace_rejected')
    # Keep Python's stream encoding/print behavior at the public CLI boundary.
    print(done.stdout.decode('ascii').removesuffix('\n'))
    return True


def _render_trace(result, provider, case_id):
    expected = json.dumps(result)
    # Custom executables may return arbitrary JSON. Only forward known labels
    # from a single normalized run bound to these CLI arguments.
    if (not isinstance(result, dict) or set(result) != {'schema_version', 'runs'}
            or type(result['schema_version']) is not int or result['schema_version'] != 1
            or not isinstance(result['runs'], list) or len(result['runs']) != 1
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', case_id)):
        return expected
    run = result['runs'][0]
    if (not isinstance(run, dict) or set(run) != {'provider', 'case_id', 'events'}
            or run['provider'] != provider or run['case_id'] != case_id):
        return expected
    events = run['events']
    if not isinstance(events, list) or not 1 <= len(events) <= 2048:
        return expected
    final = events[-1]
    if (not isinstance(final, dict) or set(final) != {'kind', 'status'} or final['kind'] != 'final'
            or final['status'] not in ('ok', 'blocked', 'needs_inspection')):
        return expected
    kinds = []
    for event in events[:-1]:
        if not isinstance(event, dict) or set(event) != {'kind'} or event['kind'] not in _EVENT_KIND_MAP.values():
            return expected
        kinds.append(event['kind'])
    return _exact_behavior_trace_policy('behavior-trace-render', {
        'provider': provider, 'case_id': case_id, 'kinds': kinds, 'status': final['status'],
    }, {'text': expected})['text']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review-record', required=True, type=Path)
    parser.add_argument('--provider', required=True, choices=('codex', 'claude', 'agy'))
    parser.add_argument('--case-id', required=True)
    parser.add_argument('--native-executable', required=True, type=Path)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv)
    if parsed is not None and parsed['status'] == 'ok':
        args = argparse.Namespace(
            review_record=Path(parsed['review_record']),
            provider=parsed['provider'],
            case_id=parsed['case_id'],
            native_executable=Path(parsed['native_executable']),
        )
    else:
        args = parser.parse_args(argv)
    try:
        if _native_export(args):
            return
        result = _export_review_python(args.review_record, provider=args.provider, case_id=args.case_id,
                                       native_executable=args.native_executable)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        parser.exit(1, 'Observed trace export failed; inspect the local record and native candidate.\n')
    print(_render_trace(result, args.provider, args.case_id))


if __name__ == '__main__':
    main()
