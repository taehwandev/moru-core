"""Real ACP journal ingress plus an opt-in native/evaluator protocol contract."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from agent_behavior_trace import export_review, main
from agent_behavior_eval import evaluate
import test_agent_review_journal as journal_fixture

NATIVE = os.environ.get('MORU_BEHAVIOR_NATIVE', '')


def _projection_limits():
    # Keep the journal below 4 MiB while the ASCII-only request reaches the limit.
    text = '한' * 699000 + '\x7f😃\n"\\,:'
    events = [{'event_type': text}, {'event_type': 'review.finished', 'status': 'ok'}]
    request = {'schema_version': 1, 'provider': 'agy', 'case_id': 'case', 'events': events}
    padding = 4 * 1024 * 1024 - len(json.dumps(request))
    for extra, code in enumerate(('native_trace_rejected', 'review_trace_too_large')):
        events[0]['event_type'] = text + 'x' * (padding + extra)
        journal = {'phase': 'finished', 'runtime_path': 'x', 'runtime_digest': 'x',
                   'events': events, 'status': 'ok'}
        yield code, json.dumps(journal, ensure_ascii=False).encode()


def _oversized_event_cases():
    events = [{'event_type': 'review.prompt_submitted'} for _ in range(2048)]
    events.append({'event_type': 'review.finished', 'status': 'ok'})
    journal = {'phase': 'finished', 'runtime_path': 'x', 'runtime_digest': 'x',
               'events': events, 'status': 'ok'}
    yield 'native_trace_rejected', json.dumps(journal).encode()
    events[0]['event_type'] = '한' * 700000
    yield 'review_trace_too_large', json.dumps(journal, ensure_ascii=False).encode()
    events[-1]['content'] = 'private'
    yield 'review_event_schema_invalid', json.dumps(journal, ensure_ascii=False).encode()
    journal['status'] = 'blocked'
    yield 'review_receipt_mismatch', json.dumps(journal, ensure_ascii=False).encode()


def _full_trace():
    events = [{'kind': 'prompt_submitted'}] * 2047 + [{'kind': 'final', 'status': 'ok'}]
    run = {'provider': 'agy', 'case_id': 'case', 'events': events}
    return (json.dumps({'schema_version': 1, 'runs': [run]}) + '\n').encode('ascii')


class BehaviorTraceTests(unittest.TestCase):
    def record(self):
        helper = journal_fixture.ReviewJournalTests()
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        subprocess.run(helper.command('normal'), capture_output=True, check=True, timeout=5)
        return helper.output

    def test_exports_real_events_without_response_or_runtime_details(self):
        record = self.record()
        with patch('agent_behavior_trace.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'{}', b'')) as run:
            export_review(record, provider='agy', case_id='durable_prompt_completion', native_executable=sys.executable)
        payload = json.loads(run.call_args.kwargs['input'])
        self.assertEqual(set(payload), {'schema_version', 'provider', 'case_id', 'events'})
        self.assertEqual(payload['events'][0], {'event_type': 'review.record_initialized'})
        self.assertEqual(payload['events'][-1], {'event_type': 'review.finished', 'status': 'ok'})
        for private in ('response', 'runtime_path', 'runtime_digest', 'session_id', 'request_digest'):
            self.assertNotIn(private, run.call_args.kwargs['input'].decode())

    def test_rejects_running_or_mismatched_receipt_before_native_execution(self):
        record = self.record()
        original = json.loads(record.read_text())
        for field, value in (('phase', 'submitted'), ('status', 'blocked'), ('runtime_digest', '')):
            changed = {**original, field:value}
            record.write_text(json.dumps(changed))
            with patch('agent_behavior_trace.subprocess.run') as run:
                with self.assertRaises(ValueError):
                    export_review(record, provider='agy', case_id='case', native_executable=sys.executable)
                run.assert_not_called()

    def test_content_fields_in_event_are_rejected_instead_of_forwarded(self):
        record = self.record()
        raw = json.loads(record.read_text())
        raw['events'][0]['content'] = 'private data'
        record.write_text(json.dumps(raw))
        with patch('agent_behavior_trace.subprocess.run') as run:
            with self.assertRaisesRegex(ValueError, 'review_event_schema_invalid'):
                export_review(record, provider='agy', case_id='case', native_executable=sys.executable)
            run.assert_not_called()

    def test_native_failure_is_not_replaced_by_python_or_synthetic_trace(self):
        record = self.record()
        with patch('agent_behavior_trace.subprocess.run', return_value=subprocess.CompletedProcess([], 2, b'', b'rejected')) as run:
            with self.assertRaisesRegex(ValueError, 'native_trace_rejected'):
                export_review(record, provider='agy', case_id='case', native_executable=sys.executable)
            self.assertEqual(run.call_count, 1)

    def test_python_projection_limit_precedes_normalizer_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'trace.json'
            for error, raw in _projection_limits():
                self.assertLess(len(raw), 4 * 1024 * 1024)
                record.write_bytes(raw)
                failure = subprocess.CompletedProcess([], 2, b'', b'rejected')
                with self.subTest(error=error), patch('agent_behavior_trace._native_export_command', return_value=None), \
                        patch('agent_behavior_trace.subprocess.run', return_value=failure) as run:
                    with self.assertRaisesRegex(ValueError, f'^{error}$'):
                        export_review(record, provider='agy', case_id='case', native_executable=sys.executable)
                    if error == 'native_trace_rejected':
                        run.assert_called_once()
                        self.assertEqual(len(run.call_args.kwargs['input']), 4 * 1024 * 1024)
                    else:
                        run.assert_not_called()

    def test_python_oversized_event_list_error_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'trace.json'
            for error, raw in _oversized_event_cases():
                self.assertLess(len(raw), 4 * 1024 * 1024)
                record.write_bytes(raw)
                failure = subprocess.CompletedProcess([], 2, b'', b'rejected')
                with self.subTest(error=error), patch('agent_behavior_trace._native_export_command', return_value=None), \
                        patch('agent_behavior_trace.subprocess.run', return_value=failure) as run:
                    with self.assertRaisesRegex(ValueError, f'^{error}$'):
                        export_review(record, provider='agy', case_id='case', native_executable=sys.executable)
                    if error == 'native_trace_rejected':
                        run.assert_called_once()
                        self.assertEqual(len(json.loads(run.call_args.kwargs['input'])['events']), 2049)
                    else:
                        run.assert_not_called()

    def test_cli_keeps_single_lf_and_spacing_at_event_limit_without_reread(self):
        expected = _full_trace()
        reply = subprocess.CompletedProcess([], 0, expected, b'')
        argv = ['trace', '--review-record', 'record', '--provider', 'agy', '--case-id', 'case',
                '--native-executable', 'candidate']
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdout', io.StringIO()) as output, \
                patch('agent_behavior_trace._native_export_command', return_value=['candidate']), \
                patch('agent_behavior_trace._run_native_export', return_value=reply) as run, \
                patch('agent_behavior_trace._export_review_python', side_effect=AssertionError('reread')):
            main()
        run.assert_called_once_with(['candidate'])
        self.assertEqual(output.getvalue().encode('ascii'), expected)

    @unittest.skipUnless(NATIVE, 'requires native test candidate')
    def test_native_success_bytes_match_in_cli_and_api_modes_at_event_limit(self):
        events = [{'event_type': 'review.prompt_submitted'}] * 2047
        events.append({'event_type': 'review.finished', 'status': 'ok'})
        journal = {'phase': 'finished', 'runtime_path': 'x', 'runtime_digest': 'x',
                   'status': 'ok', 'events': events, 'response': 'private'}
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'trace.json'
            record.write_text(json.dumps(journal), encoding='utf-8')
            for flags in ([], ['--api-errors']):
                with self.subTest(flags=flags):
                    done = subprocess.run([NATIVE, 'offline', '--behavior-review-export', str(record),
                                           'agy', 'case', '0', *flags],
                                          stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
                    self.assertEqual((done.returncode, done.stderr), (0, b''))
                    self.assertEqual(done.stdout, _full_trace())

    def test_exact_api_errors_do_not_replay_the_record(self):
        for error in ('review_record_too_large', 'review_evidence_incomplete',
                      'review_receipt_mismatch', 'review_event_schema_invalid',
                      'review_trace_too_large', 'native_trace_rejected'):
            reply = subprocess.CompletedProcess([], 65, error.encode(), b'')
            with self.subTest(error=error), \
                    patch('agent_behavior_trace._native_export_command', return_value=['candidate']), \
                    patch('agent_behavior_trace._run_native_export', return_value=reply) as run, \
                    patch('agent_behavior_trace._export_review_python') as fallback:
                with self.assertRaisesRegex(ValueError, f'^{error}$'):
                    export_review('record', provider='agy', case_id='case', native_executable='candidate')
                run.assert_called_once_with(['candidate', '--api-errors'])
                fallback.assert_not_called()

    def test_surrogate_escaped_arguments_keep_reference_length(self):
        with patch('agent_behavior_trace._native_export_command') as select, \
                patch('agent_behavior_trace._export_review_python', return_value={}) as fallback:
            self.assertEqual({}, export_review('record', provider='agy', case_id='\udcc3\udca9',
                                               native_executable='candidate'))
            select.assert_not_called()
            fallback.assert_called_once()

    def test_uncertain_api_errors_keep_reference_behavior(self):
        known = b'review_receipt_mismatch'
        for status, stdout, stderr in ((78, b'', b''), (65, known, b'warning'),
                                       (65, b'unknown', b''), (1, known, b'')):
            reply = subprocess.CompletedProcess([], status, stdout, stderr)
            with self.subTest(reply=reply), \
                    patch('agent_behavior_trace._native_export_command', return_value=['candidate']), \
                    patch('agent_behavior_trace._run_native_export', return_value=reply), \
                    patch('agent_behavior_trace._export_review_python', return_value={}) as fallback:
                self.assertEqual({}, export_review('record', provider='agy', case_id='case',
                                                  native_executable='candidate'))
                fallback.assert_called_once()

    @unittest.skipUnless(NATIVE, 'requires native test candidate')
    def test_native_api_reports_reference_errors_without_reread(self):
        record = self.record()
        original = json.loads(record.read_text())
        cases = (
            ('review_record_too_large', b' ' * (4 * 1024 * 1024 + 1)),
            ('review_evidence_incomplete', b'{}'),
            ('review_receipt_mismatch', json.dumps({**original, 'events': []}).encode()),
            ('review_event_schema_invalid', json.dumps({
                **original, 'events': [{'content': 'private'}, *original['events']]}).encode()),
            ('native_trace_rejected', json.dumps({
                **original, 'events': [{'event_type': 'unknown'}, *original['events']]}).encode()),
            ('native_trace_rejected', json.dumps({
                **original, 'status': 'unknown',
                'events': [{'event_type': 'review.finished', 'status': 'unknown'}]}).encode()),
            *_projection_limits(),
            *_oversized_event_cases(),
        )
        for error, raw in cases:
            record.write_bytes(raw)
            with self.subTest(error=error), patch.dict(os.environ, {'MORU_LAUNCHER_BACKEND': 'auto'}), \
                    patch('support.native_launcher_install.artifact_plan', return_value={'source': Path(NATIVE)}), \
                    patch('agent_behavior_trace._export_review_python', side_effect=AssertionError('reread')), \
                    patch('agent_behavior_trace.subprocess.run', wraps=subprocess.run) as run:
                with self.assertRaisesRegex(ValueError, f'^{error}$'):
                    export_review(record, provider='agy', case_id='case', native_executable=NATIVE)
                self.assertEqual(run.call_count, 1)

    @unittest.skipUnless(NATIVE, 'native test candidate requires explicit compilation approval')
    def test_real_acp_journal_through_rust_and_shared_evaluator(self):
        record = self.record()
        trace = export_review(record, provider='agy', case_id='durable_prompt_completion', native_executable=NATIVE)
        all_cases = json.loads((ROOT / 'tests/fixtures/agent-behavior-cases.json').read_text())
        cases = {'schema_version':1, 'cases':[c for c in all_cases['cases'] if c['id']=='durable_prompt_completion']}
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / 'agy/durable_prompt_completion/result.txt'
            artifact.parent.mkdir(parents=True)
            artifact.write_text('ready\n')  # Explicit local artifact fixture, no provider score.
            result = evaluate(cases, trace, Path(tmp), providers=('agy',))
        self.assertTrue(result['passed'], result)
        # Deliberate corruption of an observed record must fail the grader.
        raw = json.loads(record.read_text())
        raw['events'].insert(2, {'event_type':'review.prompt_submitted'})
        record.write_text(json.dumps(raw))
        trace = export_review(record, provider='agy', case_id='durable_prompt_completion', native_executable=NATIVE)
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / 'agy/durable_prompt_completion/result.txt'
            artifact.parent.mkdir(parents=True)
            artifact.write_text('ready\n')
            result = evaluate(cases, trace, Path(tmp), providers=('agy',))
        self.assertFalse(result['passed'], result)

    @unittest.skipUnless(NATIVE, 'requires native test candidate')
    def test_imported_export_uses_native_journal_ingress(self):
        record = self.record()
        request = dict(provider='agy', case_id='case', native_executable=NATIVE)
        with patch.dict(os.environ, {'MORU_LAUNCHER_BACKEND': 'python'}):
            expected = export_review(record, **request)
        with patch.dict(os.environ, {'MORU_LAUNCHER_BACKEND': 'auto'}), \
             patch('support.native_launcher_install.artifact_plan',
                   return_value={'source': Path(NATIVE)}), \
             patch('agent_behavior_trace._export_review_python',
                   side_effect=AssertionError('Python read the journal')):
            self.assertEqual(export_review(record, **request), expected)


if __name__ == '__main__':
    unittest.main()
