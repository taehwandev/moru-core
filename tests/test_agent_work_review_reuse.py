import json
import subprocess
import unittest
from unittest.mock import patch

import test_agent_review_reuse as fixture
from agent_gate_evidence import resync_gate_evidence_ledger
from agent_review_reuse import ReviewReuse, inherit_publication_defaults


class WorkReviewReuseTests(unittest.TestCase):
    setUp = fixture.ReviewReuseTests.setUp
    git = fixture.ReviewReuseTests.git
    args = fixture.ReviewReuseTests.args
    cache = fixture.ReviewReuseTests.cache
    publish = fixture.ReviewReuseTests.publish

    def bind(self, args, work_id, previous):
        payload = json.loads(args.evidence.read_text())
        payload['work'] = {'id': work_id, 'previous_action': previous}
        payload['runtime_session'] = {'runtime': 'codex', 'session_id': 'same'}
        args.evidence.write_text(json.dumps(payload))
        resync_gate_evidence_ledger(args.evidence, payload)

    def test_same_work_reuses_machine_checks_on_any_action_route(self):
        self.bind(self.source, 'a' * 32, '')
        self.publish()
        for command in ('release', 'bugfix', 'refactor'):
            with self.subTest(command=command):
                current = self.args(command, 'b' * 32)
                self.bind(current, 'a' * 32, 'a' * 32)
                self.assertIsNotNone(self.cache(current).load())

    def test_unrelated_work_cannot_reuse_even_identical_source(self):
        self.bind(self.source, 'a' * 32, '')
        self.publish()
        current = self.args('bugfix', 'b' * 32)
        self.bind(current, 'c' * 32, 'c' * 32)
        self.assertIsNone(self.cache(current).load())

    def test_commit_staging_requirement_is_preserved(self):
        self.bind(self.source, 'a' * 32, '')
        self.publish()
        current = self.args('commit', 'b' * 32)
        self.bind(current, 'a' * 32, 'a' * 32)
        self.assertIsNone(self.cache(current).load())
        self.git('add', '--all')
        self.assertIsNotNone(self.cache(current).load())

    def test_changed_code_misses_shared_review_cache(self):
        self.bind(self.source, 'a' * 32, '')
        self.publish()
        current = self.args('bugfix', 'b' * 32)
        self.bind(current, 'a' * 32, 'a' * 32)
        (self.project / 'source.py').write_text('value = 3\n')
        self.assertIsNone(self.cache(current).load())

    def test_default_receipt_needs_no_advisory_capture_but_review_still_checks_staging_and_bytes(self):
        self.publish()
        current = self.args('commit', 'b' * 32)
        self.assertIsNotNone(ReviewReuse.publication_candidate(current.evidence))
        with patch.object(ReviewReuse, 'capture', side_effect=AssertionError('redundant advisory scan')):
            inherit_publication_defaults(current)
        self.assertEqual((25, ''), (current.max_changed_paths, current.structure_review_evidence))
        self.assertIsNone(self.cache(current).load())
        self.git('add', '--all')
        self.assertIsNotNone(self.cache(current).load())
        (self.project / 'source.py').write_text('value = 3\n')
        self.git('add', 'source.py')
        self.assertIsNone(self.cache(current).load())

    def test_each_inheritable_default_requires_an_intact_receipt(self):
        self.source.max_changed_paths = 48
        limit = self.publish()
        current = self.args('commit', 'b' * 32)
        inherit_publication_defaults(current)
        self.assertEqual(48, current.max_changed_paths)
        cached = ReviewReuse.read(limit.path)
        cached['snapshot']['limits']['max_changed_paths'] = 96
        limit.path.write_text(json.dumps(cached))
        current.max_changed_paths = 25
        inherit_publication_defaults(current)
        self.assertEqual(25, current.max_changed_paths)

        self.source.max_changed_paths = 25
        self.checks['structure_review_evidence'] = 'Reviewed the fixture module boundary'
        note = self.publish()
        inherit_publication_defaults(current)
        self.assertEqual(self.checks['structure_review_evidence'], current.structure_review_evidence)
        cached = ReviewReuse.read(note.path)
        cached['checks']['review_input']['structure_review_evidence'] = 'unverified'
        note.path.write_text(json.dumps(cached))
        current.structure_review_evidence = ''
        inherit_publication_defaults(current)
        self.assertEqual('', current.structure_review_evidence)


class ReviewObservationTests(unittest.TestCase):
    setUp = fixture.ReviewReuseTests.setUp
    git = fixture.ReviewReuseTests.git
    args = fixture.ReviewReuseTests.args
    cache = fixture.ReviewReuseTests.cache

    def capture(self, selected):
        import agent_review_reuse as reuse
        import agent_review_scope_inputs as scope
        from support.bounded_git import run_git
        from support.native_probe_transport import NativeProbe

        commands = []

        def record(command, **kwargs):
            commands.append(command[1:])
            return run_git(command, **kwargs)

        self.source.review_scope = 'pathspec' if selected else 'working-tree'
        with NativeProbe.python_only(), patch.object(reuse, 'run_git', record), patch.object(scope, 'run_git', record):
            snapshot = self.cache(paths=selected)
        return snapshot, commands

    def test_one_listing_for_index_and_untracked_preserves_byte_framing(self):
        name = 'H 100644 fake 0\tfile\n?'
        (self.project / name).write_text('new\n')
        self.git('add', 'source.py')
        snapshot, commands = self.capture([])
        self.assertEqual({'source.py', 'extra.py', name}, set(snapshot.before['files']))
        self.assertEqual(4, len(commands), commands)
        self.assertEqual(1, sum(cmd[0] == 'ls-files' for cmd in commands))
        (self.project / 'source.py').write_text('changed after staging\n')
        self.assertIsNone(self.capture([])[0].before)

    def test_one_scoped_capture_still_compares_a_new_observation(self):
        from agent_review_scope_inputs import scoped_review_digest
        paths = ['*.py']
        snapshot, commands = self.capture(paths)
        self.assertEqual(8, len(commands), commands)
        self.assertEqual(1, sum('--verify' in cmd for cmd in commands))
        self.assertEqual(1, sum('--name-only' in cmd and '--cached' not in cmd for cmd in commands))
        self.assertEqual(scoped_review_digest(snapshot.project, paths), snapshot.before['scope_inputs'])
        self.assertEqual({'source.py', 'extra.py'}, set(snapshot.before['files']))
        (self.project / 'extra.py').write_text('edited during validation\n')
        failures = []
        snapshot.complete(self.checks, failures)
        self.assertTrue(failures)
        self.assertIn('scope_inputs', self.checks['review_snapshot_stability']['changed_fields'])

    def test_unmerged_outside_pathspec_still_blocks_reuse(self):
        oid = self.git('rev-parse', 'HEAD:rule.md').decode().strip()
        rows = ['0 ' + '0' * len(oid) + '\trule.md\n']
        rows.extend(f'100644 {oid} {stage}\trule.md\n' for stage in (1, 2, 3))
        subprocess.run(['git', 'update-index', '--index-info'], cwd=self.project,
                       input=''.join(rows).encode(), check=True)
        for paths in ([], ['source.py']):
            self.assertIsNone(self.capture(paths)[0].before)

    def test_bad_inventory_cannot_supply_an_index(self):
        from agent_review_scope_inputs import snapshot_inventory, verify_snapshot_index
        for raw in (b'? unfinished', b'Z name\0', b'? \0', b'H no-tab\0', b'H entry\t\0', b'\0'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                _, _, index = snapshot_inventory(lambda *args: raw, self.project, [])
                verify_snapshot_index(index, set(), {})
