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

    def _stopped_rebase(self, backend="merge"):
        """Temporary linked worktree stopped on a real rebase conflict."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_EDITOR="true",
                   GIT_AUTHOR_NAME="f", GIT_AUTHOR_EMAIL="f@example.invalid",
                   GIT_COMMITTER_NAME="f", GIT_COMMITTER_EMAIL="f@example.invalid")
        repo = Path(tempfile.mkdtemp(dir=self.root))
        work = repo / ".moru/worktrees/topic"

        def git(*args, cwd=work, check=True):
            return subprocess.run(["git", "-C", cwd, *args], env=env, check=check,
                                  capture_output=True).stdout

        def commit(cwd, text):
            (cwd / "f").write_text(text)
            git("add", "f", cwd=cwd)
            git("commit", "-qm", text, cwd=cwd)

        git("init", "-qb", "main", cwd=repo)
        commit(repo, "base")
        git("worktree", "add", "-qb", "topic", str(work), "main", cwd=repo)
        commit(work, "topic")
        commit(repo, "main")
        git("rebase", "--" + backend, "main", check=False)
        directory = Path(os.fsdecode(git("rev-parse", "--absolute-git-dir")).strip())
        return work, directory, git

    def _finish(self, work, git):
        (work / "f").write_text("resolved")
        git("add", "f")
        git("rebase", "--continue")

    def test_finished_rebase_residue_is_idle(self):
        for backend in ("merge", "apply"):
            with self.subTest(backend=backend):
                work, directory, git = self._stopped_rebase(backend)
                self.assertTrue((directory / f"rebase-{backend}").is_dir())
                self.assertTrue(usage.checkout_busy(work))
                self._finish(work, git)
                if backend == "merge":
                    self.assertTrue((directory / "REBASE_HEAD").is_file())
                self.assertFalse(usage.checkout_busy(work))
                git("commit", "-qm", "later (start): x", "--allow-empty")
                self.assertFalse(usage.checkout_busy(work))
                with (work / "f").open():
                    self.assertTrue(usage.checkout_busy(work))

    def test_residue_with_other_or_uncertain_state_stays_busy(self):
        work, directory, git = self._stopped_rebase()
        self._finish(work, git)
        residue = directory / "REBASE_HEAD"
        original = residue.read_bytes()
        for name in ("index.lock", "HEAD.lock", "REBASE_HEAD.lock", "MERGE_HEAD", "CHERRY_PICK_HEAD",
                     "REVERT_HEAD", "MERGE_AUTOSTASH", "BISECT_LOG", "sequencer", "rebase-merge",
                     "rebase-apply"):
            with self.subTest(name=name):
                (directory / name).write_bytes(original)
                self.assertTrue(usage.checkout_busy(work))
                (directory / name).unlink()
        for content in (b"", b"junk\n", b"0" * 40 + b"\n", original * 2):
            with self.subTest(content=content):
                residue.write_bytes(content)
                self.assertTrue(usage.checkout_busy(work))
        residue.write_bytes(original)
        other = self.root / "other"
        os.link(residue, other)
        self.assertTrue(usage.checkout_busy(work))
        other.unlink()
        residue.rename(other)
        residue.symlink_to(other)
        self.assertTrue(usage.checkout_busy(work))
        residue.unlink()
        other.rename(residue)
        self.assertFalse(usage.checkout_busy(work))
        git("checkout", "-q", "--detach")
        self.assertTrue(usage.checkout_busy(work))
        git("checkout", "-q", "topic")
        blob = git("rev-parse", "HEAD:f").decode().strip()
        subprocess.run(["git", "-C", work, "update-index", "--index-info"], check=True,
                       input=f"0 {'0' * 40}\tf\n100644 {blob} 2\tf\n".encode())
        self.assertTrue(usage.checkout_busy(work))

    def test_quit_rebase_residue_stays_busy(self):
        work, directory, git = self._stopped_rebase()
        self._finish(work, git)
        git("reset", "-q", "--hard", "main~1")
        (work / "f").write_text("again")
        git("commit", "-qam", "again")
        git("rebase", "main", check=False)
        git("rebase", "--quit")
        git("reset", "-q", "--hard")
        git("checkout", "-q", "topic")
        self.assertTrue((directory / "REBASE_HEAD").is_file())
        self.assertFalse((directory / "rebase-merge").exists())
        self.assertTrue(usage.checkout_busy(work))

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
