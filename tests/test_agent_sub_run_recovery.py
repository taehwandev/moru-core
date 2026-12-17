"""Model-free checks at the leader's recovery and HQ lifecycle boundaries."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_lead_handoff as handoff
import agent_sub_run as sub
import agent_sub_run_recovery as recovery


class RecoveryTests(unittest.TestCase):
    req_id = "subreq-fixture"
    run_id = "hqrun-fixture"
    inbox_id = "leadreq-fixture"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.hq = self.project / ".moru/hq"
        self.folder = self.hq / "sub-requests"
        self.pending = self.folder / f"{self.req_id}.json"
        self.claim = self.folder / f".{self.req_id}.claim"
        self.env = patch.dict(os.environ, {"MORU_SESSION_ID": "lead", "MORU_CONTROL_HOME": str(self.project / "home")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.write(self.hq / "owner.json", {"schema": 1, "kind": "leader", "state": "running", "sessionId": "lead"})
        self.write(self.hq / "lead-inbox" / f"{self.inbox_id}.json", {"id": self.inbox_id})
        self.request = {"schema": 1, "reqId": self.req_id, "inboxId": self.inbox_id,
                        "runtime": "claude", "prompt": "fixture", "isolation": "worktree",
                        "requestedAt": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()}
        self.write(self.pending, self.request)

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def unstick(self):
        with patch.object(recovery.Path, "cwd", return_value=self.project), \
             patch.object(recovery.shutil, "which", return_value="/fixture/moru-control"):
            return recovery.unstick_request(self.project, self.req_id)

    def test_only_the_running_leader_can_recover(self):
        with patch.dict(os.environ, {"MORU_SESSION_ID": "other"}), \
             patch.object(recovery.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "running HQ leader"):
                self.unstick()
        launch.assert_not_called()

    def test_recent_admission_waiting_and_claimed_requests_never_spawn(self):
        note = self.folder / f"{self.req_id}.waiting.json"
        with patch.object(recovery.subprocess, "Popen") as launch:
            for reason in ("slots_full", "codex_reserve", "unknown_reason"):
                self.write(note, {"reqId": self.req_id, "reason": reason})
                with self.assertRaisesRegex(ValueError, "not stalled"):
                    self.unstick()
            note.unlink()
            self.write(self.pending, {**self.request, "requestedAt": sub._now()})
            with self.assertRaisesRegex(ValueError, "not stalled"):
                self.unstick()
            self.write(self.pending, self.request)
            self.claim.touch()
            self.assertEqual("claimed", sub.request_status(self.project, self.req_id)["state"])
            with self.assertRaisesRegex(ValueError, "not stalled"):
                self.unstick()
        launch.assert_not_called()

    def test_recovery_receipt_is_observed_by_status_wait_inbox_and_retire(self):
        def git(cwd, *args):
            subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)

        git(self.project, "init", "-b", "main")
        self.project.joinpath(".gitignore").write_text(".moru/\n", encoding="utf-8")
        git(self.project, "add", ".gitignore")
        git(self.project, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-m", "fixture")
        work = self.hq.parent / "worktrees" / f"hq-{self.req_id}"
        branch = f"hq/{self.req_id}"
        git(self.project, "worktree", "add", "-b", branch, str(work))

        def host(argv, *, cwd, stdin, **kwargs):
            self.assertEqual(self.project, cwd)
            self.assertEqual(["hq-unstick", "--project", str(cwd), "--req-id", self.req_id], argv[-5:])
            self.assertTrue(kwargs["start_new_session"])
            self.assertEqual(json.load(stdin), json.loads(self.claim.read_text()))
            self.assertEqual(0o600, self.claim.stat().st_mode & 0o777)
            self.write(self.folder / f"{self.req_id}.processed.json",
                       {**self.request, "runId": self.run_id, "workDir": str(work), "branch": branch})
            self.pending.unlink()
            self.claim.unlink()
            self.write(self.hq / "runs" / self.run_id / "status.json",
                       {"runId": self.run_id, "state": "done", "runtime": "claude", "origin": "lead_sub"})
            return Mock(poll=Mock(return_value=0))

        with patch.object(recovery.subprocess, "Popen", side_effect=host) as launch:
            self.assertEqual(self.run_id, self.unstick()["runId"])
            with self.assertRaisesRegex(ValueError, "not stalled"):
                self.unstick()
        launch.assert_called_once()
        self.assertEqual("done", sub.request_status(self.project, self.req_id)["state"])
        self.assertTrue(handoff.wait_for(self.project, self.inbox_id, timeout=0)["finished"])
        closed = sub.mark_inbox_done(self.project, self.inbox_id, summary="verified")
        self.assertTrue(closed["done"])
        self.assertTrue(closed["checkouts"][0]["worktreeRemoved"], closed)
        self.assertFalse(work.exists())
