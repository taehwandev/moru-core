import json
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
