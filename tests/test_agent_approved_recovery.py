"""Approved lock recovery and duplicate discard, judged through the real gate.

Commands run only inside a temporary repository, and only after the gate
admitted them.
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import agent_approved_recovery as recovery
import agent_sub_run_preflight as preflight
import test_agent_cleanup_path

POLICY = {"schema_version": 1, "require_linked_worktree": True,
          "protected_branches": ["main"], "require_workflow_entry": True}


class _Repository(unittest.TestCase):
    decision = test_agent_cleanup_path.CleanupTests.decision
    effect = "destructive"

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                              cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve() / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        policy = self.repo / ".agents/shared/worktree-policy.json"
        policy.parent.mkdir(parents=True)
        policy.write_text(json.dumps(POLICY))
        (self.repo / ".gitignore").write_text(".moru/\n")
        (self.repo / "a").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-m", "base")
        self.actor, self.other = [self.repo / ".moru/worktrees" / name for name in ("actor", "other")]
        for path in (self.actor, self.other):
            self.git("worktree", "add", str(path))
        self.enter(self.effect)

    def enter(self, effect):
        self.run_info = preflight.prepare_sub_run_preflight(
            requesting_project=self.repo, target_repo=self.repo, work_dir=self.actor, rules=ROOT,
            runtime="claude", prompt="Clean the approved duplicates", requested_effect=effect,
            approved_effect=effect)

    def refused(self, command):
        self.assertIn(self.decision(command), ("deny", "ask"), command)

    def not_admitted(self, command):
        self.assertNotEqual("allow", self.decision(command), command)


class DiscardTests(_Repository):
    def setUp(self):
        super().setUp()
        # The integration branch took both copies, then moved past one of them.
        for text in ("landed\n", "landed, then extended\n"):
            (self.repo / "a").write_text(text)
            (self.repo / "new").write_text("new\n")
            self.git("add", ".")
            self.git("commit", "-m", text.strip())
        (self.other / "a").write_text("landed\n")
        (self.other / "new").write_text("new\n")
        self.restore = f"git -C {self.other} restore --staged --worktree -- ."
        self.clean = f"git -C {self.other} clean -fd -- ."

    def test_discards_duplicates_then_removes_the_clean_worktree(self):
        account = patch("agent_linked_checkout.authenticated_owner", return_value="owner")
        account.start()
        self.addCleanup(account.stop)
        self.git("branch", "-m", "owner/fix/other", cwd=self.other)
        self.git("add", "a", cwd=self.other)
        for command in (self.restore, self.clean, f"git -C {self.repo} worktree remove {self.other}"):
            self.assertEqual("allow", self.decision(command), command)
            subprocess.run(shlex.split(command), check=True, capture_output=True)
        self.assertFalse(self.other.exists())

    def test_reset_of_duplicates_is_admitted(self):
        self.assertEqual("allow", self.decision(f"git -C {self.other} reset --hard HEAD"))

    def test_unique_work_is_kept(self):
        cases = {
            "edited": lambda: (self.other / "a").write_text("mine\n"),
            "untracked": lambda: (self.other / "notes").write_text("new\n"),
            "staged only": lambda: ((self.other / "a").write_text("mine\n"), self.git("add", "a", cwd=self.other),
                                    (self.other / "a").write_text("landed\n")),
            "hidden": lambda: ((self.other / "a").write_text("mine\n"),
                               self.git("update-index", "--assume-unchanged", "a", cwd=self.other)),
            "symlink": lambda: ((self.other / "new").unlink(), (self.other / "new").symlink_to("a")),
        }
        for name, change in cases.items():
            with self.subTest(name):
                change()
                for command in (self.restore, self.clean, f"git -C {self.other} reset --hard"):
                    self.refused(command)
                self.git("update-index", "--no-assume-unchanged", "a", cwd=self.other)
                self.git("reset", "--hard", cwd=self.other)
                self.git("clean", "-fd", cwd=self.other)
                (self.other / "a").write_text("landed\n")
                (self.other / "new").write_text("new\n")
                self.assertEqual("allow", self.decision(self.restore), "control")

    def test_checkouts_in_use_are_kept(self):
        registry = self.other / ".moru/run-registry.json"
        registry.parent.mkdir(exist_ok=True)
        owner = {"pid": os.getpid()}
        for state in ("running", "paused", "failed"):
            registry.write_text(json.dumps({"runs": [{"run_id": "x", "state": state, "owner": owner}]}))
            with self.subTest(state):
                self.refused(self.restore)
        registry.write_text(json.dumps({"runs": [{"run_id": "x", "state": "completed", "owner": owner}]}))
        self.assertEqual("allow", self.decision(self.restore))
        worker = subprocess.Popen([sys.executable, "-c", "input()"], cwd=self.other, stdin=subprocess.PIPE)
        try:
            self.refused(self.restore)
        finally:
            worker.communicate(b"\n")
        status = self.repo / ".moru/hq/runs/r/status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"state": "running", "workDir": str(self.other)}))
        self.refused(self.restore)
        status.unlink()
        self.git("worktree", "lock", str(self.other))
        self.refused(self.restore)

    def test_only_a_registered_sibling_and_exact_commands(self):
        outside = self.repo.parent / "outside"
        self.git("worktree", "add", str(outside))
        for path in (outside, self.repo):
            (path / "a").write_text("landed\n")
            for verb in ("restore --staged --worktree -- .", "clean -fd -- .", "reset --hard"):
                self.assertEqual("", self.recovered(f"git -C {path} {verb}"), path)
                # `clean` already goes to the runtime's own permission flow there.
                (self.not_admitted if "clean" in verb else self.refused)(f"git -C {path} {verb}")
        (self.actor / "a").write_text("landed\n")
        self.assertEqual("", self.recovered(f"git -C {self.actor} restore -- ."))
        for command in (self.restore + " && true", f"git -C {self.other} clean -fdx -- .",
                        f"git -C {self.other} restore --source=main -- .", f"git -C {self.other} reset --hard main",
                        f"git -C {self.other}/../other restore -- .", f"git -C {self.other} restore -- $(ls)"):
            with self.subTest(command):
                self.assertEqual("", self.recovered(command))

    def recovered(self, command):
        import claude_pretool_gate as gate
        with patch.dict(os.environ, MORU_PRETOOL_RUNTIME="claude"):
            return recovery.approved_recovery(self.actor, self.run_info["sessionId"], command,
                                              shlex.split(command), gate.session_evidence, gate.evidence_is_fresh)

    def test_other_sessions_have_no_authority(self):
        self.assertIn(self.decision(self.restore, session="different"), ("deny", "ask"))


class UnapprovedDiscardTests(DiscardTests):
    """The same duplicates stay in place for a run approved only to write."""
    effect = "local_write"

    def test_discards_duplicates_then_removes_the_clean_worktree(self):
        for command in (self.restore, self.clean, f"git -C {self.other} reset --hard HEAD"):
            self.refused(command)

    test_reset_of_duplicates_is_admitted = test_unique_work_is_kept = None
    test_checkouts_in_use_are_kept = test_other_sessions_have_no_authority = None
    test_only_a_registered_sibling_and_exact_commands = None


class GitWriteDiscardTests(UnapprovedDiscardTests):
    effect = "git_write"


class LockTests(_Repository):
    effect = "git_write"

    def setUp(self):
        super().setUp()
        self.lock = self.repo / ".git/index.lock"
        self.make_lock()
        self.move = f"mv -n {self.lock} {self.lock}.stale-1"
        # Other Git processes on this machine must not decide these cases.
        older = patch.object(recovery, "_git_older_than", return_value=False)
        self.older = older.start()
        self.addCleanup(older.stop)

    def make_lock(self, text="", age=3600):
        self.lock.write_text(text)
        os.utime(self.lock, (time.time() - age,) * 2)

    def test_dead_empty_lock_is_moved_or_removed(self):
        for command in (f"rm {self.lock}", f"rm -f {self.lock}", self.move):
            self.assertEqual("allow", self.decision(command), command)
        subprocess.run(shlex.split(self.move), check=True)
        self.assertFalse(self.lock.exists())

    def test_read_only_watcher_does_not_hold_it(self):
        watcher = subprocess.Popen([sys.executable, "-c", "import sys; f=open(sys.argv[1]); print(1,flush=True); input()",
                                    str(self.lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        watcher.stdout.readline()
        try:
            self.assertEqual("allow", self.decision(self.move))
        finally:
            watcher.communicate(b"\n")

    def test_live_or_unproven_lock_stays(self):
        self.make_lock("DIRC")
        self.refused(self.move)
        self.make_lock(age=5)
        self.refused(self.move)
        self.make_lock()
        with self.lock.open("a") as held:
            writer = subprocess.Popen(["sleep", "30"], stdout=held)
        self.make_lock()
        try:
            self.refused(self.move)
        finally:
            writer.terminate()
            writer.wait()
        self.make_lock()
        self.older.return_value = True
        self.refused(self.move)
        self.older.return_value = False
        with patch.object(recovery, "_git_may_hold", side_effect=OSError):
            self.refused(self.move)
        self.assertEqual("allow", self.decision(self.move))

    def test_other_git_paths_and_forms_stay_refused(self):
        git = self.repo / ".git"
        (git / "index.lock.stale-0").touch()
        for command in (f"rm {git}/index", f"rm -f {git}/HEAD", f"rm -rf {git}", f"rm -rf {self.lock}",
                        f"rm {self.lock} {git}/config", f"mv -n {git}/index {git}/index.lock.stale-1",
                        f"mv {self.lock} {self.lock}.stale-1", f"mv -n {self.lock} {git}/index",
                        f"mv -n {self.lock} {git}/index.lock.stale-0", f"mv -n {self.lock} {self.repo}/a",
                        f"rm {git}/refs/../index.lock"):
            with self.subTest(command):
                self.refused(command)
        # The gate cannot read a chain; it keeps its existing deferral and is never admitted.
        self.not_admitted(f"{self.move} && rm {git}/index")
        target = self.repo / "empty"
        target.touch()
        os.utime(target, (1, 1))
        self.lock.unlink()
        self.lock.symlink_to(target)
        self.refused(self.move)


class LockApprovalTests(_Repository):
    effect = "local_write"

    def test_unapproved_run_keeps_the_lock(self):
        lock = self.repo / ".git/index.lock"
        lock.touch()
        os.utime(lock, (1, 1))
        with patch.object(recovery, "_git_older_than", return_value=False):
            self.refused(f"mv -n {lock} {lock}.stale-1")
            self.refused(f"rm {lock}")


class ProcessTests(unittest.TestCase):
    def judged(self, rows, created):
        done = subprocess.CompletedProcess([], 0, stdout=rows, stderr="")
        with patch.object(recovery.subprocess, "run", return_value=done):
            return recovery._git_older_than(time.time() - created)

    def test_only_git_that_predates_the_lock_counts(self):
        self.assertTrue(self.judged("01-00:00:00 /usr/bin/git commit -m x\n", 3600))
        self.assertTrue(self.judged("   01:30:00 git rebase\n", 3600))
        self.assertFalse(self.judged("   05:00 git status\n", 3600))
        self.assertFalse(self.judged("02-01:00:00 git -c a=b fsmonitor--daemon run\n  09:00:00 vim git\n", 3600))
        self.assertTrue(self.judged("", 3600))

    def test_git_or_a_writer_holds_the_lock(self):
        mine = f"p{os.getpid()}\ncpython\nf3\nar\n"
        for text, held in ((mine, False), (mine + "p1\ncagy-real\nf9\nar\n", False), (mine + "p1\ncgit\nf9\nar\n", True),
                           (mine + "p1\ncvim\nf9\nau\n", True), ("", True)):
            done = subprocess.CompletedProcess([], 0, stdout=text, stderr="")
            with self.subTest(text), patch.object(recovery.subprocess, "run", return_value=done):
                self.assertEqual(held, recovery._git_may_hold(Path("lock")))


if __name__ == "__main__":
    unittest.main()
