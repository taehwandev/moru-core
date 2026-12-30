"""Exercise ordinary delivery in a separate, real repository."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from test_agent_pending_publication import admitted, git, initialize_git
import agent_checkout_closeout as closeout
import agent_pending_publication as pending
from agent_publication_admission import PublicationAdmission


class CheckoutCloseoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name).resolve()
        initialize_git(root)
        git(root, 'branch', '-M', 'main')
        (root / '.git/info/exclude').write_text('.moru/\n')
        self.branch = 'tester/fix/ordinary'
        self.work = root / '.moru/worktrees/ordinary'
        git(root, 'worktree', 'add', '-b', self.branch, str(self.work))
        run = 'a' * 32
        state = self.work / '.moru'
        self.ev = state / 'runs' / run / 'preflight.json'
        self.ev.parent.mkdir(parents=True)
        self.registry = state / 'run-registry.json'
        self.registry.write_text(json.dumps(dict(runs=[dict(run_id=run, state='completed', updated_at='1')])))
        self.ev.with_name('finish.json').write_text(json.dumps(dict(
            run_id=run, project=str(self.work), verdict='passed')))
        self.source = self.work / 'ordinary.py'
        self.source.write_text('x = 1\n')

    def record(self, effect):
        rules = self.root / '.moru/rules'
        rules.mkdir()
        self.ev.write_text(json.dumps(dict(admitted(effect), project=str(self.work), rules=str(rules))))
        return closeout.record_checkout(self.work, self.ev)

    def test_local_edits_are_not_delivered_or_discarded(self):
        self.assertIn('uncommitted', self.record('local_write'))
        self.assertIn('uncommitted', closeout.sweep(self.root)[0]['kept'])
        self.assertTrue(self.source.exists())
        self.registry.write_text(self.registry.read_text().replace('completed', 'running'))
        self.assertIn('active', closeout.sweep(self.root)[0]['kept'])
        self.registry.write_text(self.registry.read_text().replace('"state"', '"hq_run_id":"worker","state"'))
        self.assertEqual([], closeout.sweep(self.root))

    def landed(self):
        git(self.work, 'add', self.source.name)
        self.record('git_write')
        base = git(self.work, 'rev-parse', 'HEAD')
        items = [dict(checkpoint=name, state='observed') for name in
                 ('publication.commit', 'publication.integrate/main')]
        proof = pending.LocalDeliveryProof.capture(self.work, base, self.branch, items, pending._git)
        record = dict(schema_version=2, source_branch=self.branch, base_head=base, items=items,
                      run_id=self.ev.parent.name, evidence_sha256=pending._sha(self.ev), local_delivery=proof)
        pending._path(self.ev).write_text(json.dumps(record))
        self.assertTrue(PublicationAdmission.record_finish(self.work, self.ev))
        git(self.work, 'commit', '-qm', 'reviewed')
        self.assertIn('not integrated', closeout.sweep(self.root)[0]['kept'])
        git(self.root, 'merge', '--ff-only', self.branch)

    def test_notice_is_not_closure_and_lock_prevents_retirement(self):
        self.landed()
        for _ in range(2):
            self.assertIn('Integrated checkout', pending._retirement_notice(self.work, self.ev))
        git(self.root, 'worktree', 'lock', '--reason', 'owner keep', str(self.work))
        self.assertIn('kept', closeout.sweep(self.root)[0])
        self.assertFalse(pending._retirement_notice(self.work, self.ev))

    def test_pending_delivery_and_missing_or_corrupt_evidence_keep_checkout(self):
        self.landed()
        path = pending._path(self.ev)
        record = json.loads(path.read_text())
        record['items'][0]['state'] = 'pending'
        path.write_text(json.dumps(record))
        with patch('agent_retire_delivery.retire') as retire:
            self.assertIn('pending', closeout.sweep(self.root)[0]['kept'])
            path.write_text('{')
            self.assertIn('kept', closeout.sweep(self.root)[0])
            path.unlink()
            self.assertIn('kept', closeout.sweep(self.root)[0])
            retire.assert_not_called()

    def test_git_authority_is_not_created_by_a_local_write(self):
        self.record('local_write')
        state = json.loads(self.ev.with_name('checkout-closeout.json').read_text())
        self.assertEqual('retained', state['state'])
        self.assertIn('no Git authority', state['reason'])
        self.assertFalse(self.ev.with_name('publication.json').exists())

    def test_only_exact_observed_integration_reaches_retirement(self):
        self.landed()
        with patch('agent_retire_delivery.retire') as retire:
            self.assertIn('worktreeRemoved', closeout.sweep(self.root)[0])
            retire.assert_called_once_with(self.root, self.work, self.branch,
                                           git(self.work, 'rev-parse', 'HEAD'), local_only=True)
            retire.reset_mock()
            self.source.write_text('x = 2\n')
            self.assertIn('uncommitted', closeout.sweep(self.root)[0]['kept'])
            retire.assert_not_called()

    def test_actual_local_retirement_with_owner_and_idle_probes_stubbed(self):
        self.landed()
        git(self.root, 'remote', 'add', 'origin', 'https://github.com/tester/demo.git')
        git(self.root, 'update-ref', 'refs/remotes/origin/main', 'main')
        with patch('agent_retire_delivery._forge'), patch('agent_checkout_usage.checkout_busy', return_value=False):
            self.assertIn('worktreeRemoved', closeout.sweep(self.root)[0])
        self.assertFalse(self.work.exists())
        self.assertFalse(git(self.root, 'branch', '--list', self.branch))
        self.assertTrue((self.root / self.source.name).is_file())
        self.assertEqual([], closeout.sweep(self.root))

    def test_direct_fast_forward_requires_verified_stop_and_unchanged_tree(self):
        from agent_published_checkout import local_checkout_notice

        self.record('git_write')
        git(self.work, 'add', self.source.name)
        self.assertTrue(PublicationAdmission.record_finish(self.work, self.ev))
        git(self.work, 'commit', '-qm', 'reviewed')
        git(self.root, 'merge', '--ff-only', self.branch)
        git(self.root, 'update-ref', 'refs/remotes/origin/main', 'main')
        with patch('agent_retire_delivery.retire') as retire:
            self.assertIn('kept', closeout.sweep(self.root)[0])
            retire.assert_not_called()
            for _ in range(2):
                self.assertIn('Integrated checkout', local_checkout_notice(self.work, self.ev))
            self.assertIn('worktreeRemoved', closeout.sweep(self.root)[0])
            retire.assert_called_once()
            git(self.work, 'commit', '--allow-empty', '-qm', 'later work')
            git(self.root, 'merge', '--ff-only', self.branch)
            self.assertIn('kept', closeout.sweep(self.root)[0])
            retire.assert_called_once()
