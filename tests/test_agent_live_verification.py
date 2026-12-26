"""End-to-end delivery checks for explicitly requested live verification."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub
import agent_sub_run_preflight as prepare
from agent_gate_evidence import record_gate_evidence
from agent_work_completion import work_completion_failures


class LiveChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.hq = self.project / ".moru/hq"
        self.run = self.project / ".moru/runs" / ("a" * 32)
        self.run.mkdir(parents=True)
        self.evidence = self.run / "preflight.json"
        self.start = {"project": str(self.project), "request_intake": {"request": "Pixel과 iPhone 실검증"},
                      "route": {"command": "feature", "gates": ["tests"], "lifecycle_version": 2}}
        self.evidence.write_text(json.dumps(self.start))

    def gate(self, **fields):
        record_gate_evidence(evidence_path=self.evidence, preflight=self.start, gate="tests",
                             fields={"check": "pytest", "result": "19 passed", **fields})

    def failures(self):
        return " ".join(work_completion_failures(self.project, self.evidence))

    def log(self, target):
        data = f"{target}: selected row appeared after navigation\n".encode()
        (self.run / f"live-{target}.log").write_bytes(data)
        return hashlib.sha256(data).hexdigest() + ":tap row => detail visible"

    def test_unit_pass_and_partial_observation_cannot_close_two_devices(self):
        self.gate()
        self.assertIn("android", self.failures())
        android = self.log("android")
        self.gate(live_android=android)
        self.assertIn("ios", self.failures())
        ios = self.log("ios")
        self.gate(live_android=android, live_ios=ios)
        self.assertEqual("", self.failures())
        (self.run / "live-ios.log").write_text("different build")
        self.assertIn("ios", self.failures())
        ios = self.log("ios")
        self.gate(live_android=android, live_ios=ios.split(":")[0] + ":launch => 미확인")
        self.assertIn("ios", self.failures())
        self.gate()
        self.assertIn("android", self.failures())

    def test_late_requirement_survives_both_budgets(self):
        prompt = "Implement\nscope\nnotes\n" + "가" * 3000 + "\nPixel과 iPhone 실기기에서 화면 확인"
        result = sub.request_sub_run(self.project, "codex", prompt, emit=lambda row: row)
        self.assertLessEqual(len(result["prompt"].encode()), 8192)
        for body in (prompt, result["prompt"]):
            excerpt = prepare._request_excerpt(body)
            self.assertLessEqual(len(excerpt), 400)
            self.assertIn("[live-check:android,ios]", excerpt)

    def inbox(self, closeout):
        item = sub.intake(self.project, "Pixel에서 실검증까지 해줘")["id"]
        for file, row in [
            ("sub-requests/subreq-a.processed.json", {"inboxId": item, "runId": "hqrun-a"}),
            ("runs/hqrun-a/status.json", {"runId": "hqrun-a", "state": "done", "closeout": closeout}),
        ]:
            path = self.hq / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(row))
        return item

    def test_exception_and_generic_proof_cannot_close(self):
        item = self.inbox("unverified")
        with self.assertRaisesRegex(ValueError, "verification"):
            sub.mark_inbox_done(self.project, item, summary="APK installed", accept_unfinished="unit tests passed")
        self.assertFalse((self.hq / "lead-inbox" / f"{item}.done.json").exists())
        sub.mark_inbox_done(self.project, item, state="failed", summary="Pixel locked")
        done = json.loads((self.hq / "lead-inbox" / f"{item}.done.json").read_text())
        self.assertEqual("pending", done["liveVerification"]["status"])

    def test_finished_subrun_still_requires_observation(self):
        item = self.inbox("finished")
        with self.assertRaisesRegex(ValueError, "live:android"):
            sub.mark_inbox_done(self.project, item, summary="unit tests passed")

    def test_real_receipt_rechecks_the_claimed_artifact_before_delivery(self):
        item = self.inbox("finished")
        self.start.update(agent_run_id=self.run.name, hq_run_id="hqrun-a")
        self.evidence.write_text(json.dumps(self.start))
        self.gate(live_android=self.log("android"), live_ios=self.log("ios"))
        path = self.hq / "runs/hqrun-a/status.json"
        status = json.loads(path.read_text())
        status.update(coreRunId=self.run.name, coreEvidence=str(self.evidence),
                      coreFinish={"verified": True, "coreRunId": self.run.name})
        path.write_text(json.dumps(status))
        artifact = self.run / "live-android.log"
        content = artifact.read_bytes()
        artifact.write_text("old screen")
        with self.assertRaisesRegex(ValueError, "live:android"):
            sub.mark_inbox_done(self.project, item, summary="done")
        artifact.unlink()
        artifact.symlink_to(self.run / "live-ios.log")
        with self.assertRaisesRegex(ValueError, "live:android"):
            sub.mark_inbox_done(self.project, item, summary="done")
        artifact.unlink()
        artifact.write_bytes(content)
        sub.mark_inbox_done(self.project, item, summary="checked")
        done = json.loads((self.hq / "lead-inbox" / f"{item}.done.json").read_text())
        self.assertEqual({"status": "passed", "targets": ["android"]}, done["liveVerification"])
        self.assertEqual("live:android", done["proof"]["checks"][0]["name"])

    def test_leader_cannot_self_certify_an_unobserved_check(self):
        item = self.inbox("finished")
        path = self.project / "proof.json"
        check = {"name": "live:android", "detail": "tap => row appeared", "result": "passed"}
        path.write_text(json.dumps({"version": 1, "checks": [check], "pairs": []}))
        with self.assertRaisesRegex(ValueError, "matching screenshot"):
            sub.mark_inbox_done(self.project, item, summary="done", proof_file=str(path))

    def test_parent_and_followup_keep_scope_without_replaying_user_text(self):
        item = self.inbox("finished")
        request = sub.request_sub_run(self.project, "codex", "Check this", inbox_id=item, emit=lambda row: row)
        self.assertTrue(request["prompt"].startswith("[live-check:android]"))
        self.assertNotIn("Pixel", request["prompt"])
        folder = self.hq / "sub-requests"
        request.update(runId="hqrun-a")
        (folder / "subreq-a.processed.json").write_text(json.dumps(request))
        status = self.hq / "runs/hqrun-a/status.json"
        status.write_text(json.dumps({"state": "done", "origin": "lead_sub", "sessionId": "lab-1",
                                      "runId": "hqrun-a", "runtime": "codex"}))
        reply = sub.request_followup(self.project, "hqrun-a", "resume", wait_seconds=0)
        delta = json.loads((folder / (reply["reqId"] + ".json")).read_text())
        self.assertEqual("[live-check:android]\nresume", delta["prompt"])

    def test_ordinary_and_explicitly_excluded_checks_stay_unchanged(self):
        from agent_live_verification import LiveVerification
        for request in ("fix the screen", "실기기 검증은 생략", "without real device testing", "단위 테스트"):
            self.assertEqual(request, LiveVerification.carry(request))
        self.assertEqual(["runtime"], LiveVerification.targets("실검증 해줘"))
        self.assertEqual(["android", "ios"], LiveVerification.targets("Pixel, iPhone 실기기 화면 확인"))

    def test_live_worker_request_cannot_be_waived_on_a_generic_inbox(self):
        item = self.inbox("unverified")
        (self.hq / "lead-inbox" / f"{item}.json").write_text(json.dumps({"id": item, "request": "Fix UI"}))
        path = self.hq / "sub-requests/subreq-a.processed.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), prompt="Pixel에서 실검증")))
        with self.assertRaisesRegex(ValueError, "verification"):
            sub.mark_inbox_done(self.project, item, summary="OK", accept_unfinished="already checked")
