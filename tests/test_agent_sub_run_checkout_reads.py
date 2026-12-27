"""Direct HQ checkout command scope, preservation and fresh evidence."""
import io
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import agent_sub_run as sub
from support.native_probe_transport import NativeProbe


class CheckoutReadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.hq = self.root / '.moru/hq'
        self.work = self.root / '.moru/worktrees/hq-subreq-9'
        self.branch = 'hq/subreq-9'
        self.status = self.hq / 'runs/hqrun-9/status.json'
        self.receipt = self.hq / 'sub-requests/subreq-9.processed.json'
        self.inbox = self.hq / 'lead-inbox/leadreq-9.json'
        self.write(self.status, runId='hqrun-9', state='done')
        self.write(self.inbox, id='leadreq-9', request='synthetic')
        self.write(self.receipt, inboxId='leadreq-9', runId='hqrun-9',
                   workDir=str(self.work), branch=self.branch)

    def write(self, path, **value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def git(self, *args):
        subprocess.run(['git', '-C', self.root, *args], check=True, capture_output=True)

    def checkout(self):
        self.git('init', '-b', 'main')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                 'commit', '--allow-empty', '-m', 'base')
        self.git('worktree', 'add', '-b', self.branch, str(self.work), 'HEAD')

    def cli(self, *args, expected=0):
        output, errors = io.StringIO(), io.StringIO()
        before = NativeProbe.suppressed()
        with redirect_stdout(output), redirect_stderr(errors):
            code = sub.main(['--project', str(self.root), *args])
        self.assertEqual(expected, code, errors.getvalue())
        self.assertEqual(before, NativeProbe.suppressed())
        if expected:
            self.assertEqual('', output.getvalue())
            self.assertTrue(errors.getvalue())
            return
        self.assertEqual('', errors.getvalue())
        return json.loads(output.getvalue())

    def test_retire_keeps_rechecking_dirty_lock_and_owner_without_child_probes(self):
        self.checkout()
        item = self.work / 'dirty'
        item.write_text('retain')
        with patch.object(NativeProbe, '_invoke', side_effect=AssertionError('nested probe')):
            def retire():
                result = self.cli('retire', '--run-id', 'hqrun-9')
                self.assertFalse(result['worktreeRemoved'])
                self.assertEqual('retain', item.read_text())
                return result['kept']

            dirty = retire()
            self.git('worktree', 'lock', str(self.work))
            self.assertIn('locked', retire())
            self.git('worktree', 'unlock', str(self.work))
            self.write(self.receipt, runId='hqrun-9', reqId='foreign', branch=self.branch, workDir=str(self.work))
            self.assertIn('mismatched', retire())
            self.assertNotIn('mismatched', dirty)

    def test_inbox_done_inspects_locally_and_restores_scope_on_duplicate(self):
        self.checkout()
        with patch.object(NativeProbe, '_invoke', side_effect=AssertionError('nested probe')):
            args = ('inbox-done', '--id', 'leadreq-9', '--summary', 'synthetic')
            result = self.cli(*args)
            self.assertFalse(result['checkouts'][0]['worktreeRemoved'])
            self.assertTrue(self.work.exists())
            receipt = self.inbox.with_name('leadreq-9.done.json')
            original = receipt.read_bytes()
            self.cli(*args, expected=1)
            self.assertEqual(original, receipt.read_bytes())

    def test_keep_reason_runs_in_the_original_scope(self):
        original = NativeProbe.suppressed()

        def unmerged(*args, **kwargs):
            self.assertTrue(NativeProbe.suppressed())
            return {'kept': sub.UNMERGED_CHECKOUT, 'worktreeRemoved': False}

        def keep(*args):
            self.assertEqual(original, NativeProbe.suppressed())
            return 'review pending'

        with patch.object(sub, 'retire_finished_checkout', side_effect=unmerged), \
                patch.object(sub, '_checkout_keep_reason', side_effect=keep):
            self.assertEqual('review pending', self.cli('retire', '--run-id', 'hqrun-9')['keepReason'])

    def test_standalone_copy_without_transport(self):
        with patch.dict(sys.modules, {'support.path_inventory': None, 'support.native_probe_transport': None}):
            script = runpy.run_path(sub.__file__)
            with script['_checkout_reads']():
                self.assertIsNone(script['path_inventory'])


class ReceiptObservationTests(unittest.TestCase):
    setUp = CheckoutReadTests.setUp
    checkout = CheckoutReadTests.checkout
    git = CheckoutReadTests.git
    write = CheckoutReadTests.write
    cli = CheckoutReadTests.cli

    def test_one_read_per_file_and_no_reuse_across_retire_calls(self):
        self.checkout()
        self.git('worktree', 'lock', str(self.work))
        folder = self.receipt.parent
        for i in range(509):
            self.write(folder / f'subreq-other-{i}.processed.json', runId=f'other-{i}')
        (folder / 'subreq-bad.processed.json').write_text('{')
        (folder / 'subreq-link.processed.json').symlink_to(self.receipt)
        with patch.object(sub, '_read', wraps=sub._read) as read:
            self.assertIn('locked', self.cli('retire', '--run-id', 'hqrun-9')['kept'])
        reads = [args[0] for args, _ in read.call_args_list if args[0].parent == folder]
        self.assertEqual(512, len(reads))
        self.assertCountEqual(list(folder.iterdir()), reads)
        self.receipt.write_text('{')
        self.assertEqual('no worktree', self.cli('retire', '--run-id', 'hqrun-9')['kept'])

    def test_last_receipt_and_last_valid_predecessor_are_independent(self):
        self.write(self.status, runId='hqrun-9', state='done', continuedBy='hqrun-10')
        self.write(self.hq / 'runs/hqrun-10/status.json', runId='hqrun-10', state='done')
        self.write(self.receipt.with_name('subreq-0.processed.json'), runId='hqrun-10',
                   previousRunId='hqrun-9', workDir='other')
        self.write(self.receipt.with_name('subreq-z.processed.json'), runId='hqrun-10',
                   reqId='subreq-z', workDir=str(self.work), branch='other')
        chain, receipt = sub._checkout_receipt(self.root, 'hqrun-10')
        self.assertEqual(['hqrun-9', 'hqrun-10'], chain)
        self.assertEqual(self.branch, receipt['branch'])
        self.write(self.status, runId='hqrun-9', state='done')
        self.assertEqual('other', sub._checkout_receipt(self.root, 'hqrun-10')[1]['branch'])

    def test_retirement_checks_ownership_again_before_archiving(self):
        self.checkout()
        check = sub._checkout_leftovers

        def changed(work, **kwargs):
            result = check(work, **kwargs)
            self.write(self.receipt, runId='hqrun-9', reqId='foreign', branch=self.branch, workDir=str(work))
            return result

        with patch.object(sub, '_checkout_leftovers', side_effect=changed), \
                patch('agent_checkout_archive.archive_checkout_evidence') as archive:
            result = self.cli('retire', '--run-id', 'hqrun-9')
        self.assertFalse(result['worktreeRemoved'])
        self.assertTrue(self.work.exists())
        archive.assert_not_called()

    def test_replaced_draft_rechecks_ownership_before_recording_proof(self):
        self.checkout()
        (self.work / 'draft').write_text('retain')
        self.write(self.status, runId='hqrun-9', state='superseded')

        def replacement(*args):
            self.receipt.write_text('{')
            return {'commit': 'a' * 40}, ''

        with patch.object(sub, '_replacement_evidence', side_effect=replacement), \
                patch('agent_aux_worktrees._cwd_paths', return_value=[]):
            result = self.cli('retire', '--run-id', 'hqrun-9')
        self.assertEqual('draft changed during retirement inspection', result['kept'])
        self.assertFalse(self.status.with_name('checkout-replacement.json').exists())
        self.assertEqual('retain', (self.work / 'draft').read_text())


class RepeatedRefusalTests(unittest.TestCase):
    checkout = CheckoutReadTests.checkout
    git = CheckoutReadTests.git
    write = CheckoutReadTests.write
    cli = CheckoutReadTests.cli
    reason = 'local changes or ignored files lack safe retirement proof'

    def setUp(self):
        CheckoutReadTests.setUp(self)
        self.checkout()
        self.item = self.work / 'draft'
        self.item.write_text('retain')
        self.prior = dict(runId='hqrun-9', worktreeRemoved=False, kept=self.reason)
        self.write(self.status, runId='hqrun-9', state='done', checkoutRetirement=self.prior)

    def retire(self):
        return self.cli('retire', '--run-id', 'hqrun-9')

    def test_repeated_refusal_still_sweeps_archives_and_checks_new_content(self):
        with patch.object(sub, '_retire_landed_checkout', side_effect=AssertionError('duplicate checks')), \
                patch.object(sub, '_sweep_archives', wraps=sub._sweep_archives) as sweep:
            self.assertEqual(self.prior, self.retire())
        sweep.assert_called_once_with(self.root)
        self.assertEqual('retain', self.item.read_text())
        (self.root / 'draft').write_text('retain')
        self.git('add', 'draft')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                 'commit', '-m', 'published')
        with patch('agent_checkout_usage.checkout_busy', return_value=True) as busy:
            self.assertEqual('checkout verification failed (ValueError)', self.retire()['kept'])
        busy.assert_called_once_with(self.work)
        self.assertTrue(self.item.exists())
        self.assertTrue(self.retire()['worktreeRemoved'])

    def test_more_specific_hazards_still_win_over_previous_refusal(self):
        self.git('worktree', 'lock', str(self.work))
        self.assertIn('locked', self.retire()['kept'])
        self.git('worktree', 'unlock', str(self.work))
        self.write(self.work / '.moru/run-registry.json', runs=[{'state': 'running'}])
        self.assertIn('unsettled Moru run', self.retire()['kept'])
        self.write(self.hq / 'runs/hqrun-10/status.json', state='running', workDir=str(self.work))
        self.assertEqual('it holds an unsettled HQ run', self.retire()['kept'])

    def test_specific_draft_inspection_precedes_previous_refusal(self):
        self.write(self.status, runId='hqrun-9', state='stopped', checkoutRetirement=self.prior)
        self.assertEqual('no linked replacement run', self.retire()['kept'])
        self.assertTrue(self.item.exists())

    def test_failed_early_inspection_does_not_retry_into_a_removal(self):
        with patch.object(sub, '_checkout_leftovers', side_effect=OSError('unreadable')) as inspect, \
                patch.object(sub, '_retire_landed_checkout') as remove:
            self.assertEqual('checkout verification failed (OSError)', self.retire()['kept'])
        inspect.assert_called_once()
        remove.assert_not_called()
        self.assertTrue(self.item.exists())

    def test_unreadable_or_stale_hint_does_not_authorize_removal(self):
        for prior in ([], {'worktreeRemoved': True, 'kept': self.reason}, None):
            self.write(self.status, runId='hqrun-9', state='done', checkoutRetirement=prior)
            with patch.object(sub, '_retire_landed_checkout', wraps=sub._retire_landed_checkout) as full:
                self.assertEqual(self.prior, self.retire())
            full.assert_called_once()
        self.assertTrue(self.item.exists())
