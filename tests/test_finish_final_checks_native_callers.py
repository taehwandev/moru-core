"""Focused native-probe caller tests for agent_finish_final_checks."""

from __future__ import annotations

from itertools import product
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_final_checks import (
    _final_diff,
    _final_plan,
    _record_final_check_signals,
    _valid_review_validation_record,
    non_git_audit_note,
    reusable_review_workflow_validation,
)
from support.native_probe_transport import NativeProbe, _process_environment


class FinishFinalChecksNativeCallersTest(unittest.TestCase):
    def test_final_plan_dispatch_and_decline_match_all_flag_combinations(self):
        for flags in product((False, True), repeat=4):
            non_git, reviewed, read_only, intrinsic = flags
            expected = "analysis" if read_only and intrinsic else "run"
            if reviewed:
                expected = "review"
            if non_git:
                expected = "non_git"
            facts = dict(zip(("non_git", "current_review", "read_only", "intrinsic"), flags))
            for reply in ({"diff": expected, "audit": not read_only}, None):
                with self.subTest(flags=flags, reply=reply), patch.object(
                    NativeProbe, "request", return_value=reply
                ) as probe:
                    self.assertEqual((expected, not read_only), _final_plan(*flags))
                    probe.assert_called_once_with("--completion-probe", "finish-final-plan", facts)

    def test_forged_skip_cannot_waive_writable_checks(self):
        for reply in (
            {}, {"diff": "review", "audit": True}, {"diff": "non_git", "audit": True},
            {"diff": "analysis", "audit": True}, {"diff": "run", "audit": False},
            {"diff": "run", "audit": 1},
        ):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply):
                mode, audit = _final_plan(False, False, False, True)
                self.assertEqual("run", mode)
                self.assertIs(True, audit)

    def test_current_review_preserves_diff_receipt_without_running_git(self):
        review = {"diff_check": {"review_scope": "staged"}}
        with patch("agent_finish_final_checks.run_command", side_effect=AssertionError):
            self.assertEqual({
                "command": [], "cwd": str(ROOT), "returncode": 0,
                "stdout": "", "stderr": "", "skipped": True,
                "review_note": "current successful review diff check: staged",
            }, _final_diff(ROOT, review, "review"))

    def test_transport_isolates_final_check_probes(self) -> None:
        for op in ("finish-final-plan", "finish-final-signals", "finish-non-git-audit-report",
                   "finish-review-validation-record", "finish-review-freshness"):
            with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
                env = _process_environment("--completion-probe", op)
            self.assertIsNotNone(env)
            self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_review_freshness_exact_reply_and_fallback(self) -> None:
        project = {"head": "p", "worktree_fingerprint": "fp", "worktree_signature": "sp"}
        rules = {"head": "r", "worktree_fingerprint": "fr", "worktree_signature": "sr"}
        diff = {"returncode": 0, "review_scope": "paths", "review_paths": ["a.py"]}
        record = {
            "schema_version": 3, "preflight_evidence": {"path": "run.json", "sha256": "hash"},
            "project_git": project, "rules_git": rules,
            "workflow_validate": {"returncode": 0}, "diff_check": diff,
        }
        owner = "agent_finish_final_checks."
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "run.json").touch()
            with (
                patch(owner + "project_state_dir_target", return_value=root),
                patch(owner + "read_json_object", return_value=record),
                patch(owner + "file_hash_record", return_value={"sha256": "hash"}) as digest,
                patch(owner + "git_states_for_paths") as states,
                patch.object(NativeProbe, "request") as probe,
            ):
                for side, field in [(None, None)] + [(i, key) for i in range(2) for key in project]:
                    current = [project.copy(), rules.copy()]
                    if side is not None:
                        current[side][field] = "changed"
                    states.return_value = current
                    fresh = side is None
                    for reply in (None, {}, {"fresh": fresh}, {"fresh": not fresh},
                                  {"fresh": 1}, {"fresh": True, "extra": False}, ["fresh"]):
                        with self.subTest(side=side, field=field, reply=reply):
                            probe.side_effect = [None, reply]
                            result = reusable_review_workflow_validation(root, ROOT)
                            probe.assert_called_with("--completion-probe", "finish-review-freshness", {
                                "project_git": current[0], "rules_git": current[1],
                                "recorded_project_git": project, "recorded_rules_git": rules,
                            })
                            self.assertEqual(states.call_args.kwargs["project_paths"], ["a.py"])
                            if fresh:
                                self.assertEqual(result, {
                                    "command": [], "cwd": str(ROOT), "returncode": 0,
                                    "stdout": "", "stderr": "", "reused": True,
                                    "source": "review", "diff_check": diff,
                                })
                            else:
                                self.assertIsNone(result)
                digest.return_value = {"sha256": "changed"}
                states.reset_mock()
                probe.side_effect = [None]
                self.assertIsNone(reusable_review_workflow_validation(root, ROOT))
                states.assert_not_called()

    def test_record_final_check_signals_uses_native_batch_and_falls_back(self) -> None:
        validate = {"returncode": 0}
        diff_check = {"returncode": 0}
        vibeguard = {"returncode": 0, "overall": {"status": "Ready"}}
        native_reply = {
            "signals": [{"gate": "VibeGuard", "signal": "SUCCESS", "status": "executed", "evidence": "Ready"}],
            "failures": ["native failure"],
        }
        signals: list[dict[str, str]] = []
        failures: list[str] = []
        with patch.object(NativeProbe, "request", return_value=native_reply) as probe:
            _record_final_check_signals(validate, diff_check, vibeguard, None, signals, failures)
            self.assertEqual("finish-final-signals", probe.call_args.args[1])
        self.assertEqual(native_reply["signals"], signals)
        self.assertEqual(["native failure"], failures)

        for malformed in (None, {}, {"signals": [], "failures": "bad"}, {"signals": [{}], "failures": []}):
            signals, failures = [], []
            with patch.object(NativeProbe, "request", return_value=malformed):
                _record_final_check_signals({"returncode": 1}, diff_check, vibeguard, None, signals, failures)
            self.assertEqual(["workflow validate failed"], failures)

    def test_non_git_audit_note_uses_native_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            audit = {"returncode": 0, "overall": "Needs review"}
            report = {
                "root": directory,
                "summary": {"warnings": 1, "blocks": 0, "status": "warn"},
                "findings": [
                    {
                        "category": "environment",
                        "severity": "warn",
                        "message": "This is not a Git repository. Change tracking is limited before automatic fixes.",
                    }
                ],
            }
            runner = lambda cmd, cwd: {"returncode": 0, "stdout": json.dumps(report)}
            with patch.object(NativeProbe, "request", return_value={"note": "native note"}) as probe:
                self.assertEqual("native note", non_git_audit_note(project, ROOT, audit, runner))
                self.assertEqual("finish-non-git-audit-report", probe.call_args.args[1])
            for malformed in (None, {}, {"note": 123}):
                with patch.object(NativeProbe, "request", return_value=malformed):
                    self.assertIn("only Git tracking", non_git_audit_note(project, ROOT, audit, runner))

    def test_valid_review_validation_record_uses_native_and_rejects_non_bool(self) -> None:
        digest = "0" * 64
        state = {"head": "h", "worktree_fingerprint": digest, "worktree_signature": digest}
        record = {
            "schema_version": 3,
            "preflight_evidence": {"path": "preflight.json", "sha256": digest},
            "project_git": state,
            "rules_git": state,
            "workflow_validate": {"returncode": 0},
            "diff_check": {"returncode": 0, "review_scope": "working-tree"},
        }
        with patch.object(NativeProbe, "request", return_value={"valid": False}) as probe:
            self.assertFalse(_valid_review_validation_record(record))
            self.assertEqual("finish-review-validation-record", probe.call_args.args[1])
        for malformed in (None, {}, {"valid": 1}, {"valid": "true"}):
            with patch.object(NativeProbe, "request", return_value=malformed):
                self.assertTrue(_valid_review_validation_record(record))


if __name__ == "__main__":
    unittest.main()
