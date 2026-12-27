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
