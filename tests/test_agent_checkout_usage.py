"""Live and malformed lsof coverage for checkout removal."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_checkout_usage as usage
from agent_approved_recovery import _open_files
from agent_cleanup_path import _idle
from agent_checkout_retirement import record_removal_attempt


class CheckoutUsageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.file = self.root / "build output"
        self.file.touch()

    def test_live_watcher_and_open_files(self):
        code = "import os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); print(fd,flush=True); input()"
        with subprocess.Popen([sys.executable, "-c", code, self.root], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as worker:
            try:
                self.assertTrue(worker.stdout.readline().strip().isdigit())
                self.assertFalse(_open_files(self.root))
                self.assertTrue(_idle(self.root))
                for mode in ("r", "a", "r+"):
                    with self.subTest(mode=mode), self.file.open(mode):
                        self.assertTrue(_open_files(self.root))
                        with self.assertRaisesRegex(ValueError, "in use"):
                            record_removal_attempt(self.root, self.root, "test", None)
            finally:
                worker.communicate(b"\n")

    def test_real_detached_reclamation_with_watcher_and_git_handle(self):
        from agent_aux_worktrees import reclaim

        def git(*args):
            return subprocess.check_output(["git", "-C", self.root, *args], stderr=subprocess.PIPE)

        git("init", "-b", "main")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "--allow-empty", "-m", "base")
        work = self.root / ".moru/worktrees/sample"
        git("worktree", "add", "--detach", str(work), "main")
        directory = Path(os.fsdecode(git("-C", str(work), "rev-parse", "--absolute-git-dir")).strip())
        fd = os.open(work, os.O_RDONLY)
        try:
            with (directory / "HEAD").open():
                self.assertFalse(reclaim(self.root, minimum_age=0)[0]["removed"])
                self.assertTrue(work.is_dir())
            result = reclaim(self.root, minimum_age=0)[0]
            self.assertTrue(result["removed"], result)
            self.assertFalse(work.exists())
        finally:
            os.close(fd)

    def test_only_explicit_read_only_dir_is_passive(self):
        probe = b"p17\nf9\nar\ntDIR\nn/checkout\n"
        watcher = b"p10849\nf42\nar\ntDIR\nn/checkout/src\n"
        self.assertEqual({(10849, 42): b"n/checkout/src"}, usage._watchers(probe + watcher, (17, 9)))
        for record in (b"fcwd\na \ntDIR", b"ftxt\nar\ntREG", b"f7\nar\ntREG",
                       b"f7\naw\ntDIR", b"f7\nau\ntDIR", b"f7\na \ntDIR",
                       b"f7\ntDIR", b"f7\nar", b"f42\nar\ntDIR"):
            with self.subTest(record=record), self.assertRaises(ValueError):
                usage._watchers(probe + watcher + record + b"\nn/checkout/file\n", (17, 9))
        for output in (b"", watcher, probe[:-1], probe + b"p9\n"):
            with self.assertRaises(ValueError):
                usage._watchers(output, (17, 9))

    def test_unavailable_changed_or_reused(self):
        watcher = {(123, 4): b"n/checkout"}
        for error in (OSError(), subprocess.TimeoutExpired("lsof", 20)):
            with patch.object(usage, "_sample", side_effect=error):
                self.assertTrue(usage.checkout_busy(self.root))
        with patch.object(usage, "_sample", return_value=watcher), patch.object(
                usage, "_owners", side_effect=[{123: b"first"}, {123: b"later"}]):
            self.assertTrue(usage.checkout_busy(self.root))
        with patch.object(usage, "_sample", side_effect=[watcher, {}]), patch.object(usage, "_owners"):
            self.assertTrue(usage.checkout_busy(self.root))
