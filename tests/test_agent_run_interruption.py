from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tests'))

import agent_run_interruption as boundary
import claude_stop_gate
import codex_stop_gate
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_continuation_claim import claim_resume
from agent_continuation_resume import resume_list
from agent_continuation_store import continuation_path
from agent_hook_checkpoint import checkpoint_hook
from agent_execution_capsule_state import PREFLIGHT_SNAPSHOT_SCHEMA_VERSION
from agent_route_state import request_fingerprint, route_fingerprint
from agent_run_registry import active_runs, register_run, registry_path, transition_run
from test_agent_continuation_checkpoint import initialize_git


class Run:
    def __init__(self, directory: str, runtime: str = 'codex', version=2, packet=False, writable=False,
                 command='task', effect='local_write', authority=None):
        self.project = Path(directory) / 'project'
        self.project.mkdir()
        (self.project / 'AGENTS.md').write_text('uses moru\n')
        (self.project / 'source.txt').write_text('before\n')
        if packet:
            initialize_git(self.project)
        self.route = {'command': command, 'gates': ['scope', 'verify'], 'required_docs': []}
        if version is not None:
            self.route['lifecycle_version'] = version
        if writable:
            self.route['request_classification'] = {'intent_envelope': {
                'schema_valid': True, 'envelope_present': True,
                'effective_effect': effect, 'failures': [],
                **({'authority': authority} if authority else {})}}
        self.intake = {'request': 'bounded local work', 'request_classified': False}
        self.evidence = self.project / '.moru' / 'runs' / uuid.uuid4().hex / 'preflight.json'
        self.evidence.parent.mkdir(parents=True)
        self.run = register_run(self.project, self.evidence, self.route, self.intake)
        self.session = {'runtime': runtime, 'session_id': 'bound-session'}
        self.binding = {
            'project': str(self.project), 'rules': str(self.project),
            'route': self.route, 'request_intake': self.intake, 'runtime_session': self.session,
            'execution_snapshot': {
                'schema_version': PREFLIGHT_SNAPSHOT_SCHEMA_VERSION,
                'route_fingerprint': route_fingerprint(self.route),
                'request_fingerprint': request_fingerprint(self.intake), 'required_docs': [],
            },
        }
        self.evidence.write_text(json.dumps(self.binding))

    def checkpoint(self, phase='acting', verification=None):
        return write_continuation_checkpoint(
            project=self.project, rules=self.project, run_id=self.run['run_id'],
            kind='initial', binding_path=self.evidence, phase=phase,
            work={'objective': 'bounded local work', 'blockers': ['external outcome unresolved'] if phase == 'blocked' else [],
                  'verification': verification or []},
        )

    def state(self):
        return json.loads(registry_path(self.project).read_text())['runs'][-1]['state']

    def stop(self):
        return boundary.record_turn_boundary(self.project, **self.session)


class RunInterruptionTests(unittest.TestCase):
    def test_active_same_session_is_diagnostic_only_and_never_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            registry = registry_path(run.project)
            packet = continuation_path(run.project, run.run['run_id'])
            before = (registry.read_bytes(), packet.read_bytes())
            with patch('agent_continuation_claim.runtime_session', return_value=run.session):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('already_active_same_session', result['result'])
            self.assertIsNone(result['packet'])
            self.assertEqual(before, (registry.read_bytes(), packet.read_bytes()))

    def test_active_foreign_session_or_process_remains_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            with patch('agent_continuation_claim.runtime_session', return_value={'runtime':'codex','session_id':'other'}):
                self.assertEqual('live_owner_refused', claim_resume(run.project, run.run['run_id'], expected_generation=0)['result'])
            with patch('agent_continuation_claim.runtime_session', return_value=run.session), patch('agent_continuation_claim.process_owner', return_value={'pid':1,'start_token':''}):
                self.assertEqual('live_owner_refused', claim_resume(run.project, run.run['run_id'], expected_generation=0)['result'])

    prior_verification = [{'id': 'before_edit', 'kind': 'unit', 'result': 'success',
                           'evidence_sha256': 'a' * 64, 'completed_at': '2026-08-13T00:00:00+00:00'}]

    def test_stop_and_reconcile_preserve_required_guidance_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            before = continuation_path(run.project, run.run['run_id']).read_bytes()
            changed = {'changed_signals': ['required_docs', 'rules_worktree']}
            with patch('agent_run_interruption.verify_drift', return_value=changed):
                run.stop()
            self.assertEqual(before, continuation_path(run.project, run.run['run_id']).read_bytes())
            transition_run(run.project, run.evidence, 'reconcile_required')
            with (patch('agent_continuation_checkpoint.runtime_session', return_value=run.session),
                  patch('agent_continuation_checkpoint.verify_drift', return_value=changed)):
                with self.assertRaisesRegex(ValueError, 'required guidance changed'):
                    write_continuation_checkpoint(project=run.project, rules=run.project,
                        run_id=run.run['run_id'], binding_path=run.evidence, kind='reconcile',
                        phase='acting', work={'objective': 'observe edits', 'verification': []})
            self.assertEqual('reconcile_required', run.state())
            self.assertEqual(before, continuation_path(run.project, run.run['run_id']).read_bytes())

    def test_reconcile_command_recovers_pending_mutation_without_success_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            write_continuation_checkpoint(
                project=run.project, rules=run.project, run_id=run.run['run_id'],
                kind='pre_mutation', binding_path=run.evidence,
                mutation={'kind': 'update', 'paths': ['source.txt']})
            (run.project / 'source.txt').write_text('partially completed edit\n')
            run.stop()
            with patch('agent_continuation_claim.runtime_session', return_value=run.session):
                refused = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('drift_refused', refused['result'])
            self.assertEqual('reconcile_required', run.state())
            args = SimpleNamespace(project=run.project, rules=run.project, work_stdin=True,
                                   checkpoint_kind='reconcile', phase='acting', last_completed=None,
                                   output=None, repair_cycle=False)
            summary = {'objective': 'finish the observed partial edit', 'verification': [],
                       'changed_scope': [{'path': 'source.txt', 'role': 'modified'}]}
            with (patch('agent_hook_checkpoint.run_binding_path', return_value=run.evidence),
                  patch('agent_hook_checkpoint._read_work_stdin', return_value=summary),
                  patch('agent_continuation_checkpoint.runtime_session', return_value=run.session),
                  redirect_stdout(io.StringIO())):
                self.assertEqual(0, checkpoint_hook(args))
            self.assertEqual('running', run.state())
            packet = json.loads(continuation_path(run.project, run.run['run_id']).read_text())
            self.assertIsNone(packet['checkpoint']['mutation_pending'])
            self.assertEqual([], packet['work']['verification'])
            self.assertFalse(list((run.project / '.moru').rglob('finish.json')))

    def test_own_session_reconciles_a_pending_mutation_its_turn_end_paused(self):
        # The Stop hook parks the run at `interrupted` at every turn end. A
        # close that never arrived left a pending mutation, and the documented
        # reconcile from the same session was refused because the run was not
        # `reconcile_required` -- so finish was blocked with no recovery path.
        for paused in ('interrupted', 'blocked', 'failed'):
            with self.subTest(state=paused), tempfile.TemporaryDirectory() as directory:
                run = Run(directory, packet=True)
                run.checkpoint()
                write_continuation_checkpoint(
                    project=run.project, rules=run.project, run_id=run.run['run_id'],
                    kind='pre_mutation', binding_path=run.evidence,
                    mutation={'kind': 'create', 'paths': ['notes/new.txt'], 'tool_use_id': 'toolu_lost'})
                (run.project / 'notes').mkdir()
                (run.project / 'notes' / 'new.txt').write_text('written\n')
                transition_run(run.project, run.evidence, paused)
                before = continuation_path(run.project, run.run['run_id']).read_bytes()
                work = {'objective': 'acknowledge the created file', 'verification': [],
                        'changed_scope': [{'path': 'notes/new.txt', 'role': 'created'}]}
                # Negative controls: a foreign session, and the owner without the
                # pending path in its observed scope, are both still refused.
                for identity, attempt in [({'runtime': 'codex', 'session_id': 'foreign'}, work),
                                          (run.session, {**work, 'changed_scope': []})]:
                    with patch('agent_continuation_checkpoint.runtime_session', return_value=identity):
                        with self.assertRaises(ValueError):
                            write_continuation_checkpoint(project=run.project, rules=run.project,
                                run_id=run.run['run_id'], binding_path=run.evidence,
                                kind='reconcile', phase='acting', work=attempt)
                    self.assertEqual(before, continuation_path(run.project, run.run['run_id']).read_bytes())
                    self.assertEqual(paused, run.state())
                with patch('agent_continuation_checkpoint.runtime_session', return_value=run.session):
                    write_continuation_checkpoint(project=run.project, rules=run.project,
                        run_id=run.run['run_id'], binding_path=run.evidence,
                        kind='reconcile', phase='acting', work=work)
                packet = json.loads(continuation_path(run.project, run.run['run_id']).read_text())
                self.assertIsNone(packet['checkpoint']['mutation_pending'])
                self.assertEqual([], packet['work']['verification'])
                self.assertEqual('running', run.state())

    def test_a_paused_run_without_a_pending_mutation_is_not_reconcilable(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            transition_run(run.project, run.evidence, 'interrupted')
            with patch('agent_continuation_checkpoint.runtime_session', return_value=run.session):
                with self.assertRaisesRegex(ValueError, 'reconcile requires'):
                    write_continuation_checkpoint(project=run.project, rules=run.project,
                        run_id=run.run['run_id'], binding_path=run.evidence, kind='reconcile',
                        phase='acting', work={'objective': 'observe', 'verification': []})
            self.assertEqual('interrupted', run.state())

    def test_reconcile_requires_own_session_and_empty_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            transition_run(run.project, run.evidence, 'reconcile_required')
            before = continuation_path(run.project, run.run['run_id']).read_bytes()
            for identity, work in [({'runtime': 'codex', 'session_id': 'foreign'},
                                    {'objective': 'observe', 'verification': []}),
                                   (run.session, {'objective': 'observe'})]:
                with patch('agent_continuation_checkpoint.runtime_session', return_value=identity):
                    with self.assertRaises(ValueError):
                        write_continuation_checkpoint(project=run.project, rules=run.project,
                            run_id=run.run['run_id'], binding_path=run.evidence,
                            kind='reconcile', phase='acting', work=work)
                self.assertEqual(before, continuation_path(run.project, run.run['run_id']).read_bytes())
                self.assertEqual('reconcile_required', run.state())

    def test_stop_captures_turn_edits_for_clean_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            before = run.checkpoint(verification=self.prior_verification)
            (run.project / 'source.txt').write_text('edited during turn\n')
            self.assertTrue(run.stop())
            with patch('agent_continuation_claim.runtime_session', return_value=run.session):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('ready', result['result'])
            self.assertEqual([], result['changed_signals'])
            self.assertGreater(result['packet']['generation'], before['generation'])
            self.assertEqual([], result['packet']['work']['verification'])

    def test_both_adapters_end_without_closeout_or_success_receipts(self):
        for runtime, adapter in [('codex', codex_stop_gate), ('claude', claude_stop_gate)]:
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as directory:
                run = Run(directory, runtime)
                output = io.StringIO()
                with patch.object(adapter, 'find_project_root', return_value=run.project), redirect_stdout(output):
                    self.assertEqual(0, adapter.decide({'cwd': str(run.project), 'session_id': 'bound-session'}))
                    self.assertEqual(0, adapter.decide({'cwd': str(run.project), 'session_id': 'bound-session', 'stop_hook_active': True}))
                self.assertEqual('', output.getvalue())
                self.assertEqual('interrupted', run.state())
                self.assertEqual([], active_runs(run.project))
                self.assertFalse(list((run.project / '.moru').rglob('finish.json')))
                self.assertFalse(list((run.project / '.moru').rglob('*.finished')))

    def test_stop_retains_authorized_work_that_records_no_action(self):
        # No recorded action is indistinguishable from a legitimate wait on a
        # question or declined approval, or from unrecorded work: never force a resume.
        for runtime, adapter in [('codex', codex_stop_gate), ('claude', claude_stop_gate)]:
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as directory:
                run = Run(directory, runtime)
                run.binding['route']['request_classification'] = {'response_mode': 'work', 'intent_envelope': {
                    'authority': 'envelope', 'schema_valid': True, 'effective_effect': 'local_write', 'failures': []}}
                run.evidence.write_text(json.dumps(run.binding))
                run.checkpoint('scoped')
                output = io.StringIO()
                with patch.object(adapter, 'find_project_root', return_value=run.project), redirect_stdout(output):
                    self.assertEqual(0, adapter.decide({'cwd': str(run.project), 'session_id': 'bound-session'}))
                self.assertEqual('', output.getvalue())
                self.assertEqual('interrupted', run.state())
                self.assertEqual([], active_runs(run.project))

    def test_no_run_stop_creates_no_state(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            self.assertFalse(boundary.record_turn_boundary(project, 'claude', 'session'))
            self.assertFalse((project / '.moru').exists())

    def test_foreign_session_and_unknown_versions_do_not_write(self):
        for version in [None, 1, 99, '2', True]:
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                run = Run(directory, version=version)
                before = registry_path(run.project).read_bytes()
                self.assertFalse(boundary.record_turn_boundary(run.project, 'claude', 'bound-session', run.evidence))
                self.assertFalse(boundary.record_turn_boundary(run.project, 'codex', 'foreign-session', run.evidence))
                handled = run.stop()
                self.assertEqual(version not in (None, 1) or type(version) is bool, handled)
                self.assertEqual(before, registry_path(run.project).read_bytes())

    def test_lock_and_write_failure_allow_turn_without_false_outcome(self):
        for failed_call in ['project_state_lock', 'atomic_write_json']:
            with self.subTest(call=failed_call), tempfile.TemporaryDirectory() as directory:
                run = Run(directory)
                before = registry_path(run.project).read_bytes()
                with patch.object(boundary, failed_call, side_effect=OSError('unavailable')):
                    self.assertTrue(run.stop())
                self.assertEqual(before, registry_path(run.project).read_bytes())
                self.assertEqual('running', run.state())

    def test_trusted_blocked_checkpoint_is_retained_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('blocked')
            packet = continuation_path(run.project, run.run['run_id'])
            before = packet.read_bytes()
            self.assertTrue(run.stop())
            self.assertEqual('blocked', run.state())
            self.assertEqual(before, packet.read_bytes())
            self.assertTrue(run.stop())
            self.assertEqual('blocked', run.state())

    def test_exact_stopped_session_resumes_after_drift_check(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint()
            run.stop()
            with patch('agent_continuation_claim.runtime_session', return_value=run.session):
                self.assertEqual('free', resume_list(run.project)['entries'][0]['holder'])
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('ready', result['result'])
            self.assertEqual('running', run.state())
            self.assertEqual('acting', result['packet']['phase'])

    def test_resuming_blocked_work_preserves_unresolved_external_outcome(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('blocked')
            run.stop()
            with patch('agent_continuation_claim.runtime_session', return_value=run.session):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('ready', result['result'])
            self.assertEqual('blocked', result['packet']['phase'])
            self.assertEqual(['external outcome unresolved'], result['packet']['work']['blockers'])
            self.assertFalse(list((run.project / '.moru').rglob('finish.json')))

    def test_stopped_session_cannot_bypass_a_foreign_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('blocked')
            before = continuation_path(run.project, run.run['run_id']).read_bytes()
            run.stop()
            foreign = dict(run.session, session_id='foreign')
            (run.project / 'source.txt').write_text('changed\n')
            with patch('agent_continuation_claim.runtime_session', return_value=foreign):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('live_owner_refused', result['result'])
            self.assertEqual(before, continuation_path(run.project, run.run['run_id']).read_bytes())

    def test_stopped_session_carries_its_own_byte_movement(self):
        """The turn boundary is not a broken premise for the session that ended it.

        Marking the run `interrupted` is unconditional, so this is every ordinary
        turn in which the agent edited anything. Refusing it meant the only
        remaining move was a fresh start for work that had not changed, and the
        refused claim left the run unresolvable behind it.
        """

        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('acting', verification=self.prior_verification)
            run.stop()
            (run.project / 'source.txt').write_text('changed by this session\n')

            with patch('agent_continuation_claim.runtime_session', return_value=run.session):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)

            self.assertEqual('ready', result['result'])
            # This fixture's rules root is its project, so one edit is reported
            # under both names; every signal is still handed to the agent.
            self.assertEqual(['project_worktree', 'rules_worktree'], result['changed_signals'])
            self.assertEqual('bounded local work', result['packet']['work']['objective'])
            self.assertEqual([], result['packet']['work']['verification'])
            self.assertEqual('running', run.state())

    def test_stopped_session_resumes_over_moved_guidance_and_gets_it_again(self):
        """A rules commit between turns moved a required doc's text.

        That used to refuse every paused run in every project bound to those
        rules. The session resumes, and its delivery marker is dropped so the
        gate hands the moved text to the next edit.
        """

        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('acting', verification=self.prior_verification)
            run.stop()
            marker = run.evidence.parent / 'required-docs-delivered.json'
            marker.write_text('{"delivered": []}')
            moved = {'status': 'drift_refused', 'changed_signals': ['required_docs'],
                     'affected_paths': ['guidance.md'], 'pending_state': None, 'phase': 'reconcile_required'}

            with (patch('agent_continuation_claim.runtime_session', return_value=run.session),
                  patch('agent_continuation_claim.verify_drift', return_value=moved)):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)

            self.assertEqual('ready', result['result'])
            self.assertEqual(['required_docs'], result['changed_signals'])
            self.assertEqual(['guidance.md'], result['affected_paths'])
            self.assertEqual([], result['packet']['work']['verification'])
            self.assertFalse(marker.exists())
            self.assertEqual('running', run.state())

    def test_moved_guidance_with_a_half_written_mutation_still_refuses(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('acting')
            run.stop()
            marker = run.evidence.parent / 'required-docs-delivered.json'
            marker.write_text('{"delivered": []}')
            moved = {'status': 'drift_refused', 'changed_signals': ['required_docs', 'pending_mutation'],
                     'affected_paths': ['guidance.md'], 'pending_state': 'pending_changed',
                     'phase': 'reconcile_required'}

            with (patch('agent_continuation_claim.runtime_session', return_value=run.session),
                  patch('agent_continuation_claim.verify_drift', return_value=moved)):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)

            self.assertEqual('drift_refused', result['result'])
            self.assertTrue(marker.exists())
            self.assertEqual('reconcile_required', run.state())

    def test_unmeasurable_drift_still_refuses_and_returns_the_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, packet=True)
            run.checkpoint('acting')
            run.stop()

            with (
                patch('agent_continuation_claim.runtime_session', return_value=run.session),
                patch('agent_continuation_claim._current_capture', side_effect=RuntimeError('unreadable')),
            ):
                result = claim_resume(run.project, run.run['run_id'], expected_generation=0)

            self.assertEqual('drift_refused', result['result'])
            self.assertIn('unmeasured', result['changed_signals'])
            self.assertIsNone(result['packet'])
            self.assertEqual('reconcile_required', run.state())
            # The refused claim is handed back, so the run still resolves.
            record = json.loads(registry_path(run.project).read_text())['runs'][-1]
            self.assertEqual(0, record['resume_generation'])

    def test_unknown_version_resume_refuses_without_registry_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory, version=99, packet=True)
            run.checkpoint()
            before = registry_path(run.project).read_bytes()
            result = claim_resume(run.project, run.run['run_id'], expected_generation=0)
            self.assertEqual('unsupported_lifecycle', result['result'])
            self.assertEqual(before, registry_path(run.project).read_bytes())

    def test_completed_record_is_never_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory)
            transition_run(run.project, run.evidence, 'completed')
            before = registry_path(run.project).read_bytes()
            self.assertFalse(run.stop())
            self.assertEqual(before, registry_path(run.project).read_bytes())

    def test_newer_terminal_binding_suppresses_older_active_record(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory)
            path = registry_path(run.project)
            registry = json.loads(path.read_text())
            registry['runs'].append(dict(registry['runs'][0], run_id=uuid.uuid4().hex, state='completed'))
            path.write_text(json.dumps(registry))
            before = path.read_bytes()
            self.assertFalse(run.stop())
            self.assertEqual(before, path.read_bytes())

    def test_known_versioned_evidence_allows_stop_on_registry_read_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Run(directory)
            with patch.object(boundary, 'read_registry_state', side_effect=OSError('unavailable')):
                self.assertTrue(boundary.record_turn_boundary(run.project, **run.session, evidence=run.evidence))
            self.assertEqual('running', run.state())

    def test_version_is_bound_without_changing_legacy_fingerprint(self):
        import hashlib
        route = {'command': 'task', 'gates': []}
        legacy = {'command': 'task', 'platform': None, 'concerns': [], 'docs': [], 'required_docs': [], 'reference_docs': [], 'gates': []}
        expected = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(expected, route_fingerprint(route))
        self.assertNotEqual(expected, route_fingerprint(dict(route, lifecycle_version=2)))

    def test_v2_adapters_block_once_when_unreported_edits_exist_then_interrupt(self):
        for runtime, adapter in [('codex', codex_stop_gate), ('claude', claude_stop_gate)]:
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as directory:
                run = Run(directory, runtime)
                marker = claude_stop_gate.edit_activity_marker(run.project, 'bound-session')
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text('', encoding='utf-8')
                first_out = io.StringIO()
                second_out = io.StringIO()
                with patch.object(adapter, 'find_project_root', return_value=run.project):
                    with redirect_stdout(first_out):
                        self.assertEqual(0, adapter.decide({'cwd': str(run.project), 'session_id': 'bound-session'}))
                    with redirect_stdout(second_out):
                        self.assertEqual(
                            0,
                            adapter.decide({
                                'cwd': str(run.project),
                                'session_id': 'bound-session',
                                'stop_hook_active': True,
                            }),
                        )
                first_payload = json.loads(first_out.getvalue())
                self.assertEqual('block', first_payload.get('decision'))
                self.assertEqual('', second_out.getvalue())
                self.assertEqual('interrupted', run.state())


if __name__ == '__main__':
    unittest.main()
