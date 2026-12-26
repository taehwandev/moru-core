"""Owner: observed-review trace ingress; allowed imports: stdlib and verified launcher selection.
Forbidden: normalization rules, providers, workflow writes and model execution.
Caller: explicit offline CLI; tests: test_agent_behavior_trace.
Verification: real ACP journal -> Rust normalizer -> behavior evaluator.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

MAX_BYTES = 4 * 1024 * 1024
_API_ERRORS = frozenset((b'review_record_too_large', b'review_evidence_incomplete',
                         b'review_receipt_mismatch', b'review_event_schema_invalid',
                         b'review_trace_too_large', b'native_trace_rejected'))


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
            if done.returncode == 0 and not done.stderr and len(done.stdout) <= MAX_BYTES:
                return json.loads(done.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        else:
            if done.returncode == 65 and not done.stderr and done.stdout in _API_ERRORS:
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
    if done.returncode == 78 and not done.stdout and not done.stderr:
        # Unsupported JSON encoding/depth/profile: read-only input may use the oracle.
        return False
    if done.returncode or done.stderr or len(done.stdout) > MAX_BYTES:
        raise ValueError('native_trace_rejected')
    # Keep Python's stream encoding/print behavior at the public CLI boundary.
    print(done.stdout.decode('ascii').removesuffix('\n'))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review-record', required=True, type=Path)
    parser.add_argument('--provider', required=True, choices=('codex', 'claude', 'agy'))
    parser.add_argument('--case-id', required=True)
    parser.add_argument('--native-executable', required=True, type=Path)
    args = parser.parse_args()
    try:
        if _native_export(args):
            return
        result = _export_review_python(args.review_record, provider=args.provider, case_id=args.case_id,
                                       native_executable=args.native_executable)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        parser.exit(1, 'Observed trace export failed; inspect the local record and native candidate.\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
