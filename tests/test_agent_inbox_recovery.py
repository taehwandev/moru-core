"""Unverified runs stay recoverable and never close as delivered. Synthetic HQ records only."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub
from agent_live_verification import LiveVerification
import test_agent_inbox_completion as base


class InboxRecoveryTests(unittest.TestCase):
    setUp = base.InboxCompletionTests.setUp
    worker = base.InboxCompletionTests.worker
    update = base.InboxCompletionTests.update
    cli = base.InboxCompletionTests.cli
    confirm = base.InboxCompletionTests.confirm
    auto = base.InboxCompletionTests.auto
    held = base.InboxCompletionTests.held

    def unverified(self, **fields):
        self.update(self.first[0], isolation="worktree")
        self.update(self.first[1], closeout="not_finished", coreFinish={"verified": False}, **fields)

    def followup(self, state, closeout=None):
        _, status, _ = self.worker("b", state, previousRunId="hqrun-a")
        if closeout:
            self.update(status, closeout=closeout)
        self.update(self.folder / "subreq-b.processed.json", isolation="worktree")
        self.update(self.first[1], continuedBy="hqrun-b")

    def close(self, **options):
        return sub.mark_inbox_done(self.project, self.item, summary="s", **options)

    def test_failed_or_stopped_followup_keeps_the_earlier_run_unverified(self):
        self.unverified()
        for state in ("failed", "stopped", "superseded"):
            self.followup(state)
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, r"hqrun-a \(not verified"):
                self.close()

    def test_verified_followup_resolves_only_its_own_chain(self):
        self.unverified()
        self.followup("done", "finished")
        self.assertIsNone(sub._held_closeout(self.project, ["hqrun-a", "hqrun-b"]))
        _, other, _ = self.worker("c")
        self.update(self.folder / "subreq-c.processed.json", isolation="worktree")
        self.update(other, closeout="unverified")
        with self.assertRaisesRegex(ValueError, r"hqrun-c \(unverified\)") as refused:
            self.close()
        self.assertNotIn("hqrun-a", str(refused.exception))

    def test_explicit_unverified_record_outweighs_its_closeout(self):
        self.update(self.first[0], isolation="worktree")
        for closeout in ("finished", None):
            for finish in ({"verified": False}, {"verified": True, "finishStatus": "blocked"},
                           {"finishStatus": "blocked"}):
                self.update(self.first[1], closeout=closeout, coreFinish=finish)
                with self.subTest(closeout=closeout, finish=finish):
                    self.assertIn("still open", sub._recovery_hold(self.project, ["hqrun-a"], self.item))
                    with self.assertRaisesRegex(ValueError, r"hqrun-a \(core finish"):
                        self.close()

    def test_legacy_and_completed_records_are_not_held(self):
        self.update(self.first[0], isolation="worktree")
        for closeout, finish in ((None, None), ("finished", None), (None, {"verified": True}),
                                 ("finished", {"verified": True, "finishStatus": "completed"})):
            self.update(self.first[1], closeout=closeout, coreFinish=finish)
            with self.subTest(closeout=closeout, finish=finish):
                self.assertIsNone(sub._unverified_closeout(sub._read(self.first[1])))
                self.assertIsNone(sub._held_closeout(self.project, ["hqrun-a"]))

    def test_only_a_verified_finished_successor_releases_the_hold(self):
        self.unverified()
        self.followup("done", "finished")
        status = self.hq / "runs/hqrun-b/status.json"
        for closeout, finish in ((None, {"verified": True}), ("finished", None), (None, None),
                                 ("finished", {"verified": False}),
                                 ("finished", {"verified": True, "finishStatus": "blocked"})):
            self.update(status, closeout=closeout, coreFinish=finish)
            with self.subTest(closeout=closeout, finish=finish):
                self.assertIsNotNone(sub._held_closeout(self.project, ["hqrun-a", "hqrun-b"]))
                with self.assertRaisesRegex(ValueError, "have not delivered"):
                    self.close()
        self.update(status, closeout="finished", coreFinish={"verified": True, "finishStatus": "completed"})
        self.assertIsNone(sub._held_closeout(self.project, ["hqrun-a", "hqrun-b"]))
        self.assertTrue(self.close()["done"])

    def test_checkout_of_an_unverified_run_stays_until_the_request_closes(self):
        self.unverified()
        hold = sub._recovery_hold(self.project, ["hqrun-a"], self.item)
        self.assertIn("still open", hold)
        self.assertIsNone(sub._recovery_hold(self.project, ["hqrun-a"], None))
        work = self.project / ".moru/worktrees/hq-subreq-a"
        work.mkdir(parents=True)
        self.update(self.first[0], workDir=str(work), branch="b")
        with patch.object(sub, "_hq_checkout_matches", return_value=True), \
                patch.object(sub, "_git", side_effect=AssertionError("checkout touched")):
            result = sub.retire_finished_checkout(self.project, "hqrun-a")
        self.assertEqual((False, hold), (result["worktreeRemoved"], result["kept"]))
        sub._write_atomic(self.done, {"id": self.item, "state": "failed"})
        self.assertIsNone(sub._recovery_hold(self.project, ["hqrun-a"], self.item))

    def test_real_worktree_survives_cleanup_until_the_request_closes(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.project), "-c", "user.email=t@e", "-c", "user.name=t", *args],
                           check=True, capture_output=True)
        git("init", "-q", "-b", "main")
        git("commit", "-q", "--allow-empty", "-m", "base")
        work = self.project / ".moru/worktrees/hq-subreq-a"
        git("worktree", "add", "-q", "-b", "hq/subreq-a", str(work), "main")
        self.unverified(workDir=str(work))
        self.update(self.first[0], workDir=str(work), branch="hq/subreq-a")
        kept = sub.retire_finished_checkout(self.project, "hqrun-a")
        self.assertIn("still open", kept["kept"])
        self.assertTrue(work.is_dir())
        self.close(state="failed")
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-a")["worktreeRemoved"])

    def test_retired_unverified_run_is_not_queued_for_a_followup(self):
        gone = str(self.project / ".moru/worktrees/hq-subreq-a")
        self.unverified(checkoutRetirement={"worktreeRemoved": True}, workDir=gone, sessionId="session-a")
        self.update(self.first[0], workDir=gone)
        before = sorted(self.folder.iterdir())
        with self.assertRaisesRegex(ValueError, "nothing was queued"):
            sub.request_followup(self.project, "hqrun-a", "go on", environ={}, wait_seconds=0)
        self.assertEqual(before, sorted(self.folder.iterdir()))

    def test_install_request_needs_an_observed_run(self):
        sub._write_atomic(self.inbox / f"{self.item}.json", {"id": self.item, "request": "앱 재설치해줘"})
        self.confirm("a")
        self.held()
        with self.assertRaisesRegex(ValueError, "Live verification pending"):
            self.close()

    def test_install_wording(self):
        for text in ("앱 재설치해줘", "[대표님 답]\n답: 푸시 후 재설치", "답: 테스트 수정 후 푸시·재설치",
                     "Install the app on the Mac"):
            self.assertTrue(LiveVerification.install_requested(text), text)
        for text in ("푸시한 뒤 재설치할까요?", "설치 스크립트를 고쳐줘", "설치해줘는 하지 마", "푸시·설치 금지", None):
            self.assertFalse(LiveVerification.install_requested(text), text)


if __name__ == "__main__":
    unittest.main()
