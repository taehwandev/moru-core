"""Real verification receipts, provenance, skipped targets and finding closure."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import agent_verification_hook as verify
from agent_gate_evidence import gate_evidence_path_for_preflight, record_gate_evidence
from agent_run_registry import register_run
from agent_verification_receipts import ExecutionReceipts


class ReceiptFixture:
    def __init__(self, root, gates=None):
        self.project = Path(root).resolve()
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        (self.project / '.gitignore').write_text('.moru/\n__pycache__/\n')
        (self.project / 'tests').mkdir()
        self.write_test()
        subprocess.run(['git', '-C', str(self.project), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.project), '-c', 'user.name=Test',
                        '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        path = self.project / '.moru' / 'runs' / ('a' * 32) / 'preflight.json'
        self.bind(path, self.project, gates=gates)

    def bind(self, path, rules, *, gates=None):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.session = {'runtime': 'codex', 'session_id': 'receipt-fixture'}
        route = {'command': 'task', 'gates': gates or ['tests']}
        run = register_run(self.project, self.path, route, {'request': 'verify fixture'})
        self.preflight = {'project': str(self.project), 'rules': str(rules),
            'runtime_session': self.session, 'agent_run_id': run['run_id'], 'route': route}
        self.path.write_text(json.dumps(self.preflight))
        self.args = SimpleNamespace(project=self.project, rules=rules, evidence=self.path,
            test_directory='tests', test_pattern='test_*.py', test_selector=[], verify_timeout=10)

    def write_test(self, body='self.assertTrue(True)'):
        (self.project / 'tests' / 'test_sample.py').write_text(
            'import unittest\nfrom pathlib import Path\nclass Case(unittest.TestCase):\n'
            '    def test_ok(self):\n        ' + body + '\n'
            '    @unittest.skip("fixture")\n    def test_skip(self):\n        pass\n')

    def run(self, selectors=()):
        self.args.test_selector = list(selectors)
        self.output = io.StringIO()
        with patch.object(verify, 'runtime_session', return_value=self.session), \
                patch.object(verify, 'resolve_runtime_evidence', return_value=self.path), \
                contextlib.redirect_stdout(self.output), contextlib.redirect_stderr(io.StringIO()):
            return verify.verification_hook(self.args)

    def ledger(self):
        return json.loads(gate_evidence_path_for_preflight(self.path).read_text())

    def execution(self):
        return json.loads(self.ledger()['entries'][-1]['fields']['execution'])

    def ref(self, selector='test_sample.Case.test_ok'):
        return {'receipt_ref': 'a' * 32, 'execution_id': self.execution()['id'], 'selector': selector}


class ExecutionReceiptTests(unittest.TestCase):
    def fixture(self, **kwargs):
        temp = tempfile.TemporaryDirectory(prefix="moru proof '")
        self.addCleanup(temp.cleanup)
        return ReceiptFixture(temp.name, **kwargs)

    def test_actual_receipt_keeps_argument_boundaries_and_execution_identity(self):
        f = self.fixture()
        self.assertEqual(0, f.run(['test_sample.Case.test_ok']))
        result = ExecutionReceipts(f.project, f.project).inspect(
            f.path, selectors=['test_sample.Case.test_ok'])
        self.assertTrue(result['ok'], result)
        self.assertEqual(f.execution()['id'], result['id'])
        self.assertEqual(['test_sample.Case.test_ok'], result['passed_ids'])
        self.assertEqual(1, result['tests_run'])

    def test_receipt_identity_checks_apply_to_local_and_stale_native_success(self):
        import agent_verification_receipts as receipts

        f = self.fixture()
        key = receipts.evidence_binding_key(f.project, f.path)
        cases = [({'agent_run_id': 'another-run'}, 'foreign_preflight_binding'),
                 ({'project': str(f.project.parent)}, 'foreign_preflight_binding'),
                 ({'rules': str(f.project.parent)}, 'foreign_preflight_binding'),
                 ({'rules': None}, 'invalid_verification_binding')]
        for session in (None, {}, {'runtime': 'codex'}, {'session_id': 'only'},
                        dict(f.session, runtime=True), dict(f.session, session_id=['other']),
                        dict(f.session, runtime='\x1f'), dict(f.session, session_id=' ')):
            cases.append(({'runtime_session': session}, 'invalid_verification_binding'))
        for gates in (None, [], 'tests', ['report'], {'tests': 1}, ['tests', 1], ['tests', ' ']):
            cases.append(({'route': dict(f.preflight['route'], gates=gates)}, 'invalid_verification_binding'))
        for changes, reason in cases:
            preflight = dict(f.preflight, **changes)
            # Even a matching route fingerprint is insufficient for malformed gates.
            run = dict(run_id=f.preflight['agent_run_id'],
                       route_fingerprint=receipts.route_fingerprint(preflight['route']))
            raw = json.dumps(preflight).encode()
            f.path.write_bytes(raw)
            legacy = (preflight, hashlib.sha256(raw).hexdigest(), '0' * 64)
            for native in (False, True):
                with (self.subTest(changes=changes, native=native),
                      patch.object(receipts, 'active_run_bindings', return_value={key: run}),
                      patch.object(receipts, '_native_bound_preflight', return_value=legacy if native else None),
                      patch.object(receipts, '_native_verify_unchanged', side_effect=AssertionError),
                      self.assertRaisesRegex(receipts._ReceiptError, reason)):
                    receipts._bound(f.project, f.project, f.path)

    def test_receipt_generation_matches_in_python_and_after_legacy_native_success(self):
        import agent_verification_receipts as receipts

        f = self.fixture()
        ledger = gate_evidence_path_for_preflight(f.path)
        ledger.write_bytes(b'{}')
        key = receipts.evidence_binding_key(f.project, f.path)
        run = dict(run_id=f.preflight['agent_run_id'],
                   route_fingerprint=receipts.route_fingerprint(f.preflight['route']))
        missing = object()
        cases = [(missing, missing, True), (missing, 0, True), (0, missing, True),
                 (2, 2, True), (2, 1, False), (2**80, 2**80, True), (2**80, 0, False)]
        for bad in (None, False, True, 0.0, 1.5, '0', '1', -1, [], {}):
            cases.extend([(bad, missing, False), (missing, bad, False), (bad, bad, False)])

        for session_gen, run_gen, valid in cases:
            session = dict(f.session)
            registered = dict(run)
            if session_gen is not missing:
                session['resume_generation'] = session_gen
            if run_gen is not missing:
                registered['resume_generation'] = run_gen
            preflight = dict(f.preflight, runtime_session=session)
            raw = json.dumps(preflight).encode()
            f.path.write_bytes(raw)
            legacy = (preflight, hashlib.sha256(raw).hexdigest(), hashlib.sha256(b'{}').hexdigest())
            for native in (False, True):
                with (self.subTest(session=session_gen, registry=run_gen, native=native),
                      patch.object(receipts, 'active_run_bindings', return_value={key: registered}),
                      patch.object(receipts, '_native_bound_preflight', return_value=legacy if native else None),
                      patch.object(receipts, '_native_verify_unchanged', return_value=True) as final_check):
                    if valid:
                        self.assertEqual(receipts._bound(f.project, f.project, f.path), (preflight, []))
                    else:
                        with self.assertRaisesRegex(receipts._ReceiptError, 'invalid_verification_binding'):
                            receipts._bound(f.project, f.project, f.path)
                    self.assertEqual(final_check.call_count, int(native and valid))

    def test_receipt_reads_only_bound_rows_without_folding_gates(self):
        import agent_verification_receipts as receipts

        f = self.fixture()
        self.assertEqual(0, f.run())
        ledger = gate_evidence_path_for_preflight(f.path)
        raw = ledger.read_bytes()
        expected = json.loads(raw)['entries']
        self.assertGreaterEqual(len(expected), 2)
        preflight = f.path.read_bytes()
        bindings = receipts.active_run_bindings(f.project, frozenset({'running', 'completed'}))
        bound = dict(ok=True, preflight=json.loads(preflight),
                     preflight_sha256=hashlib.sha256(preflight).hexdigest(),
                     ledger_sha256=hashlib.sha256(raw).hexdigest())
        with (patch.object(receipts, 'active_run_bindings', return_value=bindings),
              patch.object(receipts.NativeProbe, 'available', return_value=True),
              patch.object(receipts.NativeProbe, 'request', side_effect=lambda _, op, payload:
                           bound if payload['mode'] == 'bound_preflight' else dict(ok=True, nonce=payload['nonce'])) as probe,
              patch.object(receipts, '_bounded', wraps=receipts._bounded) as read,
              patch('agent_gate_evidence._admitted_fold_entries', side_effect=AssertionError('fold'))):
            self.assertEqual(receipts._bound(f.project, f.project, f.path)[1], expected)
            read.assert_called_once_with(ledger, 8 * 1024 * 1024)
            self.assertEqual([call.args[2]['mode'] for call in probe.call_args_list],
                             ['bound_preflight', 'verify_unchanged'])
            # A substituted copy can disappear again before the final recheck.
            probe.side_effect = [bound, {'ok': True}]
            read.return_value = b'{}'
            with self.assertRaisesRegex(receipts._ReceiptError, 'verification_changed_during_read'):
                receipts._bound(f.project, f.project, f.path)
            read.return_value = raw
            probe.side_effect = [bound, {'ok': False, 'reason': 'verification_changed_during_read'}]
            with self.assertRaisesRegex(receipts._ReceiptError, 'verification_changed_during_read'):
                receipts._bound(f.project, f.project, f.path)

    def test_receipt_fallback_pins_ledger_and_rejects_invalid_bindings(self):
        import agent_verification_receipts as receipts

        f = self.fixture()
        self.assertEqual(0, f.run())
        ledger = gate_evidence_path_for_preflight(f.path)
        raw = ledger.read_bytes()
        original = json.loads(raw)
        with (patch.object(receipts.NativeProbe, 'available', return_value=False),
              patch('agent_gate_evidence.read_gate_evidence_ledger', side_effect=AssertionError('reread')),
              patch.object(receipts, '_bounded', wraps=receipts._bounded) as read):
            self.assertEqual(receipts._bound(f.project, f.project, f.path)[1], original['entries'])
            self.assertEqual([call.args[0] for call in read.call_args_list], [f.path, ledger, ledger, f.path])
            with patch.object(receipts, '_bounded', side_effect=[f.path.read_bytes(), raw, b'{}']):
                with self.assertRaisesRegex(receipts._ReceiptError, 'verification_changed_during_read'):
                    receipts._bound(f.project, f.project, f.path)
            ledger.write_bytes(b'{}')
            self.assertEqual(receipts._bound(f.project, f.project, f.path)[1], [])
            for key, value in (('preflight_evidence', str(ledger)), ('schema_version', -1),
                               ('preflight_evidence_sha256', '0' * 64), ('route_fingerprint', 'other'),
                               ('invalid_json', True), ('malformed', None)):
                with self.subTest(key=key):
                    ledger.write_text('{' if value is None else json.dumps({**original, key: value}))
                    with self.assertRaisesRegex(receipts._ReceiptError, 'invalid_gate_ledger_binding'):
                        receipts._bound(f.project, f.project, f.path)

    def test_native_receipt_and_timeline_use_admitted_evidence_with_fallback(self):
        f = self.fixture()
        self.assertEqual(0, f.run())
        earlier = f.execution()['id']
        with patch.object(verify, 'execute_unittest', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                f.run()
        from agent_verification_receipts import NativeProbe
        reader = ExecutionReceipts(f.project)
        with patch.object(NativeProbe, 'available', return_value=False):
            expected = reader.history(f.path)
        self.assertEqual([False, True], [fact['pending'] for fact in expected])

        positions = [2, 0]

        def probe(protocol, operation, payload):
            self.assertEqual('--completion-probe', protocol)
            if operation == 'verification-receipt-fact':
                self.assertEqual(f.preflight['runtime_session'],
                                 json.loads(payload['snapshot_json'])['session'])
                return next(fact for fact in expected if fact['id'] == payload['data']['id'])
            self.assertEqual('verification-receipt-timeline', operation)
            if len(payload['facts']) == 1:
                self.assertTrue(payload['facts'][0]['pending'])
                self.assertEqual(expected[0]['test_directory'], payload['target']['test_directory'])
                return reply
            self.assertEqual([True, False, True], [fact['pending'] for fact in payload['facts']])
            return {'positions': positions}

        with patch.object(NativeProbe, 'available', return_value=True), \
                patch.object(NativeProbe, 'request', side_effect=probe) as request:
            self.assertEqual(expected, reader.history(f.path))
            # An incomplete reply that drops the terminal row must fall back.
            positions[:] = [0]
            self.assertEqual(expected, reader.history(f.path))
            positions[:] = [1]
            self.assertEqual(expected, reader.history(f.path))
            for reply in ({'invalidated_by': 0}, {'invalidated_by': True}, {'invalidated_by': 9},
                          {'positions': []}, {'positions': [0]}):
                self.assertEqual('later_matching_verification_failed',
                                 reader.inspect(f.path, execution_id=earlier)['reason'])
            self.assertIn('verification-receipt-fact', [call.args[1] for call in request.call_args_list])

    def test_overlapping_failed_ids_bind_distinct_failures_in_timeline_and_coverage(self):
        import agent_verification_receipts as receipts

        ids = ['other.Case.test_' + '한' * 50 + str(i) for i in range(350)]
        newest = [dict(id=f'{i:032x}', inputs_sha256='b' * 64, pattern='test*.py', pending=False,
                       successful=False, passed_ids=[], passed_selectors=[], failed_ids=ids[i:] + [ids[-1]],
                       ids_complete=True, selectors=['a'], test_directory='tests') for i in range(15)]
        newest[3]['failed_ids'].append('unittest.loader._FailedTest.a')
        newest[7] = dict(newest[7], ids_complete=False, test_directory='other')
        newest.append(dict(newest[0], id='f' * 32, successful=True, selectors=['a', 'b'],
                           passed_ids=['a.Case.test', 'b.Case.test'], failed_ids=[]))
        original = json.dumps(newest)
        self.assertGreater(len(original), 1024 * 1024)
        facts = list(enumerate(newest))
        target = dict(test_directory='tests', selectors=['a.Case'])
        with (patch.object(receipts, '_admitted_facts', return_value=facts),
              patch.object(receipts.NativeProbe, 'available', return_value=True),
              patch.object(receipts.NativeProbe, 'request') as probe):
            for pos in (3, 7, 2, True):
                probe.return_value = {'invalidated_by': pos}
                result = list(receipts._timeline([], {}, None, live=True, target=target))
                self.assertEqual(result, [facts[3]] if pos == 3 else list(reversed(facts)))
                self.assertLess(len(json.dumps(probe.call_args.args[2])), 1024 * 1024)
            valid = [['b', 'f' * 32]]
            for reverse in (False, True):
                rows = newest if reverse else newest[::-1]
                for pairs in (valid, [['a', 'f' * 32], *valid], [], None):
                    probe.return_value = {'coverage': pairs} if pairs is not None else None
                    with patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local:
                        actual, _ = receipts.covered_execution_plan(
                            rows, ['a', 'b'], 'tests', None, admitted_newest=reverse)
                    self.assertEqual(actual, {'b': 'f' * 32})
                    self.assertEqual(local.called, pairs is not valid)
                    payload = probe.call_args.args[2]
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    table = payload['failure_sets']
                    for item, ref in zip(rows, payload['indexed_facts']):
                        if not item['successful']:
                            row = table['sets'][ref['failure_set']]
                            self.assertEqual([table['ids'][i] for i in row['failed_slots']], item['failed_ids'])
                            self.assertEqual(row['ids_complete'], item['ids_complete'])
        self.assertEqual(json.dumps(newest), original)

    def test_large_timeline_pairs_original_rows_and_rechecks_shared_failure_witness(self):
        import agent_verification_receipts as receipts

        ids = ['other.Case.test_' + '한' * 50 + str(i) for i in range(350)]
        self.assertLess(sum(len(v.encode()) for v in ids), 65536)
        rows = [dict(id=f'{i:032x}', inputs_sha256='a' * 64, pattern='test*.py', pending=False,
                     successful=False, passed_ids=['passed'], passed_selectors=[], failed_ids=ids.copy(),
                     ids_complete=True, selectors=['sample'], test_directory='tests') for i in range(14)]
        # The paired start is suppressed. Only the incomplete failure in
        # the same directory invalidates the requested selector.
        rows[0] = dict(rows[0], successful=True, passed_ids=ids.copy(), failed_ids=[])
        rows[1] = dict(rows[0], successful=False, pending=True, passed_ids=[], ids_complete=False)
        rows[4] = dict(rows[4], ids_complete=False)
        rows[7] = dict(rows[7], ids_complete=False, test_directory='elsewhere')
        facts = list(enumerate(rows))
        target = dict(test_directory='tests', selectors=['sample.Case'])
        self.assertGreater(len(json.dumps(rows)), 1024 * 1024)
        paired = list(receipts._pair_timeline(facts))
        self.assertEqual([pos for pos, row in paired if receipts._invalidates(row, target)], [4])
        positions = [pos for pos, _ in paired]
        with (patch.object(receipts, '_admitted_facts', return_value=facts),
              patch.object(receipts.NativeProbe, 'available', return_value=True),
              patch.object(receipts.NativeProbe, 'request', return_value={'positions': positions}) as probe):
            history = list(receipts._timeline([], {}, None, live=True))
            self.assertEqual(history, paired)
            self.assertIs(history[0][1], rows[-1])
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertEqual(set(payload['facts'][0]),
                             {'id', 'inputs_sha256', 'pattern', 'test_directory', 'pending'})
            for reply in ({'invalidated_by': 4}, {'invalidated_by': 1}, {'invalidated_by': 7},
                          {'invalidated_by': 3}, {'invalidated_by': False}, {'positions': [0]}, None):
                probe.return_value = reply
                got = list(receipts._timeline([], {}, None, live=True, target=target))
                self.assertEqual(got, [facts[4]] if reply == {'invalidated_by': 4} else paired)
                payload = probe.call_args.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                self.assertNotIn('facts', payload)
                self.assertEqual(len(payload['failure_sets']), 3)
                for original, row in zip(rows, payload['timeline']):
                    self.assertNotIn('passed_ids', row)
                    if not original['successful']:
                        failure = payload['failure_sets'][row['failure_set']]
                        self.assertEqual(failure, {k: original[k] for k in
                                                   ('failed_ids', 'ids_complete', 'selectors')})

    def test_projection_binds_witnesses_and_snapshot_to_local_evidence(self):
        f = self.fixture()
        self.assertEqual(0, f.run(['test_sample']))
        from agent_verification_receipts import NativeProbe
        reader = ExecutionReceipts(f.project)
        with patch.object(NativeProbe, 'available', return_value=False):
            fact, = reader.history(f.path)
        target = ['test_sample.Case.test_ok']
        with patch.object(NativeProbe, 'available', return_value=True), \
                patch.object(NativeProbe, 'request') as probe:
            for positions in ([0], [False], [-1], [], [999], None):
                probe.return_value = {**fact, 'matches': positions}
                result = reader.inspect(f.path, selectors=target)
                self.assertTrue(result['ok'])
                self.assertNotIn('matches', result)
                self.assertTrue({'required', 'data', 'snapshot_json'}.isdisjoint(result))
                self.assertEqual(target, probe.call_args.args[2]['required'])
                self.assertEqual('missing_required_selector', reader.inspect(
                    f.path, selectors=['test_sample.Case.test_skip'])['reason'])
            probe.return_value = {**fact, 'inputs_sha256': '0' * 64, 'matches': [0]}
            self.assertEqual(fact['inputs_sha256'], reader.inspect(
                f.path, selectors=target)['inputs_sha256'])

    def test_a_skipped_target_is_not_proven_by_another_passing_target(self):
        f = self.fixture()
        self.assertEqual(0, f.run(['test_sample']))
        result = ExecutionReceipts(f.project, f.project).inspect(
            f.path, selectors=['test_sample.Case.test_skip'])
        self.assertFalse(result['ok'])
        self.assertEqual('missing_required_selector', result['reason'])

    def test_flat_coverage_binds_latest_success_and_later_invalidations(self):
        from agent_verification_receipts import NativeProbe, covered_executions

        first = dict(id='a' * 32, successful=True, test_directory='tests',
                     passed_ids=['case.test'], passed_selectors=[], selectors=['case'])
        last = dict(first, id='b' * 32)
        failed = dict(last, successful=False, ids_complete=True, failed_ids=['case.test'])
        for facts, expected in (([first, last], {'case': last['id']}), ([first, None], {}),
                                ([first, failed], {}), ([dict(first, test_directory='other')], {}),
                                ([dict(first, selectors=['elsewhere'])], {})):
            with patch.object(NativeProbe, 'available', return_value=True), patch.object(
                NativeProbe, 'request', return_value={'coverage': [['case', first['id']]]}
            ):
                self.assertEqual(expected, covered_executions(iter(facts), ['case'], 'tests'))
        with patch.object(NativeProbe, 'available', return_value=True), patch.object(
            NativeProbe, 'request', return_value={'coverage': [['case', last['id']]]}
        ), patch('agent_verification_receipts._local_coverage', side_effect=AssertionError('fallback')):
            self.assertEqual({'case': last['id']}, covered_executions([first, last], ['case'], 'tests'))

    def test_repeated_pass_sets_preserve_individual_witnesses_and_failures(self):
        import agent_verification_receipts as receipts

        ids = ['a.Case.test_' + '긴' * 50 + str(i) for i in range(350)]
        rows = [dict(id=f'{i:032x}', inputs_sha256='a' * 64, pattern='test*.py', pending=False,
                     successful=True, passed_ids=ids.copy(), passed_selectors=['b'],
                     selectors=['a', 'b'], test_directory='tests') for i in range(13)]
        self.assertLess(sum(len(v.encode()) for v in ids), 65536)
        rows[1] = None
        rows[2] = dict(rows[2], pending=True, successful=False, failed_ids=[], ids_complete=False,
                       id=rows[3]['id'], passed_ids=[], passed_selectors=[])
        rows[-2] = dict(rows[-2], successful=False, passed_ids=[], passed_selectors=[],
                        ids_complete=True, failed_ids=['a.Case.test_one'])
        rows[-1] = dict(rows[-1], selectors=['b'])
        self.assertGreater(len(json.dumps(rows)), 1024 * 1024)
        expected = {'b': rows[-1]['id']}
        latest = list(enumerate(reversed(rows)))
        flat = rows[:2] + rows[3:]
        valid = [['b', rows[-1]['id']]]
        for pairs in (valid, [], [['b', rows[-3]['id']]],
                      [['a', rows[-3]['id']], ['b', rows[-1]['id']]], None):
            result = {'coverage': pairs} if pairs is not None else None
            with (patch.object(receipts.NativeProbe, 'available', return_value=True),
                  patch.object(receipts.NativeProbe, 'request', return_value=result) as probe,
                  patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local):
                self.assertEqual(receipts.covered_executions(flat, ['a', 'b'], 'tests'), expected)
                self.assertEqual(receipts._selection_verdict(latest, ['a', 'b'], 'tests'),
                                 dict(ok=False, reason='missing_required_selector', missing_selectors=['a']))
            self.assertEqual(local.call_count, 0 if pairs is valid else 2)
            self.assertEqual(probe.call_count, 2)
            for call, original in zip(probe.call_args_list, (flat, list(reversed(rows)))):
                payload = call.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                self.assertNotIn('facts', payload)
                self.assertEqual(len(payload['pass_sets']), 1)
                decoded = []
                for row in payload['indexed_facts']:
                    if row and row['successful']:
                        row = row.copy()
                        row['passed_ids'], row['passed_selectors'] = payload['pass_sets'][row.pop('pass_set')]
                    decoded.append(row)
                self.assertEqual(decoded, original)

    def test_partial_suite_failures_never_supply_positive_proofs_or_hide_revocations(self):
        import agent_verification_receipts as receipts

        first = dict(id='a' * 32, inputs_sha256='a' * 64, pattern='test*.py', pending=False,
                     successful=True, test_directory='tests', selectors=['a', 'b', 'c'],
                     passed_ids=['a.Case.test_one', 'b.Case.test_two', 'c.Case.test_three'],
                     passed_selectors=[], failed_ids=[], ids_complete=True)
        failures = [dict(first, id=f'{i:032x}', successful=False, selectors=['a', 'b'],
                         failed_ids=[f'a.Case.test_failure{i}'], passed_selectors=['b'],
                         passed_ids=[f'b.Case.test_{i}_{j}' + '긴' * 50 for j in range(350)])
                    for i in range(11)]
        for row in failures:
            self.assertLess(len(json.dumps(row)), 262144)
            self.assertLess(sum(len(test.encode()) for test in row['passed_ids']), 65536)
        labels = first['selectors']
        for precise in (True, False):
            failures[-1]['ids_complete'] = precise
            rows = [first, *failures, dict(failures[-1], id='e' * 32, test_directory='other',
                                         selectors=['c'], passed_selectors=[], failed_ids=['c.Case'])]
            original = json.dumps(rows)
            self.assertGreater(len(original), 1024 * 1024)
            valid = [[label, first['id']] for label in (['b', 'c'] if precise else ['c'])]
            for pairs in (valid, [], [['b', failures[-1]['id']], valid[-1]], [['a', first['id']], *valid], None):
                reply = {'coverage': pairs} if pairs is not None else None
                with (patch.object(receipts.NativeProbe, 'available', return_value=True),
                      patch.object(receipts.NativeProbe, 'request', return_value=reply) as probe,
                      patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local):
                    self.assertEqual(receipts.covered_executions(rows, labels, 'tests'), dict(valid))
                    newest = list(enumerate(reversed(rows)))
                    self.assertEqual(receipts._selection_verdict(newest, labels, 'tests'),
                                     dict(ok=False, reason='missing_required_selector',
                                          missing_selectors=['a'] if precise else ['a', 'b']))
                self.assertEqual(json.dumps(rows), original)
                self.assertEqual(local.call_count, 0 if pairs is valid else 2)
                self.assertEqual(probe.call_count, 2)
                for call, history in zip(probe.call_args_list, (rows, rows[::-1])):
                    payload = call.args[2]
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    for item, fact in zip(payload['facts'], history):
                        if fact['successful']:
                            self.assertEqual(item, fact)
                        else:
                            self.assertEqual(item, {k: v for k, v in fact.items()
                                                    if k not in ('passed_ids', 'passed_selectors')})

    def test_overlapping_pass_ids_preserve_scope_order_and_reject_unbound_claims(self):
        import agent_verification_receipts as receipts

        ids = ['a.Case.test_' + '긴' * 50 + str(i) for i in range(350)]
        rows = [dict(id=f'{i:032x}', inputs_sha256='a' * 64, pattern='test*.py', pending=False,
                     successful=True, passed_ids=ids[i:] + [f'b.Case.test_{i}', ids[-1]],
                     passed_selectors=['c'], selectors=['a', 'b', 'c'], test_directory='tests')
                for i in range(15)]
        rows[1] = None
        rows[-3] = dict(rows[-3], successful=False, failed_ids=['a.Case.test_x'], ids_complete=True,
                        passed_ids=[], passed_selectors=[])
        rows[-2] = dict(rows[-2], selectors=['b', 'c'])
        rows[-1] = dict(rows[-1], selectors=['a'], passed_selectors=[])
        original = json.dumps(rows)
        self.assertGreater(len(original), 1024 * 1024)
        self.assertTrue(all(sum(len(item.encode()) for item in row['passed_ids']) <= 65536
                            for row in rows if row))
        labels = ['a', 'b', 'c']
        expected = [['b', rows[-2]['id']], ['c', rows[-2]['id']], ['a', rows[-1]['id']]]
        for pairs in (expected, expected[::-1], expected[1:], expected[:2] + [['a', rows[-2]['id']]], None):
            reply = {'coverage': pairs} if pairs is not None else None
            with (patch.object(receipts.NativeProbe, 'available', return_value=True),
                  patch.object(receipts.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local):
                result = receipts.covered_executions(rows, labels, 'tests')
                self.assertEqual(list(result.items()), [tuple(pair) for pair in expected])
                latest = list(enumerate(reversed(rows)))
                self.assertEqual(receipts._selection_verdict(latest, labels, 'tests'),
                                 dict(ok=True, reason='observed_verification_verified',
                                      execution_ids=[rows[-2]['id'], rows[-1]['id']]))
            self.assertEqual(local.call_count, 0 if pairs is expected else 2)
            self.assertEqual(json.dumps(rows), original)
            self.assertEqual(probe.call_count, 2)
            for call, history in zip(probe.call_args_list, (rows, rows[::-1])):
                payload = call.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                self.assertNotIn('facts', payload)
                table = payload['pass_sets']
                self.assertEqual(len(set(table['ids'])), len(table['ids']))
                decoded = []
                for fact in payload['indexed_facts']:
                    if fact and fact['successful']:
                        fact = fact.copy()
                        positions, fact['passed_selectors'] = table['sets'][fact.pop('pass_set')]
                        fact['passed_ids'] = [table['ids'][i] for i in positions]
                    decoded.append(fact)
                self.assertEqual(decoded, history)

    def test_repeated_failures_preserve_reset_scope_and_later_success_order(self):
        import agent_verification_receipts as receipts

        ids = ['a.Case.test_' + '대' * 50 + str(i) for i in range(350)]
        def row(n, passed=False, **kw):
            return dict(dict(id=f'{n:032x}', inputs_sha256='a' * 64, pattern='test*.py',
                             test_directory='tests', selectors=['a', 'b'], pending=False,
                             successful=passed, passed_ids=['a.Case', 'b.Case'] if passed else [],
                             passed_selectors=[], failed_ids=[] if passed else ids.copy(),
                             ids_complete=True), **kw)

        rows = [row(1, True), None, row(2, True), *(row(i) for i in range(3, 14)),
                row(14, True), row(15), row(16, True, selectors=['a']),
                row(17, ids_complete=False, test_directory='elsewhere')]
        original = json.dumps(rows)
        self.assertGreater(len(original), 1024 * 1024)
        selectors = ['a', 'b']
        expected = {'b': rows[-4]['id'], 'a': rows[-2]['id']}
        self.assertEqual(list(receipts._local_coverage(rows, selectors, 'tests').items()),
                         list(expected.items()))
        valid = [list(pair) for pair in expected.items()]
        for pairs in (valid, valid[::-1], valid[:1], [valid[0], ['a', rows[-4]['id']]], None):
            reply = None if pairs is None else {'coverage': pairs}
            with (patch.object(receipts.NativeProbe, 'available', return_value=True),
                  patch.object(receipts.NativeProbe, 'request', return_value=reply) as probe,
                  patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as fallback):
                result = receipts.covered_executions(rows, selectors, 'tests')
                self.assertEqual(list(result.items()), list(expected.items()))
                self.assertEqual(receipts._selection_verdict(list(enumerate(reversed(rows))), selectors, 'tests'),
                                 dict(ok=True, reason='observed_verification_verified',
                                      execution_ids=list(expected.values())))
            self.assertEqual(fallback.call_count, 0 if pairs is valid else 2)
            self.assertEqual(json.dumps(rows), original)
            for call in probe.call_args_list:
                payload = call.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                self.assertNotIn('facts', payload)
                self.assertEqual(len(payload['pass_sets']), 1)
                self.assertEqual(len(payload['failure_sets']), 2)
                for item in payload['indexed_facts']:
                    if item and not item['successful']:
                        self.assertNotIn('failed_ids', item)
                        failure = payload['failure_sets'][item['failure_set']]
                        self.assertEqual(failure['failed_ids'], ids)
                        self.assertEqual(failure['ids_complete'], item['test_directory'] == 'tests')

    def test_observed_label_slots_stay_distinct_from_requested_scope_and_rerun_ids(self):
        import agent_verification_receipts as receipts

        names = [f'test_{i}_' + '긴' * 145 for i in range(61)]
        scope = ['a', 'b', 'c', *names]
        facts = [dict(id=f'{i:032x}', pattern='@selectors:' + json.dumps(scope),
                      selectors=scope, inputs_sha256='a' * 64, pending=False,
                      test_directory='tests', successful=True, failed_ids=[], ids_complete=True,
                      passed_ids=[f'a.Case.test_{i}'],
                      passed_selectors=[*names[i:], *names[:i], 'b' if i % 2 else 'c'])
                 for i in range(24)]
        facts[1] = None
        facts.append(dict(facts[-1], successful=False, id='e' * 32, passed_ids=[],
                          passed_selectors=[], failed_ids=['b.Case.test']))
        facts.append(dict(facts[-3], test_directory='other', id='f' * 32))
        original = json.dumps(facts)
        self.assertGreater(len(json.dumps([f['passed_selectors'] for f in facts if f])), 1024 * 1024)
        labels = ['a', 'b', 'c']
        valid = [['a', facts[23]['id']], ['c', facts[22]['id']]]
        self.assertEqual(list(receipts._local_coverage(facts, labels, 'tests').items()),
                         list(map(tuple, valid)))
        for newest in (True, False):
            rows = facts[::-1] if newest else facts
            for pairs in (valid, [valid[0], ['c', facts[23]['id']]], valid[:1], None):
                with (patch.object(receipts.NativeProbe, 'available', return_value=True),
                      patch.object(receipts.NativeProbe, 'request',
                                   return_value={'coverage': pairs} if pairs else None) as probe,
                      patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local):
                    actual, _ = receipts.covered_execution_plan(rows, labels, 'tests', None,
                                                                 admitted_newest=newest)
                self.assertEqual(list(actual.items()), list(map(tuple, valid)))
                self.assertEqual(local.called, pairs is not valid)
                payload = probe.call_args.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                table = payload['pass_sets']
                for fact, packed in zip(rows, payload['indexed_facts']):
                    if fact and fact['successful']:
                        ids, observed = table['sets'][packed['pass_set']]
                        self.assertEqual([table['ids'][i] for i in ids], fact['passed_ids'])
                        self.assertEqual([table['labels'][i] for i in observed], fact['passed_selectors'])
                        self.assertEqual(payload['selector_sets'][packed['selector_set']], scope)
        self.assertEqual(json.dumps(facts), original)

    def test_shared_success_scopes_keep_rerun_ids_failures_and_directory_order(self):
        import agent_verification_receipts as receipts

        suffix = [f'test_{i}_' + '한' * 150 for i in range(62)]
        selected = ['a', 'b', 'a.Case']
        facts = [None]
        for i in range(22):
            scope = ['b', 'a.Case' if i % 2 else 'a', *suffix]
            facts.append(dict(id=f'{i:032x}', pattern='@selectors:' + json.dumps(scope),
                              selectors=scope, inputs_sha256='b' * 64, pending=False,
                              test_directory='tests', successful=True, passed_selectors=[],
                              passed_ids=['a.Case.test', 'b.Case.test'], failed_ids=[], ids_complete=True))
        facts.append(dict(facts[-1], id='e' * 32, successful=False, passed_ids=[], failed_ids=['b.Case.test']))
        facts.append(dict(facts[-2], id='f' * 32, test_directory='other'))
        expected = receipts._local_coverage(facts, selected, 'tests')
        self.assertEqual(list(expected.items()), [('a', facts[21]['id']), ('a.Case', facts[22]['id'])])
        self.assertGreater(len(json.dumps([f['selectors'] for f in facts[1:23]])), 1024 * 1024)
        valid = [list(pair) for pair in expected.items()]
        with (patch.object(receipts.NativeProbe, 'available', return_value=True),
              patch.object(receipts.NativeProbe, 'request') as probe):
            for newest in (True, False):
                rows = facts[::-1] if newest else facts
                for pairs in (valid, [['a', facts[22]['id']], valid[1]], valid + [['b', facts[-1]['id']]], None):
                    probe.return_value = {'coverage': pairs} if pairs else None
                    with patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local:
                        result, _ = receipts.covered_execution_plan(rows, selected, 'tests', None,
                                                                   admitted_newest=newest)
                    self.assertEqual(list(result.items()), list(expected.items()))
                    self.assertEqual(local.called, pairs is not valid)
                    payload = probe.call_args.args[2]
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    self.assertEqual(len(payload['selector_sets']), 2)
                    for original, row in zip(rows, payload['indexed_facts']):
                        if original and original['successful']:
                            self.assertNotIn('selectors', row)
                            self.assertEqual(payload['selector_sets'][row['selector_set']], original['selectors'])
                        elif original:
                            self.assertEqual(row['failed_ids'], ['b.Case.test'])
                            self.assertNotIn('selector_set', row)

    def test_pairing_patterns_keep_exact_text_and_independent_execution_keys(self):
        import agent_verification_receipts as receipts

        labels = [f'test_{i}_' + '한' * 155 for i in range(64)]
        pattern = '@selectors:' + json.dumps(labels)
        facts = []
        for i in range(8):
            row = dict(id=f'{i:032x}', pattern=pattern, selectors=labels, test_directory='tests',
                       inputs_sha256='b' * 64, pending=False, successful=True,
                       passed_ids=[labels[i]], passed_selectors=[], failed_ids=[], ids_complete=True)
            facts.extend([row, dict(row, pending=True, successful=False, passed_ids=[], ids_complete=False)])
        # Whitespace leaves the parsed selectors equal but changes the command.
        facts[1]['pattern'] += ' '
        facts[1]['test_directory'] = 'other'
        self.assertGreater(len(json.dumps(facts)), 1024 * 1024)
        selected = labels[:2]
        valid = [[label, facts[2 * i]['id']] for i, label in reversed(list(enumerate(selected)))]
        history = list(enumerate(facts))
        paired = list(receipts._pair_timeline(history))
        positions = [14, 12, 10, 8, 6, 4, 2, 1, 0]
        self.assertEqual([i for i, _ in paired], positions)

        def check(rows):
            self.assertLess(len(json.dumps(rows)), 1024 * 1024)
            self.assertEqual(rows[1]['pattern'], pattern + ' ')
            for i, row in enumerate(rows[2:], 2):
                self.assertNotIn('pattern', row)
                self.assertEqual(row['pattern_from'], 0)
                self.assertEqual(row['id'], facts[i]['id'])

        with (patch.object(receipts.NativeProbe, 'available', return_value=True),
              patch.object(receipts.NativeProbe, 'request') as probe,
              patch.object(receipts, '_admitted_facts', return_value=history)):
            probe.return_value = {'positions': positions}
            self.assertEqual(list(receipts._timeline([], {}, None, live=True)), paired)
            check(probe.call_args.args[2]['facts'])
            target = dict(test_directory='tests', selectors=selected)
            probe.return_value = {'invalidated_by': 3}
            self.assertEqual(list(receipts._timeline([], {}, None, live=True, target=target)), paired)
            payload = probe.call_args.args[2]
            check(payload.get('timeline', payload.get('facts')))
            for answer in (valid, valid[::-1], None):
                probe.return_value = {'coverage': answer} if answer else None
                with patch.object(receipts, '_local_coverage', wraps=receipts._local_coverage) as local:
                    got, _ = receipts.covered_execution_plan(facts, selected, 'tests', None, admitted_newest=True)
                    self.assertEqual(list(got.items()), list(map(tuple, valid)))
                    self.assertEqual(local.called, answer != valid)
                payload = probe.call_args.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                check(payload.get('facts', payload.get('indexed_facts')))
        self.assertTrue(all('pattern' in row and 'pattern_from' not in row for row in facts))

    def test_history_keeps_partial_failure_and_rejects_omitted_terminal(self):
        import agent_verification_receipts as receipts
        f = self.fixture()
        label = 'test_sample.Case.test_ok'
        self.assertEqual(0, f.run([label]))
        self.assertEqual(1, f.run([label, 'test_sample.Case.test_missing']))
        reader = ExecutionReceipts(f.project)
        with patch.object(receipts.NativeProbe, 'available', return_value=False):
            expected = reader.history(f.path)
            rows = reader.history(f.path, admitted_newest=True)
        self.assertEqual([True, False], [row['successful'] for row in expected])
        self.assertIn(label, expected[1]['passed_ids'])
        self.assertTrue(expected[1]['failed_ids'])
        with patch.object(receipts, 'NativeProbe') as native, \
                patch.object(receipts, '_newest_first', wraps=receipts._newest_first) as local:
            native.available.return_value = True
            native.request.return_value = {'positions': [2, 0], 'terminals': [0, 2]}
            self.assertEqual(expected, reader.history(f.path))
            local.assert_not_called()
            # The precise failure concerns only the missing method. The earlier
            # pass remains authoritative, never the partially passing retry.
            earlier = expected[0]['id']
            native.request.return_value = {'coverage': [[label, earlier]], 'terminals': [0, 2]}
            self.assertEqual(({label: earlier}, None), receipts.covered_execution_plan(
                rows, [label], expected[0]['test_directory'], {}, admitted_newest=True))
            local.assert_not_called()
            native.request.return_value = {'positions': [2], 'terminals': [0, 2]}
            self.assertEqual(expected, reader.history(f.path))
            local.assert_called_once()

    def test_repeated_selection_binds_terminal_witnesses_without_python_pairing(self):
        import agent_verification_receipts as receipts
        f = self.fixture()
        label = 'test_sample.Case.test_ok'
        for _ in range(2):
            self.assertEqual(0, f.run([label]))
        reader = ExecutionReceipts(f.project)
        request = dict(selectors=[label, label], test_directory='tests')
        with patch.object(receipts.NativeProbe, 'available', return_value=False):
            expected = reader.inspect_selection(f.path, **request)
            facts = reader.history(f.path, admitted_newest=True)
        self.assertEqual([False, True, False, True], [row['pending'] for row in facts])
        self.assertEqual([facts[0]['id']], expected['execution_ids'])
        valid = [0, 2]
        for terminals in (valid, [0, 0], [0], [False, 2], [2, 0], [0, 1], None):
            reply = {'coverage': [[label, facts[0]['id']]], 'verdict': expected, 'terminals': terminals}
            with self.subTest(terminals=terminals), patch.object(receipts, 'NativeProbe') as native, \
                    patch.object(receipts, '_newest_first', wraps=receipts._newest_first) as local:
                native.available.return_value = True
                native.request.return_value = reply
                self.assertEqual(expected, reader.inspect_selection(f.path, **request))
                self.assertEqual(local.called, terminals is not valid)
                self.assertTrue(native.request.call_args.args[2]['include_terminals'])

    def test_selection_pairs_and_covers_in_one_probe_after_admission(self):
        from agent_verification_receipts import NativeProbe, _local_coverage
        f = self.fixture()
        selector = 'test_sample.Case.test_ok'
        self.assertEqual(0, f.run([selector]))
        execution = f.execution()['id']
        reader = ExecutionReceipts(f.project)
        requirement = dict(selectors=[selector], test_directory='tests')
        with patch.object(NativeProbe, 'available', return_value=False):
            expected = reader.inspect_selection(f.path, **requirement)
        self.assertEqual([execution], expected['execution_ids'])
        with patch('agent_verification_receipts.NativeProbe') as native:
            native.available.return_value = True
            request = native.request
            for reply in ({'coverage': [[selector, execution]]}, None,
                          {'coverage': [[selector, 'b' * 32]]},
                          {'coverage': [[selector, execution], [selector, 'b' * 32]]},
                          {'coverage': [['another', execution]]}, {'coverage': [None]}):
                request.reset_mock()
                request.return_value = reply
                with patch('agent_verification_receipts._local_coverage', wraps=_local_coverage) as fallback:
                    self.assertEqual(expected, reader.inspect_selection(f.path, **requirement))
                    self.assertEqual(reply != {'coverage': [[selector, execution]]}, fallback.called)
                request.assert_called_once()
                protocol, operation, payload = request.call_args.args
                self.assertEqual(('--completion-probe', 'verification-receipt-selection'),
                                 (protocol, operation))
                self.assertEqual([selector], payload['selectors'])
                self.assertEqual(str(f.project / 'tests'), payload['test_directory'])
                self.assertEqual([False, True], [row['pending'] for row in payload['facts']])
                self.assertTrue(all('snapshot' not in row for row in payload['facts']))

    def test_omitted_coverage_cannot_hide_a_live_success(self):
        from agent_verification_receipts import _selection_verdict, covered_executions

        fact = dict(id='a' * 32, inputs_sha256='b' * 64, pattern='test*.py', pending=False,
                    successful=True, passed_ids=['a', 'b'], passed_selectors=[], selectors=[],
                    test_directory='tests')
        failed = dict(fact, id='c' * 32, successful=False, ids_complete=True, failed_ids=['a'])
        with patch('agent_verification_receipts.NativeProbe') as native:
            for coverage in ([], [['a', fact['id']]]):
                native.request.return_value = {'coverage': coverage}
                self.assertTrue(_selection_verdict([(0, fact)], ['a', 'b'], 'tests')['ok'])
                self.assertEqual({'b': fact['id']}, covered_executions([fact, failed], ['a', 'b'], 'tests'))
                self.assertEqual({}, covered_executions([fact, None], ['a', 'b'], 'tests'))

    def test_indexed_scope_only_admits_requested_ancestors(self):
        from agent_verification_receipts import _matched_success_labels, _selection_covers

        labels = {"한.글", "a.b", "a.bc", "loader._FailedTest.a.b", "z"}
        fact = dict(passed_ids=list(labels), passed_selectors=[])
        for chosen in ([], ["한", "a.b"], ["a.b", "loader"], ["a.b.case", "z"]):
            fact["selectors"] = chosen
            expected = {x for x in labels if _selection_covers(fact, x, fact["passed_ids"])}
            self.assertEqual(_matched_success_labels(labels, fact), expected)

    def test_indexed_failures_preserve_mixed_ids_and_loader_scope(self):
        from agent_verification_receipts import _failed_labels, _covers

        wanted = {"a", "a.b", "a.b.case", "a.c", "c", "c.d", "c.d.case", "한.글", "other"}
        for ids, complete, affected in (
            (["a.b", "loader._FailedTest.c.d", "한"], True, ["a.b", "loader._FailedTest.c.d", "한"]),
            (["unittest.loader._FailedTest.c.d"], True, ["c.d"]),
            (["unittest.loader._FailedTest.한.글", "test_かな.漢字"], True, ["한.글", "test_かな.漢字"]),
            (["한.글", "한.3글"], True, ["other"]),
            (["한.글", "한.é"], True, ["한.글", "한.é"]),
            (["a.b", "bad-id"], True, ["other"]),
            (["a.b"], False, ["other"]),
            ([], True, ["other"]),
        ):
            fact = dict(failed_ids=ids, ids_complete=complete, selectors=["other"])
            expected = {label for label in wanted if _covers(affected, [label])
                        or any(label.startswith(item + ".") for item in affected)}
            self.assertEqual(_failed_labels(wanted, fact), expected)
            self.assertEqual(_failed_labels(wanted, dict(fact, ids_complete=False, selectors=[])), wanted)

    def test_indexed_success_matches_direct_coverage_for_unicode_and_loader_ids(self):
        from agent_verification_receipts import _matched_success_labels, _selection_covers

        candidates = {'한', '한.글', '글', 'a', 'a.b', 'b', 'loader', 'case.a'}
        ids = ['한.글.case', 'loader._FailedTest.a.b']
        for chosen in ([], ['한'], ['a', 'case'], ['case.a.test']):
            fact = dict(passed_ids=ids, passed_selectors=['case.a'], selectors=chosen)
            expected = {label for label in candidates if _selection_covers(fact, label, ids + ['case.a'])}
            self.assertEqual(expected, _matched_success_labels(candidates, fact))

    def test_coverage_order_tracks_first_success_after_last_failure(self):
        from agent_verification_receipts import _selection_verdict, covered_executions

        def fact(label, test, success=True):
            return dict(id=label * 32, inputs_sha256='a' * 64, pattern='test*.py', pending=False,
                        successful=success, passed_ids=[test], passed_selectors=[], failed_ids=[test],
                        ids_complete=True, selectors=[], test_directory='tests')
        selectors = ['b', 'a']
        timeline = [fact('1', 'a'), fact('2', 'b'), fact('3', 'a')]
        with patch('agent_verification_receipts.NativeProbe') as native:
            for barrier in ([], [fact('4', 'a', False)]):
                rows = timeline[:2] + barrier + timeline[2:]
                expected = [['a', '3' * 32], ['b', '2' * 32]]
                if barrier:
                    expected.reverse()
                for pairs in (expected, expected[::-1]):
                    native.request.return_value = {'coverage': pairs}
                    covered = covered_executions(rows, selectors, 'tests')
                    self.assertEqual(list(dict(expected)), list(covered))
                    verdict = _selection_verdict(list(enumerate(reversed(rows))), selectors, 'tests')
                    self.assertEqual([pair[1] for pair in expected], verdict['execution_ids'])

    def test_selection_verdict_binds_missing_order_and_repeated_execution_ids(self):
        from agent_verification_receipts import _selection_verdict

        execution = 'a' * 32
        fact = {'id': execution, 'inputs_sha256': 'a' * 64, 'pattern': 'test*.py',
                'pending': False, 'successful': True, 'passed_ids': ['case.a', 'case.b'],
                'passed_selectors': [], 'selectors': [], 'test_directory': 'tests'}
        success = {'ok': True, 'reason': 'observed_verification_verified', 'execution_ids': [execution]}
        missing = {'ok': False, 'reason': 'missing_required_selector', 'missing_selectors': ['x', 'y', 'x']}
        with patch('agent_verification_receipts.NativeProbe') as native:
            for selectors, expected in ((['case.a', 'case.b'], success), (['x', 'case.a', 'y', 'x', 'case.b'], missing)):
                for verdict in (expected, dict(success, ok=1), dict(success, execution_ids=['b' * 32]),
                                dict(missing, missing_selectors=[])):
                    native.request.return_value = {'coverage': [['case.a', execution], ['case.b', execution]],
                                                   'verdict': verdict}
                    result = _selection_verdict([(0, fact)], selectors, 'tests')
                    self.assertEqual(expected, result)
                    self.assertIs(result['ok'], expected['ok'])
                    self.assertTrue(native.request.call_args.args[2]['include_verdict'])
                    if verdict is expected:
                        self.assertIs(result, verdict)

    def test_selection_decline_keeps_interruption_and_invalid_ledger_rows(self):
        from agent_verification_receipts import NativeProbe
        f = self.fixture()
        selector = 'test_sample.Case.test_ok'
        self.assertEqual(0, f.run([selector]))
        execution = f.execution()['id']
        with patch.object(verify, 'execute_unittest', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                f.run([selector])
        for malformed in (False, True):
            if malformed:
                ledger = f.ledger()
                ledger['entries'][-1]['fields']['execution_started'] = '{'
                gate_evidence_path_for_preflight(f.path).write_text(json.dumps(ledger))
            reader = ExecutionReceipts(f.project)
            with patch.object(NativeProbe, 'available', return_value=False):
                reader._load(f.path)
            with patch('agent_verification_receipts.NativeProbe') as native:
                native.available.return_value = True
                probe = native.request
                for reply in (None, {'coverage': [[selector, execution]]}):
                    probe.reset_mock()
                    probe.return_value = reply
                    result = reader.inspect_selection(f.path, selectors=[selector], test_directory='tests')
                    self.assertEqual('missing_required_selector', result['reason'])
                    self.assertEqual([selector], result['missing_selectors'])
                    probe.assert_called_once()
                    self.assertEqual('verification-receipt-selection', probe.call_args.args[1])
                    self.assertEqual(malformed, probe.call_args.args[2]['facts'][0] is None)

    def test_receipt_and_output_report_passed_and_skip_events_without_skip_only_pass(self):
        f = self.fixture()
        sample = f.project / 'tests' / 'test_sample.py'
        skip_reason = 'do-not-record-this-skip-reason'
        sample.write_text(sample.read_text().replace('"fixture"', repr(skip_reason)))
        self.assertEqual(0, f.run(['test_sample']))
        self.assertIn('exit=0; tests=2; passed=1; skip_events=1;', f.output.getvalue())
        execution = f.execution()
        self.assertEqual(2, execution['tests_run'])
        self.assertEqual(1, execution['passed_count'])
        self.assertEqual(1, execution['skip_events'])
        self.assertNotIn(skip_reason, json.dumps(execution))
        self.assertNotIn('test_skip', json.dumps(execution))
        # The recorded pass must satisfy the tests gate validator that review runs on the merged evidence.
        from agent_finish_gate_doc_test_validators import validate_tests
        from agent_gate_evidence import synthesize_gate_evidence
        entry = f.ledger()['entries'][-1]
        evidence, missing = synthesize_gate_evidence('tests', entry['evidence'], entry['fields'])
        self.assertEqual(([], []), (list(missing), validate_tests(evidence, fields=entry['fields'])))
        self.assertEqual(1, f.run(['test_sample.Case.test_skip']))
        self.assertEqual('FAIL', f.ledger()['entries'][-1]['status'])
        self.assertIn('exit=0; tests=1; passed=0; skip_events=1;', f.output.getvalue())
        skip_only = f.execution()
        self.assertFalse(skip_only['successful'])
        self.assertEqual(0, skip_only['passed_count'])
        self.assertEqual(1, skip_only['skip_events'])

    def test_fixture_and_subtest_skip_events_can_exceed_started_methods(self):
        f = self.fixture()
        (f.project / 'tests' / 'test_sample.py').write_text(
            "import unittest\n"
            "class FixtureSkip(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls):\n"
            "        raise unittest.SkipTest('setup')\n"
            "    def test_never_started(self):\n"
            "        self.fail()\n"
            "class Case(unittest.TestCase):\n"
            "    def test_pass(self):\n"
            "        pass\n"
            "    def test_subtests(self):\n"
            "        for value in range(3):\n"
            "            with self.subTest(value=value):\n"
            "                self.skipTest('subtest')\n"
        )
        self.assertEqual(0, f.run(['test_sample']))
        self.assertIn('tests=2; passed=1; skip_events=4;', f.output.getvalue())
        self.assertEqual(4, f.execution()['skip_events'])

    def test_execute_unittest_ignores_missing_or_malformed_optional_counts(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root)
            for payload in (
                {'tests_run': 1, 'successful': True},
                {'tests_run': 1, 'successful': True, 'passed_count': True, 'skip_events': -1},
                {'tests_run': 1, 'successful': True, 'passed_count': 2, 'skip_events': '1'},
            ):
                script = (
                    "import json, sys; "
                    f"open(sys.argv[1], 'w').write({json.dumps(json.dumps(payload))})"
                )
                observed = {}
                with contextlib.redirect_stdout(io.StringIO()):
                    result = verify.execute_unittest(
                        [sys.executable, '-c', script], project, 5, observed=observed)
                self.assertEqual((0, 1, True), result)
                self.assertNotIn('passed_count', observed)
                self.assertNotIn('skip_events', observed)

    def test_unexecuted_method_is_not_proven_by_discovery(self):
        f = self.fixture()
        self.assertEqual(0, f.run())
        result = ExecutionReceipts(f.project, f.project).inspect(
            f.path, selectors=['test_sample.Case.test_missing'])
        self.assertFalse(result['ok'])

    def test_selected_method_cannot_satisfy_required_module(self):
        f = self.fixture()
        self.assertEqual(0, f.run(['test_sample.Case.test_ok']))
        result = ExecutionReceipts(f.project).inspect(f.path, selectors=['test_sample'])
        self.assertFalse(result['ok'])
        self.assertEqual('missing_required_selector', result['reason'])

    def test_detailed_id_limit_does_not_lose_a_later_selected_module(self):
        f = self.fixture()
        (f.project / 'tests' / 'test_many.py').write_text(
            'import unittest\nclass Case(unittest.TestCase):\n    pass\n'
            'for n in range(1050):\n'
            '    setattr(Case, "test_%04d" % n, lambda self: None)\n')
        self.assertEqual(0, f.run(['test_many', 'test_sample']))
        result = ExecutionReceipts(f.project).inspect(f.path, selectors=['test_many', 'test_sample'])
        self.assertTrue(result['ok'], result)
        self.assertEqual(1052, result['tests_run'])
        self.assertEqual(1051, f.execution()['passed_count'])
        self.assertEqual(1, f.execution()['skip_events'])
        self.assertEqual(1024, len(result['passed_ids']))
        self.assertFalse(f.execution()['ids_complete'])
        self.assertEqual(['test_many', 'test_sample'], result['passed_selectors'])
        skipped = ExecutionReceipts(f.project).inspect(f.path, selectors=['test_sample.Case.test_skip'])
        self.assertFalse(skipped['ok'])

    def test_source_changes_and_foreign_snapshot_sessions_reject_real_receipt(self):
        f = self.fixture()
        self.assertEqual(0, f.run())
        (f.project / 'subject.py').write_text('changed = True\n')
        result = ExecutionReceipts(f.project, f.project).inspect(f.path)
        self.assertFalse(result['ok'])
        self.assertEqual('stale_verification_snapshot', result['reason'])
        (f.project / 'subject.py').unlink()
        ledger = f.ledger()
        data = json.loads(ledger['entries'][-1]['fields']['execution'])
        data['snapshot']['session'] = {'runtime': 'codex', 'session_id': 'foreign'}
        ledger['entries'][-1]['fields']['execution'] = json.dumps(data)
        gate_evidence_path_for_preflight(f.path).write_text(json.dumps(ledger))
        self.assertFalse(ExecutionReceipts(f.project, f.project).inspect(f.path)['ok'])

    def test_real_before_failure_and_after_pass_resolve_only_linked_finding(self):
        from agent_review_packet import ReviewPacket
        f = self.fixture()
        subject = f.project / 'subject.py'
        subject.write_text('bad')
        subprocess.run(['git', '-C', str(f.project), 'add', 'subject.py'], check=True)
        f.write_test("self.assertEqual(Path('subject.py').read_text(), 'good')")
        original = hashlib.sha256(subject.read_bytes()).hexdigest()
        self.assertEqual(1, f.run(['test_sample.Case.test_ok']))
        before = f.ref()
        subject.write_text('good')
        self.assertEqual(0, f.run(['test_sample.Case.test_ok']))
        raw = {'id': 'R-1', 'file': 'subject.py', 'severity': 'high', 'claim': 'bad state',
            'state': 'fixed', 'reproducible': True, 'original_sha256': original,
            'verification': {'before_fail': before, 'after_pass': f.ref()}}
        packet = ReviewPacket.build(f.project, ['subject.py'], findings=[raw])
        self.assertEqual('resolved', packet['findings'][0]['state'], packet['findings'])
        self.assertEqual([], packet['re_review']['unresolved_ids'])
        subject.write_text('changed since the check')
        stale = ReviewPacket.build(f.project, ['subject.py'], findings=[raw])
        self.assertEqual('reopened', stale['findings'][0]['state'])

    def test_unregistered_prose_and_symlink_cannot_be_observed_execution(self):
        f = self.fixture()
        self.assertEqual(0, f.run())
        alias = f.path.with_name('alias.json')
        alias.symlink_to(f.path)
        self.assertFalse(ExecutionReceipts(f.project, f.project).inspect(alias)['ok'])
        registry = f.project / '.moru' / 'run-registry.json'
        registry.write_text(json.dumps({'schema_version': 1, 'runs': []}))
        result = ExecutionReceipts(f.project, f.project).inspect(f.path)
        self.assertFalse(result['ok'])
        self.assertEqual('unregistered_verification_run', result['reason'])

    def test_unrelated_retry_preserves_linked_receipt_and_matching_timeout_revokes_it(self):
        f = self.fixture()
        f.write_test("import os, time\n        if os.environ.get('MORU_FIXTURE_HANG'): time.sleep(4)")
        (f.project / 'tests' / 'test_other.py').write_text(
            'import os, unittest\nclass Case(unittest.TestCase):\n    def test_ok(self):\n'
            '        self.assertFalse(os.environ.get("MORU_FIXTURE_OTHER_FAIL"))\n')
        selector = 'test_sample.Case.test_ok'
        self.assertEqual(0, f.run([selector]))
        earlier = f.execution()['id']
        self.assertEqual(0, f.run(['test_other']))

        def inspect():
            return ExecutionReceipts(f.project).inspect(
                f.path, selectors=[selector], execution_id=earlier)

        self.assertTrue(inspect()['ok'])
        # A pre-upgrade completed batch has only a plain "incomplete" start row.
        ledger = f.ledger()
        marker = ledger['entries'][-2]['fields']
        marker['execution_started'] = '{'
        gate_evidence_path_for_preflight(f.path).write_text(json.dumps(ledger))
        self.assertEqual('later_matching_verification_failed', inspect()['reason'])
        marker.pop('execution_started')
        gate_evidence_path_for_preflight(f.path).write_text(json.dumps(ledger))
        self.assertTrue(inspect()['ok'])
        with patch.dict(os.environ, {'MORU_FIXTURE_OTHER_FAIL': '1'}):
            self.assertEqual(1, f.run(['test_other']))
        self.assertTrue(inspect()['ok'])
        f.args.verify_timeout = 0.25
        with patch.dict(os.environ, {'MORU_FIXTURE_HANG': '1'}):
            self.assertEqual(1, f.run([selector]))
        self.assertEqual('later_matching_verification_failed', inspect()['reason'])

    def test_65_targets_advance_after_actual_first_batch_without_false_completion(self):
        from agent_next_action import inspect_next_action
        from test_agent_review_attestation import load_finish_check_module
        f = self.fixture(gates=['tests', 'review hook'])
        finish = load_finish_check_module()

        def gates():
            failures = []
            recorded, _ = finish._validated_gate_evidence(route=f.preflight['route'],
                project=f.project, rules=f.project, evidence_path=f.path, failures=failures)
            return recorded, failures

        def record_manual_tests():
            record_gate_evidence(evidence_path=f.path, preflight=f.preflight, gate='tests',
                evidence='manual test evidence', fields={'check': 'scope', 'result': '1 test passed'},
                source='manual', status='SUCCESS')

        selectors = ['test_target_%02d' % n for n in range(65)]
        for name in selectors:
            (f.project / 'tests' / (name + '.py')).write_text(
                'import unittest\nclass Case(unittest.TestCase):\n    def test_ok(self):\n        pass\n')
        other = f.project / 'checks'
        other.mkdir()
        (other / (selectors[-1] + '.py')).write_bytes(
            (f.project / 'tests' / (selectors[-1] + '.py')).read_bytes())
        record_manual_tests()
        with patch('agent_next_action.suggest_verification_targets', side_effect=AssertionError(
                'manual-only finish should not discover targets')):
            self.assertIn('tests', gates()[0])
        self.assertEqual(0, f.run(selectors[:64]))
        self.assertIn("Remaining route gates: ['tests', 'review hook']", f.output.getvalue())
        self.assertIn(f"--test-selector {selectors[-1]}", f.output.getvalue())
        next_action = inspect_next_action(f.project, evidence=f.path)
        self.assertEqual('verify', next_action['next_step'])
        self.assertEqual(selectors[64:], next_action['verification']['next_verify_batch'])
        recorded, failures = gates()
        self.assertNotIn('tests', recorded)
        self.assertTrue(any('1 pending targets' in failure and selectors[-1] in failure
                            for failure in failures), failures)
        record_manual_tests()
        self.assertNotIn('tests', gates()[0])
        self.assertEqual(0, f.run([selectors[-1] + '.Case.test_ok']))
        self.assertNotIn('tests', gates()[0])
        f.args.test_directory = 'checks'
        self.assertEqual(0, f.run(selectors[64:]))
        self.assertNotIn('tests', gates()[0])
        f.args.test_directory = 'tests'
        self.assertEqual(0, f.run(selectors[64:]))
        complete = inspect_next_action(f.project, evidence=f.path)
        self.assertIn("Remaining route gates: ['review hook']", f.output.getvalue())
        self.assertNotIn('Next verification batch:', f.output.getvalue())
        self.assertEqual('review', complete['next_step'])
        self.assertEqual([], complete['verification']['next_verify_batch'])
        self.assertIn('tests', gates()[0])
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt

        with patch.object(verify, 'execute_unittest', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                f.run([selectors[0]])
        self.assertEqual(0, f.run(selectors[64:]))
        self.assertNotIn('tests', gates()[0])
        advice = inspect_next_action(f.project, evidence=f.path)
        self.assertEqual([selectors[0]], advice['verification']['next_verify_batch'])
        # For old interruption records without structured scope, nothing
        # identifies which earlier batch verification was invalidated.
        ledger = f.ledger()
        ledger['entries'][-3]['fields'].pop('execution_started')
        gate_evidence_path_for_preflight(f.path).write_text(json.dumps(ledger))
        self.assertNotIn('tests', gates()[0])
        advice = inspect_next_action(f.project, evidence=f.path)
        self.assertEqual(selectors[:64], advice['verification']['next_verify_batch'])

    def test_review_rejects_valid_native_record_for_a_different_file(self):
        import agent_verification_receipts as subject
        from agent_review_attestation import ReviewAttestation

        record = {"attestation_id": "id", "review_scope": "pathspec: file.py",
                  "review_paths_fingerprint": "paths", "review_paths": ["file.py"]}
        fields = ReviewAttestation.ledger_fields(record)
        reader = ExecutionReceipts(".")
        rows = [{"gate": "review hook", "status": "SUCCESS", "fields": fields, "source": "review"}]
        with (patch.object(reader, "_load", return_value=({"rules": ".", "route": {}}, rows, None)),
              patch.object(subject.NativeProbe, "available", return_value=True),
              patch.object(subject.NativeProbe, "request", return_value={"ok": True, "record": record}) as probe,
              patch.object(ReviewAttestation, "failures", return_value=[]) as validate):
            self.assertFalse(reader.review("run.json", "other.py")["ok"])
            validate.assert_not_called()
            self.assertEqual(probe.call_args.args[2]["ledger_binding"], ["id", "pathspec: file.py", "paths"])
            self.assertTrue(reader.review("run.json", "file.py")["ok"])
            rows.append({"gate": "review hook", "status": "FAIL"})
            self.assertFalse(reader.review("run.json", "file.py")["ok"])
            validate.assert_called_once()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX FIFOs")
    def test_bounded_verification_read_rejects_fifo_before_open(self):
        import agent_verification_receipts as subject
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory).resolve() / "receipt"
            os.mkfifo(fifo)
            with patch.object(os, "open", side_effect=AssertionError):
                with self.assertRaisesRegex(ValueError, "noncanonical_verification_path"):
                    subject._bounded(fifo, 1024)

    def test_source_review_requires_scoped_canonical_attestation_validation(self):
        from agent_review_attestation import ReviewAttestation
        from agent_gate_evidence import record_gate_evidence
        from agent_review_packet import ReviewPacket
        f = self.fixture(gates=['tests', 'review hook'])
        self.assertEqual(0, f.run())
        ledger = f.ledger()
        ledger['entries'].append({'gate': 'review hook', 'status': 'SUCCESS', 'source': 'hook',
                                  'fields': {}, 'evidence': 'fixture'})
        gate_evidence_path_for_preflight(f.path).write_text(json.dumps(ledger))
        ReviewAttestation.path(f.path).write_text(json.dumps({'review_scope': 'pathspec',
            'review_paths': ['tests/test_sample.py'], 'attestation_id': 'd' * 64}))
        # A caller-written artifact cannot bypass the canonical validator.
        self.assertFalse(ExecutionReceipts(f.project).review(f.path, 'tests/test_sample.py')['ok'])
        attestation = ReviewAttestation.record(project=f.project, rules=f.project,
            evidence_path=f.path, preflight=f.preflight,
            review_scope='pathspec: tests/test_sample.py', review_paths=['tests/test_sample.py'],
            changed_path_count=0, checks={'review_outcome': 'pass',
                'workflow_validate': {'returncode': 0}, 'diff_check': {'returncode': 0},
                'vibeguard': {'returncode': 0, 'overall': 'Ready'}})
        record_gate_evidence(evidence_path=f.path, preflight=f.preflight,
            gate='review hook', evidence='fixture review', status='SUCCESS', source='review',
            fields=ReviewAttestation.ledger_fields(attestation))
        reader = ExecutionReceipts(f.project)
        self.assertFalse(reader.review(f.path, 'other.py')['ok'])
        self.assertTrue(reader.review(f.path, 'tests/test_sample.py')['ok'])
        raw = {'id': 'style-1', 'file': 'tests/test_sample.py', 'severity': 'low',
            'claim': 'style checked', 'state': 'resolved',
            'verification': {'kind': 'source_review', 'receipt_ref': 'a' * 32}}
        packet = ReviewPacket.build(f.project, ['tests/test_sample.py'], findings=[raw])
        self.assertEqual('resolved', packet['findings'][0]['state'], packet['findings'])
        f.write_test('self.assertTrue(False)')
        self.assertFalse(ExecutionReceipts(f.project).review(f.path, 'tests/test_sample.py')['ok'])


if __name__ == '__main__':
    unittest.main()
