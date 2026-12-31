"""A finished publication refusal must explain current proof, not revive old work."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_publication_admission import PublicationAdmission
from support.global_state import STATE_HOME_ENV
import test_claude_pretool_gate as fixtures

gate = fixtures.gate
_decision_of = fixtures._decision_of
_reason = fixtures._reason


class MissingEntryObservationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.project = fixtures._opt_in_project(base)
        env = patch.dict(os.environ, {STATE_HOME_ENV: str(base / "state")}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def decide(self, command):
        return fixtures._decide({
            "tool_name": "Bash", "session_id": "new-session",
            "cwd": str(self.project), "tool_input": {"command": command},
        })[1]

    def test_missing_finish_is_observed_once_per_denial_and_never_across_calls(self):
        for runtime in ("codex", "claude"):
            with self.subTest(runtime=runtime), patch.dict(os.environ, MORU_PRETOOL_RUNTIME=runtime):
                with patch.object(gate, "finished_session_evidence", return_value=None) as read:
                    for expected in (1, 2):
                        output = self.decide("python3 -c 'print(23)'")
                        if runtime == "codex":
                            self.assertEqual("deny", _decision_of(output))
                        self.assertEqual(expected, read.call_count)

    def test_publication_still_observes_current_finish_and_requires_proof(self):
        with patch.dict(os.environ, MORU_PRETOOL_RUNTIME="codex"), patch.object(
            gate, "finished_session_evidence", return_value=None
        ) as read:
            self.assertEqual("deny", _decision_of(self.decide("git commit -m synthetic")))
            self.assertGreaterEqual(read.call_count, 2)

    def test_matching_finish_is_read_at_denial_and_checked_for_freshness(self):
        for runtime in ("codex", "claude"):
            with self.subTest(runtime=runtime), patch.dict(os.environ, MORU_PRETOOL_RUNTIME=runtime):
                proof = self.project / "preflight.json"
                observations = []

                def observe(root, session):
                    observations.append("finish")
                    return proof

                def paused(root, session):
                    observations.append("pause")
                    return None

                with patch.object(gate, "finished_session_evidence", observe), patch.object(
                    gate, "paused_session_evidence", paused
                ), patch.object(gate, "finished_evidence_is_fresh", return_value=True) as fresh:
                    output = self.decide("python3 -c 'print(23)'")
                self.assertEqual(1, observations.count("finish"))
                self.assertGreaterEqual(observations.index("finish"), 2)
                fresh.assert_called_once_with(proof)
                if runtime == "codex":
                    self.assertEqual("deny", _decision_of(output))

    def test_newer_finish_still_blocks_resume_for_unknown_command(self):
        paused = self.project / "paused.json"
        finished = self.project / "preflight.json"
        with patch.dict(os.environ, MORU_PRETOOL_RUNTIME="codex"), patch.object(
            gate, "paused_session_evidence", return_value=paused
        ), patch.object(gate, "finished_session_evidence", return_value=finished), patch.object(
            gate, "evidence_mtime", side_effect=lambda p: 20 if p.name == "publication.json" else 10
        ), patch.object(gate, "finished_evidence_is_fresh", return_value=True), patch.object(
            gate, "resume_paused_run"
        ) as resume:
            self.assertEqual("deny", _decision_of(self.decide("python3 -c 'print(23)'")))
            resume.assert_not_called()


class FinishedEntryRefusalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        env = patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: str(base / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.session = "finished-session"
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "claude"}):
            self.project = fixtures.FinishAuthorizesItsOwnPublicationTests()._finished_project(base)
            self.evidence = gate.finished_session_evidence(self.project, self.session)
        self.assertIsNotNone(self.evidence)
        payload = json.loads(self.evidence.read_text())
        payload["runtime_session"]["runtime"] = "codex"
        self.evidence.write_text(json.dumps(payload))
        self.assertTrue(PublicationAdmission.record_finish(self.project, self.evidence))
        self.paused = self.project / ".moru" / "old-paused" / "preflight.json"
        self.paused.parent.mkdir()
        self.paused.write_text("{}")
        earlier = time.time() - 300
        os.utime(self.paused, (earlier, earlier))
        paused = patch.object(gate, "paused_session_evidence", return_value=self.paused)
        paused.start()
        self.addCleanup(paused.stop)

    def refuse(self, command):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            gate.entry_denial(
                self.project, self.session, "Bash", payload={
                    "tool_name": "Bash", "session_id": self.session,
                    "cwd": str(self.project), "tool_input": {"command": command},
                },
            )
        return output.getvalue()

    def deployment_verdict(self, command):
        _, output = fixtures._decide({
            "tool_name": "Bash", "session_id": self.session,
            "cwd": str(self.project), "tool_input": {"command": command},
        })
        return output

    def test_bound_finished_commit_returns_upload_to_hq_without_reopening(self):
        payload = json.loads(self.evidence.read_text())
        payload["route"]["command"] = "commit"
        payload["route"]["request_classification"]["intent_envelope"]["effective_effect"] = "external_write"
        self.evidence.write_text(json.dumps(payload))
        self.assertTrue(PublicationAdmission.record_finish(self.project, self.evidence))
        original = self.evidence.read_bytes()
        with patch.dict(os.environ, MORU_SUB_RUN_EVIDENCE=str(self.evidence)):
            for command in ("iosApp/scripts/testflight.sh", "bash iosApp/scripts/testflight.sh"):
                output = self.deployment_verdict(command)
                self.assertEqual("deny", _decision_of(output))
                self.assertIn("separate HQ", _reason(output))
                self.assertNotIn("publication_commands", _reason(output))
        self.assertEqual(original, self.evidence.read_bytes())

    def test_vercel_deployments_are_held_until_finish_and_admitted_afterward(self):
        for command in ("vercel deploy --prod", "vercel --prod", "vercel deploy"):
            with self.subTest(command=command):
                self.assertEqual("publishes", gate.publication_hold(command))
                self.assertEqual("allow", _decision_of(self.deployment_verdict(command)))

    def test_vercel_deployments_require_external_write(self):
        payload = json.loads(self.evidence.read_text())
        envelope = payload["route"]["request_classification"]["intent_envelope"]
        for effect in ("read", "local_write", "git_write"):
            envelope["effective_effect"] = effect
            self.evidence.write_text(json.dumps(payload))
            receipt = self.evidence.with_name("publication.json")
            receipt.unlink(missing_ok=True)
            self.assertEqual(effect == "git_write", PublicationAdmission.record_finish(self.project, self.evidence))
            for command in ("vercel deploy --prod", "vercel --prod", "vercel deploy"):
                with self.subTest(command=command, effect=effect):
                    output = self.deployment_verdict(command)
                    self.assertEqual("deny", _decision_of(output))
                    if effect == "git_write":
                        self.assertIn("publication needs external_write", _reason(output))

    def test_vercel_secret_commands_and_unrecognized_options_stay_blocked(self):
        for command in (
            "vercel env pull", "vercel env add NAME", "vercel inspect",
            "vercel deploy --prod --cwd other", "vercel",
        ):
            with self.subTest(command=command):
                self.assertEqual("deny", _decision_of(self.deployment_verdict(command)))

    NOTARIZATION = "xcrun notarytool submit out/App-26.52.11.dmg --keychain-profile notary --wait"

    def test_notarization_is_held_until_finish_and_admitted_afterward(self):
        self.assertEqual("publishes", gate.publication_hold(self.NOTARIZATION))
        self.assertEqual("allow", _decision_of(self.deployment_verdict(self.NOTARIZATION)))
        (self.project / "changed.py").write_text("changed = True\n")
        self.assertEqual("deny", _decision_of(self.deployment_verdict(self.NOTARIZATION)))

    def test_notarization_requires_external_write(self):
        payload = json.loads(self.evidence.read_text())
        payload["route"]["request_classification"]["intent_envelope"]["effective_effect"] = "git_write"
        self.evidence.write_text(json.dumps(payload))
        self.evidence.with_name("publication.json").unlink(missing_ok=True)
        self.assertTrue(PublicationAdmission.record_finish(self.project, self.evidence))
        output = self.deployment_verdict(self.NOTARIZATION)
        self.assertEqual("deny", _decision_of(output))
        self.assertIn("publication needs external_write", _reason(output))

    def test_other_apple_uploads_and_credentials_stay_blocked(self):
        for command in (
            "xcrun altool --upload-app -f app.ipa",
            "xcrun notarytool store-credentials notary",
            "xcrun notarytool submit app.dmg --apple-id a --password b --team-id c",
            "xcrun notarytool submit app.dmg --keychain-profile notary --webhook https://example.com",
            "xcrun notarytool submit notes.txt --keychain-profile notary",
            "xcrun notarytool submit app.dmg",
            "python3 macos/scripts/package-release.py --version 26.52.11 --notarize notary",
        ):
            with self.subTest(command=command):
                self.assertEqual("deny", _decision_of(self.deployment_verdict(command)))

    def test_changed_finished_bytes_explain_drift_without_old_paused_operator_prompt(self):
        (self.project / "changed.py").write_text("changed = True\n")
        output = self.refuse("git commit -m reviewed")
        self.assertEqual("deny", _decision_of(output))
        self.assertIn("project files changed after finish", _reason(output))
        self.assertIn("fresh start", _reason(output))
        self.assertIn("reconcile", _reason(output))
        self.assertNotIn("Do not open another run", _reason(output))
        self.assertNotIn("paused", _reason(output))
        self.assertNotIn("Moru operator decision required", output)

    def test_push_with_only_local_authority_explains_effect_without_old_paused_prompt(self):
        payload = json.loads(self.evidence.read_text())
        payload["route"]["request_classification"]["intent_envelope"]["effective_effect"] = "git_write"
        self.evidence.write_text(json.dumps(payload))
        self.assertTrue(PublicationAdmission.record_finish(self.project, self.evidence))
        output = self.refuse("git push origin work")
        self.assertEqual("deny", _decision_of(output))
        self.assertIn("publication needs external_write", _reason(output))
        self.assertNotIn("paused", _reason(output))
        self.assertNotIn("Moru operator decision required", output)

    def test_changed_rules_explain_revalidation_without_old_paused_prompt(self):
        rules = Path(self.temp.name) / "rules"
        rules.mkdir()
        subprocess.run(["git", "init", "-q", str(rules)], check=True, capture_output=True)
        marker = rules / "AGENTS.md"
        marker.write_text("Original rules\n")
        payload = json.loads(self.evidence.read_text())
        payload["rules"] = str(rules)
        self.evidence.write_text(json.dumps(payload))
        self.assertTrue(PublicationAdmission.record_finish(self.project, self.evidence))
        marker.write_text("Changed rules\n")
        output = self.refuse("git commit -m reviewed")
        self.assertEqual("deny", _decision_of(output))
        self.assertIn("Moru rules changed after finish", _reason(output))
        self.assertIn("completed run is immutable", _reason(output))
        self.assertIn("fresh start", _reason(output))
        self.assertIn("same authorized scope", _reason(output))
        self.assertNotIn("Do not open another run", _reason(output))
        self.assertNotIn("paused", _reason(output))
        self.assertNotIn("Moru operator decision required", output)

    def test_newer_paused_work_keeps_its_exact_operator_boundary(self):
        later = time.time() + 10
        os.utime(self.paused, (later, later))
        output = self.refuse("git commit -m reviewed")
        self.assertIn("paused", _reason(output))
        self.assertIn("Moru operator decision required", output)

    def test_expired_finish_does_not_replace_paused_recovery(self):
        receipt = self.evidence.with_name("publication.json")
        earlier = time.time() - gate.max_age_seconds() - 10
        os.utime(receipt, (earlier, earlier))
        output = self.refuse("git commit -m reviewed")
        self.assertIn("paused", _reason(output))
        self.assertIn("Moru operator decision required", output)

    def test_local_write_is_not_reclassified_as_finished_publication(self):
        output = self.refuse("touch changed.txt")
        self.assertIn("paused", _reason(output))
        self.assertIn("Moru operator decision required", output)

    def test_real_gate_explains_changed_commit_proof_and_old_classifier_control_fails(self):
        (self.project / "changed.py").write_text("changed = True\n")
        payload = {
            "tool_name": "Bash", "session_id": self.session,
            "cwd": str(self.project), "tool_input": {"command": "git commit -m reviewed"},
        }
        _, output = fixtures._decide(payload)
        self.assertEqual("deny", _decision_of(output))
        self.assertIn("project files changed after finish", _reason(output))
        self.assertNotIn("Moru operator decision required", output)
        with patch.object(gate._admission, "has_finished_publication", return_value=False):
            _, old_classifier = fixtures._decide(payload)
        self.assertIn("paused", _reason(old_classifier))
        self.assertIn("Moru operator decision required", old_classifier)


if __name__ == "__main__":
    unittest.main()
