"""Sub-run lifecycle states that used to lock land, retire, follow-up or inbox close, each with its refusal control."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub  # noqa: E402
import test_agent_sub_run as base  # noqa: E402
from agent_repository_checkouts import checkout_removal_hazard, hq_checkout_removal_hazard  # noqa: E402


class SubRunDeadlockTests(unittest.TestCase):
    setUp = base.SubRunTests.setUp
    git = base.SubRunTests.git
    finished_worktree_run = base.SubRunTests.finished_worktree_run
    retire_setup = base.SubRunTests.retire_setup
    write_json = base.SubRunTests.write_json
    inbox_item = base.SubRunTests.inbox_item
    _finished_sub_run = base.SubRunTests._finished_sub_run

    def followed_up(self, **receipt):
        """hqrun-9 continued by hqrun-10, whose receipt sorts before the one that created the checkout."""
        record = json.loads((self.hq / "sub-requests/subreq-9.processed.json").read_text())
        self.write_json("sub-requests/subreq-0.processed.json",
                        {**record, "reqId": "subreq-0", "runId": "hqrun-10", "previousRunId": "hqrun-9", **receipt})
        self.write_json("runs/hqrun-9/status.json", {"runId": "hqrun-9", "state": "done", "continuedBy": "hqrun-10"})
        self.write_json("runs/hqrun-10/status.json", {"runId": "hqrun-10", "state": "done", "previousRunId": "hqrun-9"})

    def test_land_and_retire_pick_the_checkouts_own_receipt_from_either_end_of_a_followup_chain(self):
        for action, run in (("land", "hqrun-10"), ("land", "hqrun-9"), ("retire", "hqrun-10"), ("retire", "hqrun-9")):
            with self.subTest(action=action, run=run):
                self.setUp()
                branch = "tester/feat/hq-subreq-9"
                if action == "land":
                    work = self.finished_worktree_run(branch=branch)
                    (self.project / ".git/info/exclude").write_text(".moru/\n")
                    self.followed_up()
                    result = sub.land_run(self.project, run)
                    self.assertTrue(result["landed"], result)
                else:
                    work = self.retire_setup(branch=branch)
                    self.followed_up()
                    result = sub.retire_finished_checkout(self.project, run)
                self.assertTrue(result["worktreeRemoved"], result)
                self.assertFalse(work.exists())

    def test_a_followup_receipt_naming_another_checkout_is_still_refused(self):
        work = self.retire_setup(branch="tester/feat/hq-subreq-9")
        other = work.with_name("hq-subreq-8")
        self.git(self.project, "worktree", "add", "-qb", "tester/feat/hq-subreq-8", str(other), "HEAD")
        for forged in ({"workDir": str(other), "branch": "tester/feat/hq-subreq-8"},
                       {"workDir": str(self.hq / "worktrees/hq-subreq-9")},
                       {"targetRepo": str(self.hq), "workDir": str(self.hq / ".moru/worktrees/hq-subreq-0")}):
            with self.subTest(forged=sorted(forged)):
                self.followed_up(**forged)
                for run in ("hqrun-9", "hqrun-10"):
                    with self.assertRaisesRegex(ValueError, "no worktree to land"):
                        sub.land_run(self.project, run)
                    self.assertFalse(sub.retire_finished_checkout(self.project, run)["worktreeRemoved"])
                self.assertTrue(work.is_dir())
                self.assertTrue(other.is_dir())

    def paused_continuation(self, work):
        identity = {"workDir": str(work), "targetRepo": str(self.project), "inboxId": "leadreq-h"}
        branch = "hq/subreq-9"
        root = {**identity, "hqTaskId": "subreq-9", "runId": "hqrun-9", "state": "paused",
                "continuedBy": "hqrun-10", "finishedAt": "2026-01-01T01:00:00Z", "pid": 100}
        middle = {**root, "runId": "hqrun-10", "state": "done", "previousRunId": "hqrun-9",
                  "startedAt": "2026-01-01T02:00:00Z", "finishedAt": "2026-01-01T03:00:00Z",
                  "continuedBy": "hqrun-11", "closeout": "not_finished"}
        end = {**middle, "runId": "hqrun-11", "previousRunId": "hqrun-10", "continuedBy": None,
               "startedAt": "2026-01-01T04:00:00Z", "finishedAt": "2026-01-01T05:00:00Z",
               "closeout": "finished", "coreFinish": {"verified": True}}
        for row in (root, middle, end):
            num = row["runId"].rsplit("-", 1)[1]
            self.write_json(f"sub-requests/subreq-{num}.processed.json", {
                **identity, "reqId": f"subreq-{num}", "runId": row["runId"], "branch": branch,
                "previousRunId": row.get("previousRunId"),
            })
            self.write_json(f"runs/{row['runId']}/status.json", row)
        return root, middle, end

    def test_retire_inspection_accepts_a_verified_continuation_without_rewriting_history(self):
        work = self.retire_setup()
        self.paused_continuation(work)
        receipt_path = "sub-requests/subreq-9.processed.json"
        receipt = json.loads((self.hq / receipt_path).read_text())
        del receipt["targetRepo"]
        self.write_json(receipt_path, {**receipt, "requestingProject": str(self.project)})
        records = list((self.hq / "runs").glob("*/status.json")) + list((self.hq / "sub-requests").glob("*.json"))
        before = {path: path.read_bytes() for path in records}
        with patch("agent_repository_checkouts.os.kill", side_effect=ProcessLookupError):
            self.assertEqual("", hq_checkout_removal_hazard(work))
            for run_id in ("hqrun-9", "hqrun-11"):
                result = sub.retire_finished_checkout(self.project, run_id, inspect_only=True)
                self.assertEqual("retirement deferred", result["kept"])
                self.assertFalse(result["worktreeRemoved"])
        self.assertEqual(before, {path: path.read_bytes() for path in records})
        self.assertTrue(work.is_dir())

    def test_verified_continuation_is_proven_for_a_sibling_checkout(self):
        inside = self.retire_setup()
        elsewhere = tempfile.TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        work = Path(elsewhere.name).resolve() / inside.name
        self.git(self.project, "worktree", "move", str(inside), str(work))
        self.paused_continuation(work)
        with patch("agent_repository_checkouts.os.kill", side_effect=ProcessLookupError):
            self.assertEqual("", hq_checkout_removal_hazard(work))
            end = json.loads((self.hq / "runs/hqrun-11/status.json").read_text())
            self.write_json("runs/hqrun-11/status.json", {**end, "closeout": "not_finished"})
            self.assertEqual("it holds an unsettled HQ run", hq_checkout_removal_hazard(work))

    def test_unproven_paused_continuation_keeps_the_checkout(self):
        work = self.retire_setup()
        end_path = "runs/hqrun-11/status.json"
        receipt_path = "sub-requests/subreq-11.processed.json"
        cases = (
            (end_path, {"state": "running"}), (end_path, {"state": "new_unknown_state"}),
            (end_path, {"state": "failed"}), (end_path, {"closeout": "not_finished"}),
            (end_path, {"coreFinish": {"verified": False}}), (end_path, {"continuedBy": "hqrun-9"}),
            (end_path, {"continuedBy": "missing"}), (end_path, {"runId": "mismatched"}),
            (end_path, {"previousRunId": "unrelated"}), (end_path, {"inboxId": "leadreq-other"}),
            (end_path, {"startedAt": "2026-01-01T01:00:00Z"}),
            (end_path, {"workDir": str(work.with_name("other"))}), (end_path, None),
            (receipt_path, {"workDir": str(work.with_name("other"))}),
            (receipt_path, {"targetRepo": None}),
            (receipt_path, {"targetRepo": str(self.project / "other"), "requestingProject": str(self.project)}),
            (receipt_path, {"requestingProject": str(self.project / "other")}), (receipt_path, None),
        )
        for relative, change in cases:
            with self.subTest(record=relative, change=change):
                self.paused_continuation(work)
                path = self.hq / relative
                if change is None:
                    path.unlink()
                else:
                    self.write_json(relative, {**json.loads(path.read_text()), **change})
                with patch("agent_repository_checkouts.os.kill", side_effect=ProcessLookupError):
                    self.assertEqual("it holds an unsettled HQ run", hq_checkout_removal_hazard(work))
                    self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9",
                                                                  inspect_only=True)["worktreeRemoved"])

    def test_competing_accepted_followup_keeps_the_checkout(self):
        work = self.retire_setup()
        self.paused_continuation(work)
        receipt = json.loads((self.hq / "sub-requests/subreq-11.processed.json").read_text())
        self.write_json("sub-requests/subreq-12.processed.json",
                        {**receipt, "reqId": "subreq-12", "runId": "hqrun-12"})
        with patch("agent_repository_checkouts.os.kill", side_effect=ProcessLookupError):
            self.assertEqual("it holds an unsettled HQ run", hq_checkout_removal_hazard(work))

    def test_verified_paused_continuation_preserves_other_checkout_hazards(self):
        work = self.retire_setup()
        self.paused_continuation(work)
        with patch("agent_repository_checkouts.os.kill", return_value=None):
            self.assertIn("live process", hq_checkout_removal_hazard(work))
        with patch("agent_repository_checkouts.os.kill", side_effect=ProcessLookupError):
            (work / "scratch.txt").write_text("in progress")
            self.assertIn("uncommitted or untracked changes", checkout_removal_hazard(work))
            self.git(work, "add", "scratch.txt")
            self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker")
            result = sub.retire_finished_checkout(self.project, "hqrun-11", inspect_only=True)
            self.assertEqual(sub.UNMERGED_CHECKOUT, result["kept"])
            self.git(self.project, "merge", "--ff-only", "hq/subreq-9")
            (work / ".moru/run-registry.json").write_text('{"runs": [{"state": "running"}]}')
            result = sub.retire_finished_checkout(self.project, "hqrun-11", inspect_only=True)
            self.assertIn("unsettled Moru run (running)", result["kept"])

    def test_an_earlier_run_that_does_not_link_forward_is_not_part_of_the_chain(self):
        self.retire_setup()
        self.followed_up()
        self.assertEqual(["hqrun-9", "hqrun-10"], sub._run_lineage(self.project, "hqrun-10"))
        self.write_json("runs/hqrun-9/status.json", {"runId": "hqrun-9", "state": "done"})
        self.assertEqual(["hqrun-10"], sub._run_lineage(self.project, "hqrun-10"))

    def deferred_land(self):
        work = self.finished_worktree_run(branch="tester/feat/hq-subreq-9")
        (self.project / ".git/info/exclude").write_text(".moru/\n")
        registry = work / ".moru/run-registry.json"
        registry.write_text(json.dumps({"runs": [{"state": "running"}]}))
        self.assertFalse(sub.land_run(self.project, "hqrun-9")["worktreeRemoved"])
        registry.write_text(json.dumps({"runs": [{"state": "completed"}]}))
        self.assertTrue(self.git(work, "status", "--porcelain"), "land leaves the changes staged")
        return work

    def publish(self):
        self.git(self.project, "add", "README.md", "hello.sh")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "landed")

    def test_retire_after_a_deferred_land_waits_for_the_content_to_be_on_the_default_branch(self):
        work = self.deferred_land()
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "uncommitted")
        self.publish()
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", "tester/feat/hq-subreq-9"))

    def test_retire_after_a_deferred_land_keeps_any_change_the_default_branch_lacks(self):
        for case in ("edited", "untracked", "ignored", "hidden"):
            with self.subTest(case=case):
                self.setUp()
                work = self.deferred_land()
                self.publish()
                if case == "edited":
                    (work / "hello.sh").write_text("echo newer\n")
                elif case == "untracked":
                    (work / "notes.txt").write_text("keep\n")
                elif case == "ignored":
                    with (self.project / ".git/info/exclude").open("a") as exclude:
                        exclude.write("secret.local\n")
                    (work / "secret.local").write_text("keep\n")
                else:
                    self.git(work, "update-index", "--assume-unchanged", "README.md")
                result = sub.retire_finished_checkout(self.project, "hqrun-9")
                self.assertFalse(result["worktreeRemoved"], result)
                self.assertTrue((work / "hello.sh").is_file())
                self.assertTrue(self.git(self.project, "branch", "--list", "tester/feat/hq-subreq-9"))

    def test_retire_after_a_deferred_land_accepts_a_published_rename(self):
        work = self.deferred_land()
        self.git(work, "mv", "README.md", "GUIDE.md")
        (self.project / "README.md").rename(self.project / "GUIDE.md")
        self.git(self.project, "add", "-A", "README.md", "GUIDE.md", "hello.sh")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "landed")
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertFalse(work.exists())

    def chain(self, length):
        self._finished_sub_run(work_dir=None)
        previous = "hqrun-a"
        for number in range(1, length):
            run = f"hqrun-a{number}"
            self.write_json(f"sub-requests/subreq-n{number}.processed.json",
                            {"reqId": f"subreq-n{number}", "runId": run, "previousRunId": previous,
                             "inboxId": "leadreq-h"})
            status = json.loads((self.hq / f"runs/{previous}/status.json").read_text())
            self.write_json(f"runs/{previous}/status.json", {**status, "continuedBy": run})
            self.write_json(f"runs/{run}/status.json", {**status, "runId": run, "previousRunId": previous})
            previous = run
        return previous

    def test_a_followup_past_the_chain_limit_is_refused_and_writes_nothing(self):
        self.inbox_item()
        last = self.chain(sub.MAX_CHAIN)
        folder = self.hq / "sub-requests"
        before = sorted(path.name for path in folder.iterdir())
        for run in ("hqrun-a", last):
            with self.assertRaisesRegex(ValueError, "already has 20 runs"):
                sub.request_followup(self.project, run, "x", wait_seconds=0)
        self.assertEqual(before, sorted(path.name for path in folder.iterdir()))

    def test_the_last_followup_inside_the_chain_limit_is_accepted(self):
        self.inbox_item()
        last = self.chain(sub.MAX_CHAIN - 1)
        self.assertEqual("pending", sub.request_followup(self.project, last, "x", wait_seconds=0)["state"])

    def test_an_over_long_chain_closes_only_as_failed(self):
        inbox = self.inbox_item()
        self.chain(sub.MAX_CHAIN + 1)
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            sub.mark_inbox_done(self.project, "leadreq-h", summary="끝", accept_unfinished="x")
        self.assertFalse((inbox / "leadreq-h.done.json").exists())
        sub.mark_inbox_done(self.project, "leadreq-h", summary="체인 한도 초과", state="failed")
        record = json.loads((inbox / "leadreq-h.done.json").read_text())
        self.assertEqual("failed", record["state"])
        self.assertIn("could not be verified", record["unverifiedChain"])

    def state_of(self, run="hqrun-a"):
        return json.loads((self.hq / f"runs/{run}/status.json").read_text())["state"]

    def test_a_followup_answers_a_run_that_stopped_for_a_decision(self):
        self.inbox_item()
        self._finished_sub_run(state="decision_needed")
        self.assertEqual("pending", sub.request_followup(self.project, "hqrun-a", "A안", wait_seconds=0)["state"])
        self.assertEqual("stopped", self.state_of())

    def test_a_refused_followup_leaves_the_decision_open(self):
        self.inbox_item()
        for case in ({"session": None}, {"origin": "hq"}):
            with self.subTest(case=case):
                self._finished_sub_run(state="decision_needed", **case)
                with self.assertRaises(ValueError):
                    sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=0)
                self.assertEqual("decision_needed", self.state_of())
        self._finished_sub_run(state="decision_needed")
        with self.assertRaises(ValueError):
            sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=0, requested_effect="external_write")
        self.assertEqual("decision_needed", self.state_of())

    def test_stopping_a_decision_run_lets_its_checkout_be_retired_and_only_its_owner_may(self):
        work = self.retire_setup(state="decision_needed", branch="tester/feat/hq-subreq-9")
        self.write_json("runs/hqrun-9/status.json",
                        {"runId": "hqrun-9", "state": "decision_needed", "parentSessionId": "LEAD-1"})
        self.assertIn("decision_needed", sub.retire_finished_checkout(self.project, "hqrun-9")["kept"])
        with patch.dict(os.environ, {"MORU_SESSION_ID": "OTHER"}), self.assertRaises(ValueError):
            sub.stop_run(self.project, "hqrun-9")
        self.assertEqual("decision_needed", self.state_of("hqrun-9"))
        with patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD-1"}):
            sub.stop_run(self.project, "hqrun-9")
        with redirect_stderr(io.StringIO()):
            result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertFalse(work.exists())


if __name__ == "__main__":
    unittest.main()
