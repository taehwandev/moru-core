"""Model-free checks at the leader's recovery and HQ lifecycle boundaries."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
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
                        "requestedAt": sub._now()}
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

    def test_admission_waiting_and_claimed_requests_never_spawn(self):
        note = self.folder / f"{self.req_id}.waiting.json"
        with patch.object(recovery.subprocess, "Popen") as launch:
            for reason in ("slots_full", "codex_reserve", "admission_deferred", "unknown_reason"):
                self.write(note, {"reqId": self.req_id, "reason": reason})
                with self.assertRaisesRegex(ValueError, rf"not stalled \({reason}\)"):
                    self.unstick()
            note.unlink()
            self.claim.touch()
            self.assertEqual("claimed", sub.request_status(self.project, self.req_id)["state"])
            with self.assertRaisesRegex(ValueError, "not stalled"):
                self.unstick()
        launch.assert_not_called()

    def test_concurrent_recovery_of_the_same_fresh_madang_wait_launches_once(self):
        self.write(self.folder / f"{self.req_id}.waiting.json", {"reqId": self.req_id, "reason": "madang_pending"})
        both_checked = Barrier(2, timeout=5)
        read_status = sub._queued_status

        def queued_status(folder, req_id):
            status = read_status(folder, req_id)
            both_checked.wait()
            return status

        def host(*args, **kwargs):
            self.write(self.folder / f"{self.req_id}.processed.json", {"runId": self.run_id})
            return Mock(poll=Mock(return_value=0))

        with patch.object(sub, "_queued_status", side_effect=queued_status), \
             patch.object(recovery.Path, "cwd", return_value=self.project), \
             patch.object(recovery.shutil, "which", return_value="/fixture/moru-control"), \
             patch.object(recovery.subprocess, "Popen", side_effect=host) as launch, \
             ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(recovery.unstick_request, self.project, self.req_id) for _ in range(2)]
            accepted = []
            rejected = []
            for attempt in attempts:
                try:
                    accepted.append(attempt.result()["runId"])
                except ValueError as error:
                    rejected.append(str(error))
        self.assertEqual([self.run_id], accepted)
        self.assertEqual(1, len(rejected))
        self.assertRegex(rejected[0], r"already claimed|no longer stalled")
        launch.assert_called_once()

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

        with patch.object(recovery.subprocess, "Popen", side_effect=host) as launch, \
                patch.dict(os.environ, {"MORU_HQ_SUB_RUN_STALL_MINUTES": "3"}):
            # The dispatcher has a grace period to pick up a fresh request.
            with self.assertRaisesRegex(ValueError, "not stalled .*queued"):
                self.unstick()
            launch.assert_not_called()
            self.write(self.project / "home/hq-dispatch.heartbeat.json", {"at": "2000-01-01T00:00:00Z"})
            self.assertEqual("dispatcher_unresponsive", sub.request_status(self.project, self.req_id)["reason"])
            self.assertEqual(self.run_id, self.unstick()["runId"])
            with self.assertRaisesRegex(ValueError, "not stalled"):
                self.unstick()
        launch.assert_called_once()
        self.assertEqual("done", sub.request_status(self.project, self.req_id)["state"])
        self.assertTrue(handoff.wait_for(self.project, self.inbox_id, timeout=0)["finished"])
        closed = sub.mark_inbox_done(self.project, self.inbox_id, summary="verified")
        self.assertTrue(closed["done"])
        self.assertEqual("pending retirement", closed["checkouts"][0]["retirementState"], closed)
        self.assertTrue(work.is_dir())
        self.assertTrue(sub.retire_finished_checkout(self.project, self.run_id)["worktreeRemoved"])
        self.assertFalse(work.exists())


class GroupRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.lead, self.member = home / "lead", home / "member"
        for repo in self.lead, self.member:
            (repo / ".git").mkdir(parents=True)
        self.owner = self.lead / ".moru/hq/owner.json"
        self.write(self.owner, dict(schema=1, kind="leader", state="running", sessionId="current"))
        self.registry = home / ".moru/projects.json"
        self.group = dict(id="team", lead_role="web", members=[
            dict(role="web", root=str(self.lead)), dict(role="app", root=str(self.member))])
        self.write(self.registry, dict(workspace_groups=[self.group]))
        self.run = "hqrun-8987d00a"
        self.path = self.member / ".moru/hq/runs" / self.run / "status.json"
        self.at = "2026-01-01T00:00:00.000Z"
        self.status = dict(schema=1, runId=self.run, state="running", origin="lead_sub", host="headless",
                           cwd=str(self.member), pid=1375, ownerPid=42, startedAt=self.at, updatedAt=self.at,
                           sessionId="historical", parentSessionId="previous")
        self.write(self.path, self.status)
        self.later = Mock(returncode=0, stdout="Sun Feb  1 00:00:00 2026")
        self.same = Mock(returncode=0, stdout="Thu Jan  1 00:00:00 2026")
        for ctx in (patch("pwd.getpwuid", return_value=Mock(pw_dir=str(home))),
                    patch.dict(os.environ, MORU_SESSION_ID="current"), patch.object(Path, "cwd", return_value=self.lead),
                    patch("os.kill", side_effect=AssertionError), patch("os.killpg", side_effect=AssertionError),
                    patch("os.getpgid", return_value=1)):
            ctx.start()
            self.addCleanup(ctx.stop)

    write = RecoveryTests.write

    def recover(self):
        return recovery.unstick_run(self.member, self.run)

    def test_member_cli_reused_1375_and_repeat(self):
        with patch("subprocess.run", return_value=self.later) as ps:
            self.assertEqual(0, sub.main(["--project", str(self.member), "unstick", "--run-id", self.run]))
            final = json.loads(self.path.read_text())
            self.assertEqual(("failed", "historical"), (final["state"], final["sessionId"]))
            self.assertFalse(self.recover()["changed"])
            self.assertEqual(["42", "1375"], [call.args[0][2] for call in ps.call_args_list])
            self.assertEqual(final, json.loads(self.path.read_text()))

    def test_explicit_birth_and_absent_owner(self):
        self.write(self.path, dict(self.status, pidStartedAt=self.at, ownerPidStartedAt=self.at))
        with patch("os.getpgid", side_effect=[ProcessLookupError(), 1]), patch("subprocess.run", return_value=self.later):
            self.assertTrue(self.recover()["changed"])

    def test_live_unknown_and_foreign_survive(self):
        for extra, probes in [
            ({"ownerPidStartedAt": self.at}, [self.same]), ({"pidStartedAt": self.at}, [self.later, self.same]),
            ({}, [self.later, self.same]), ({"pidStartedAt": None}, [self.later]*2),
            ({"pid": None}, [self.later]), ({"host": "lab"}, []), ({"cwd": str(self.lead)}, []),
            ({"state": "starting"}, []), ({"runId": "other"}, []), ({"updatedAt": None}, []),
            ({}, [Mock(returncode=1)])]:
            self.write(self.path, dict(self.status, **extra))
            before = self.path.read_bytes()
            with self.subTest(extra=extra), patch("subprocess.run", side_effect=probes), self.assertRaises(ValueError):
                self.recover()
            self.assertEqual(before, self.path.read_bytes())

    def test_concurrent_finish_and_lock_win(self):
        def finish(*args, **kwargs):
            self.write(self.path, dict(self.status, state="done"))
            return self.later
        with patch("subprocess.run", side_effect=finish), self.assertRaisesRegex(ValueError, "changed"):
            self.recover()
        self.assertEqual("done", json.loads(self.path.read_text())["state"])
        self.path.with_name(".recover").mkdir()
        with self.assertRaises(FileExistsError):
            self.recover()

    def test_leader_gate_and_cli_share_binding(self):
        from claude_hq_lead_command import HQ_LEAD_CONTROL, hq_lead_effect
        cli = f"python3 {Path(sub.__file__).resolve()} --project {self.member} unstick"
        command = f"{cli} --run-id {self.run}"
        def effect(line):
            return hq_lead_effect(line, cwd=self.lead)
        self.assertEqual((HQ_LEAD_CONTROL, self.member), effect(command))
        self.assertEqual((HQ_LEAD_CONTROL, self.member), effect(cli + " --req-id subreq-1"))
        for suffix in (" && echo hi", " --req-id subreq-1", "/../escape"):
            self.assertIsNone(effect(command + suffix))
        with patch.dict(os.environ, MORU_SESSION_ID="personal"):
            self.assertIsNone(effect(command))
            with self.assertRaises(ValueError):
                self.recover()
        for groups in ([], [dict(self.group, disabled=True)], [dict(self.group, lead_role="app")],
                       [self.group]*2, [dict(self.group, members=self.group["members"][:1])]):
            self.write(self.registry, dict(workspace_groups=groups))
            self.assertIsNone(effect(command))
            with self.assertRaises(ValueError):
                self.recover()

    def test_path_escape_and_owner_rotation(self):
        with self.assertRaises(ValueError):
            recovery.unstick_run(self.member, "../outside")
        with patch("subprocess.run", side_effect=lambda *a, **kw: (self.write(self.owner, {}), self.later)[1]):
            with self.assertRaisesRegex(ValueError, "leader"):
                self.recover()
        self.assertEqual(self.status, json.loads(self.path.read_text()))

    def test_symlinked_run_and_registry_override_are_not_authority(self):
        outside = self.member.parent / "outside"
        self.path.parent.rename(outside)
        self.path.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "canonical"):
            self.recover()
        fake = self.registry.rename(self.registry.with_name("fake.json"))
        with patch.dict(os.environ, MORU_PROJECTS_REGISTRY=str(fake), MORU_PROJECT_REGISTRY=str(fake)):
            with self.assertRaisesRegex(ValueError, "leader"):
                self.recover()
        self.assertEqual(["status.json"], os.listdir(outside))

    def test_replaced_claim_survives(self):
        folder = self.member / ".moru/hq/sub-requests"
        self.write(folder / "subreq-1.json", dict(reqId="subreq-1"))
        self.write(folder / "subreq-1.waiting.json", dict(reqId="subreq-1", reason="madang_pending"))
        claim = folder / ".subreq-1.claim"
        def replace(*args):
            claim.unlink()
            self.write(claim, {"token": "new"})
            return {"state": "stalled"}
        with patch("shutil.which", return_value="/fake/control"), patch.object(sub, "_queued_status", return_value={"state": "stalled"}), \
                patch.object(sub, "_pending_request", side_effect=replace), self.assertRaisesRegex(ValueError, "changed"):
            recovery.unstick_request(self.member, "subreq-1")
        self.assertEqual({"token": "new"}, json.loads(claim.read_text()))

    def test_member_request_uses_control_claim(self):
        folder = self.member / ".moru/hq/sub-requests"
        self.write(folder / "subreq-1.json", dict(reqId="subreq-1"))
        self.write(folder / "subreq-1.waiting.json", dict(reqId="subreq-1", reason="madang_pending"))
        def launch(argv, **kwargs):
            self.assertEqual(str(self.member), argv[-3])
            self.write(folder / "subreq-1.processed.json", dict(runId=self.run))
            return Mock(poll=Mock(return_value=0))
        with patch("shutil.which", return_value="/fake/control"), patch("subprocess.Popen", side_effect=launch):
            self.assertEqual(self.run, recovery.unstick_request(self.member, "subreq-1")["runId"])
