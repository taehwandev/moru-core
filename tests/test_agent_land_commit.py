"""`land --commit` puts an approved, finished sub run on the default branch with no manual Git, and nothing else."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub  # noqa: E402
import subprocess  # noqa: E402

MESSAGE = "feat: add hello"


class LandCommitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.hq = self.project / ".moru" / "hq"
        self.git(self.project, "init", "-q", "-b", "main")
        for key, value in (("user.email", "t@e"), ("user.name", "t")):
            self.git(self.project, "config", key, value)
        (self.project / ".git/info/exclude").write_text(".moru/\n")
        (self.project / "README.md").write_text("# demo\n")
        (self.project / "other.txt").write_text("base\n")
        self.git(self.project, "add", ".")
        self.git(self.project, "commit", "-qm", "init")
        self.work = self.project / ".moru" / "worktrees" / "hq-subreq-9"
        self.git(self.project, "worktree", "add", "-q", "-b", "hq/subreq-9", str(self.work), "HEAD")
        (self.work / "hello.sh").write_text("echo hello\n")
        self.write(self.hq / "runs/hqrun-9/status.json", {"runId": "hqrun-9", "state": "done"})
        self.write(self.hq / "lead-inbox/leadreq-a.json", {"id": "leadreq-a"})
        self.request(approvedEffect="git_write", inboxId="leadreq-a")
        self.core_run("completed")

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def write(self, path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))

    def request(self, **extra):
        self.write(self.hq / "sub-requests/subreq-9.processed.json",
                   {"runId": "hqrun-9", "workDir": str(self.work), "branch": "hq/subreq-9", **extra})

    def core_run(self, state):
        self.write(self.work / ".moru/run-registry.json",
                   {"runs": [{"run_id": "r1", "state": state, "hq_run_id": "hqrun-9"}]})

    def cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sub.main(["--project", str(self.project), "land", "--run-id", "hqrun-9", "--commit", *extra])
        return code, out.getvalue(), err.getvalue()

    def state(self):
        return (self.git(self.project, "rev-parse", "HEAD"), self.git(self.project, "status", "--porcelain"))

    def assert_refused(self, expected, *extra):
        before = self.state()
        code, _, error = self.cli(*extra)
        self.assertEqual(1, code)
        self.assertIn(expected, error)
        self.assertEqual(before, self.state())
        self.assertTrue(self.work.is_dir())

    def test_an_approved_finished_run_is_committed_on_main_and_its_checkout_retired(self):
        (self.project / "other.txt").write_text("the owner's unrelated edit\n")
        code, out, error = self.cli("--message", MESSAGE)
        self.assertEqual(0, code, error)
        result = json.loads(out)
        self.assertEqual((True, "ff", True), (result["landed"], result["mode"], result["worktreeRemoved"]))
        self.assertEqual(MESSAGE, self.git(self.project, "log", "-1", "--format=%s").strip())
        self.assertEqual(" M other.txt\n", self.git(self.project, "status", "--porcelain"))
        self.assertFalse(self.work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", "hq/subreq-9"))
        self.assertEqual("done", sub.mark_inbox_done(self.project, "leadreq-a", record_only=True)["state"])

    def test_the_sub_runs_own_commit_is_merged_when_main_moved_on(self):
        self.git(self.work, "add", "hello.sh")
        self.git(self.work, "commit", "-qm", "worker")
        self.git(self.project, "commit", "-q", "--allow-empty", "-m", "moved")
        code, out, error = self.cli()
        self.assertEqual(0, code, error)
        self.assertEqual("merge", json.loads(out)["mode"])
        self.assertIn("worker", self.git(self.project, "log", "--format=%s"))
        self.assertEqual("", self.git(self.project, "status", "--porcelain"))

    def test_without_recorded_approval_nothing_is_committed(self):
        for extra in ({}, {"approvedEffect": "local_write"}):
            with self.subTest(extra=extra):
                self.request(**extra)
                self.assert_refused("no recorded git_write approval", "--message", MESSAGE)

    def test_an_unfinished_or_missing_moru_run_is_not_committed(self):
        for state in ("running", "cancelled"):
            with self.subTest(state=state):
                self.core_run(state)
                self.assert_refused("Moru run", "--message", MESSAGE)

    def test_a_project_off_its_default_branch_or_with_staged_work_is_left_alone(self):
        (self.project / "other.txt").write_text("staged\n")
        self.git(self.project, "add", "other.txt")
        self.assert_refused("staged changes", "--message", MESSAGE)
        self.git(self.project, "commit", "-qm", "owner")
        self.git(self.project, "switch", "-qc", "topic")
        self.assert_refused("not its default branch", "--message", MESSAGE)

    def test_a_conflicting_change_leaves_main_as_it_was(self):
        (self.work / "README.md").write_text("# sub\n")
        (self.project / "README.md").write_text("# main\n")
        self.git(self.project, "commit", "-qam", "main readme")
        self.assert_refused("do not merge", "--message", MESSAGE)

    def test_uncommitted_changes_need_a_message(self):
        self.assert_refused("pass --message")

    def duplicate_first_commit(self):
        base = self.git(self.project, "rev-parse", "HEAD").strip()
        for root in (self.project, self.work):
            (root / "hello.sh").write_text("echo hello\n")
            (root / "hello.sh").chmod(0o755)
            (root / "other.txt").unlink()
            (root / "README.md").write_text("first\n")
            for number in range(33):
                (root / f"file-{number}").write_text(f"{number}\n")
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-qm", "first")
        first = self.git(self.work, "rev-parse", "HEAD").strip()
        (self.work / "README.md").write_text("follow-up\n")
        (self.work / "file-0").unlink()
        (self.work / "follow-up.txt").write_text("successor\n")
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-qm", "follow-up")
        tip = self.git(self.work, "rev-parse", "HEAD").strip()
        self.assertEqual(36, len(self.git(self.project, "status", "--porcelain").splitlines()))
        return base, first, tip

    def test_36_exact_changes_can_be_integrated_with_a_followup(self):
        base, first, tip = self.duplicate_first_commit()
        original = self.state()
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(self.project, "merge", "--ff-only", tip)
        self.assertEqual(original, self.state())
        code, out, error = self.cli("--keep-worktree")
        self.assertEqual(0, code, error)
        recovery = json.loads(out)["recoveryRef"]
        self.assertEqual(first, self.git(self.project, "rev-parse", recovery).strip())
        self.assertEqual(base, self.git(self.project, "rev-parse", recovery + "^").strip())
        self.assertEqual((tip, ""), (self.state()[0].strip(), self.state()[1]))
        self.assertEqual("follow-up\n", (self.project / "README.md").read_text())
        self.assertEqual("", self.git(self.project, "stash", "list"))

    def test_mismatch_partial_stage_and_lock_preserve_checkout(self):
        self.duplicate_first_commit()
        index = self.project / ".git/index"
        path = self.project / "hello.sh"
        path.chmod(0o644)
        original = index.read_bytes()
        self.assert_refused("content or mode")
        self.assertEqual(0o644, path.stat().st_mode & 0o777)
        self.assertEqual(original, index.read_bytes())
        path.chmod(0o755)
        (self.project / "extra").write_text("owner\n")
        self.assert_refused("file set")
        self.assertEqual("owner\n", (self.project / "extra").read_text())
        (self.project / "extra").unlink()
        lock = index.with_suffix(".lock")
        lock.write_bytes(b"another process")
        self.assert_refused("index.lock")
        self.assertEqual(b"another process", lock.read_bytes())
        lock.unlink()
        self.git(self.project, "add", "README.md")
        original = index.read_bytes()
        self.assert_refused("staged changes")
        self.assertEqual(original, index.read_bytes())

    def test_ref_failure_restores_original_files_and_index(self):
        from agent_integrate_ff import prepared_ref

        _, first, _ = self.duplicate_first_commit()
        index = self.project / ".git/index"
        original = index.read_bytes()

        @contextmanager
        def fail_commit(*args):
            with prepared_ref(*args):
                def reject():
                    self.assertEqual("follow-up\n", (self.project / "README.md").read_text())
                    raise ValueError("ref transaction failed")
                yield reject

        with patch("agent_integrate_ff.prepared_ref", fail_commit):
            self.assert_refused("original checkout verified", "--keep-worktree")
        self.assertEqual("first\n", (self.project / "README.md").read_text())
        self.assertEqual("0\n", (self.project / "file-0").read_text())
        self.assertFalse((self.project / "follow-up.txt").exists())
        self.assertEqual(original, index.read_bytes())
        self.assertEqual(first, self.git(self.project, "for-each-ref", "--format=%(objectname)",
                                        "refs/moru/integration-recovery").strip())

    def test_edit_during_ref_prepare_is_preserved_and_refused(self):
        from agent_integrate_ff import prepared_ref

        self.duplicate_first_commit()
        index = self.project / ".git/index"
        original = index.read_bytes()

        @contextmanager
        def edit_after_proof(*args):
            with prepared_ref(*args) as commit:
                (self.project / "README.md").write_text("new owner edit\n")
                yield commit

        with patch("agent_integrate_ff.prepared_ref", edit_after_proof):
            self.assert_refused("content or mode")
        self.assertEqual("new owner edit\n", (self.project / "README.md").read_text())
        self.assertEqual(original, index.read_bytes())

    def test_ignored_file_collision_is_preserved(self):
        self.duplicate_first_commit()
        (self.work / "private.tmp").write_text("reviewed\n")
        self.git(self.work, "add", "private.tmp")
        self.git(self.work, "commit", "-qm", "add another file")
        (self.project / ".git/info/exclude").write_text(".moru/\nprivate.tmp\n")
        path = self.project / "private.tmp"
        path.write_text("owner\n")
        self.assert_refused("must be absent")
        self.assertEqual("owner\n", path.read_text())


if __name__ == "__main__":
    unittest.main()
