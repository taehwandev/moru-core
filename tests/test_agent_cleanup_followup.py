"""An approved cleanup keeps its exact grant across its own follow-up, in synthetic repositories only."""
import json
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import agent_sub_run_preflight as preflight
import test_agent_approved_recovery as base

REQ, FOLLOW, RUN = "subreq-first", "subreq-follow", "hqrun-first"


class _Followup(base._Repository):
    def enter(self, effect):
        self.requests = self.repo / ".moru/hq/sub-requests"
        self.requests.mkdir(parents=True)
        self.actor = self.repo / ".moru/worktrees" / f"hq-{REQ}"
        self.git("worktree", "add", str(self.actor))

    def start(self, **extra):
        self.run_info = preflight.prepare_sub_run_preflight(
            requesting_project=self.repo, target_repo=self.repo, work_dir=self.actor, rules=ROOT,
            runtime="claude", prompt="Clean the approved target", req_id=REQ, session_id="cleanup-session",
            **{"requested_effect": "destructive", "approved_effect": "destructive", **extra})
        return self.run_info

    def queue(self, status=None, **request):
        run = self.repo / ".moru/hq/runs" / RUN
        run.mkdir(parents=True, exist_ok=True)
        (run / "status.json").write_text(json.dumps({
            "runId": RUN, "origin": "lead_sub", "hqTaskId": REQ, "workDir": str(self.actor),
            "targetRepo": str(self.repo), "coreRunId": self.first["coreRunId"], **(status or {})}))
        (self.requests / f"{FOLLOW}.json").write_text(json.dumps({
            "reqId": FOLLOW, "previousRunId": RUN, "requestedEffect": "destructive",
            "approvedEffect": "destructive", **request}))

    def followup(self, status=None, **request):
        self.queue(status, **request)
        return self.start()


class DiscardFollowupTests(_Followup):
    def setUp(self):
        super().setUp()
        account = patch("agent_linked_checkout.authenticated_owner", return_value="owner")
        account.start()
        self.addCleanup(account.stop)
        self.git("branch", "-m", "owner/fix/other", cwd=self.other)
        (self.other / "unsaved").write_text("only here\n")
        original = self.requests / f"{REQ}.json"
        original.write_text(json.dumps({"reqId": REQ, "approvedDiscard": [str(self.other)]}))
        self.first = self.start()
        original.rename(self.requests / f"{REQ}.processed.json")
        self.remove = f"git -C {self.repo} worktree remove --force {self.other}"

    def test_followup_keeps_the_same_target_and_tip(self):
        second = self.followup()
        self.assertNotEqual(self.first["coreRunId"], second["coreRunId"])
        self.assertEqual(self.first["approvedDiscardWorktrees"], second["approvedDiscardWorktrees"])
        self.assertEqual("allow", self.decision(self.remove))
        self.not_admitted(f"git -C {self.repo} worktree remove --force {self.actor}")

    def test_a_temporary_lock_is_rechecked_rather_than_losing_the_grant(self):
        self.git("worktree", "lock", str(self.other))
        self.followup()
        self.not_admitted(self.remove)
        self.git("worktree", "unlock", str(self.other))
        self.assertEqual("allow", self.decision(self.remove))

    def test_removed_worktree_leaves_its_integrated_branch_removable(self):
        subprocess.run(shlex.split(self.remove), check=True, capture_output=True)
        self.followup()
        self.assertEqual("allow", self.decision(f"git -C {self.repo} branch -d owner/fix/other"))

    def test_moved_tip_is_not_carried(self):
        self.git("commit", "--allow-empty", "-m", "more", cwd=self.other)
        self.assertNotIn("approvedDiscardWorktrees", self.followup())
        self.not_admitted(self.remove)

    def test_a_checkout_recreated_at_the_path_is_not_carried(self):
        subprocess.run(shlex.split(self.remove), check=True, capture_output=True)
        self.git("worktree", "add", str(self.other), "owner/fix/other")
        self.assertNotIn("approvedDiscardWorktrees", self.followup())

    def test_unmatched_followups_get_nothing(self):
        cases = (
            ({}, {"requestedEffect": "local_write", "approvedEffect": "local_write"}),
            ({}, {"targetRepo": str(self.actor)}),
            ({}, {"previousRunId": "hqrun-absent"}),
            ({"continuedBy": "hqrun-later"}, {}),
            ({"workDir": str(self.other)}, {}),
            ({"hqTaskId": "subreq-else"}, {}),
            ({"coreRunId": "absent"}, {}),
        )
        for status, request in cases:
            with self.subTest(status=status, request=request):
                self.assertNotIn("approvedDiscardWorktrees", self.followup(status, **request))

    def test_a_settled_followup_request_is_not_reused(self):
        self.queue()
        (self.requests / f"{FOLLOW}.processed.json").write_text("{}")
        self.assertNotIn("approvedDiscardWorktrees", self.start())

    def test_a_run_without_destructive_approval_is_not_widened(self):
        self.queue()
        second = self.start(requested_effect="local_write", approved_effect="local_write")
        self.assertNotIn("approvedDiscardWorktrees", second)

    def test_a_marker_widened_past_the_first_request_is_not_carried(self):
        extra = self.repo / ".moru/worktrees/extra"
        self.git("worktree", "add", str(extra))
        marker = Path(self.first["evidencePath"]).with_name("sub-run-binding.json")
        binding = json.loads(marker.read_text())
        binding["approvedDiscardWorktrees"][str(extra)] = {"branch": "extra", "head": self.git("rev-parse", "HEAD").strip()}
        marker.write_text(json.dumps(binding))
        self.assertEqual([str(self.other)], list(self.followup()["approvedDiscardWorktrees"]))

    def test_a_hardlinked_marker_is_refused(self):
        marker = Path(self.first["evidencePath"]).with_name("sub-run-binding.json")
        os.link(marker, marker.with_name("copy"))
        self.assertNotIn("approvedDiscardWorktrees", self.followup())


class PathFollowupTests(_Followup):
    def setUp(self):
        super().setUp()
        self.cache = self.other / ".moru/unity-installers"
        self.cache.mkdir(parents=True)
        (self.cache / "download").write_text("cache\n")
        self.first = self.start(approved_path=str(self.cache))
        self.remove = f"rm -r -- {self.cache}"
        self.record({"approvedPath": str(self.cache)})

    def record(self, fields):
        (self.requests / f"{REQ}.processed.json").write_text(json.dumps({"reqId": REQ, **fields}))

    def test_a_target_the_first_request_did_not_name_is_not_carried(self):
        self.record({"approvedPath": str(self.other / "else")})
        self.assertNotIn("approvedPath", self.followup())

    def test_followup_rechecks_and_removes_a_regenerated_cache(self):
        (self.cache / "download").unlink()
        self.cache.rmdir()
        self.cache.mkdir()
        (self.cache / "download").write_text("again\n")
        self.assertEqual(str(self.cache), self.followup()["approvedPath"])
        self.assertEqual("allow", self.decision(self.remove))
        self.not_admitted(f"rm -r -- {self.other}")

    def test_a_cache_inside_a_replaced_checkout_is_not_carried(self):
        (self.cache / "download").unlink()
        self.cache.rmdir()
        self.git("worktree", "remove", "--force", str(self.other))
        self.git("worktree", "add", str(self.other), "other")
        self.cache.mkdir(parents=True)
        (self.cache / "download").write_text("newer\n")
        self.assertNotIn("approvedPath", self.followup())
        self.not_admitted(self.remove)

    def test_hardlinked_content_stays_refused(self):
        os.link(self.cache / "download", self.other / "kept")
        self.followup()
        self.not_admitted(self.remove)

    def test_an_absent_target_is_not_carried(self):
        (self.cache / "download").unlink()
        self.cache.rmdir()
        self.assertNotIn("approvedPath", self.followup())


if __name__ == "__main__":
    unittest.main()
