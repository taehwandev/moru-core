"""Stub the native decisions while exercising the existing observed-test entry points."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_observed_tests as observed
from support.native_probe_transport import NativeProbe


class ObservedTestNativeCallersTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.evidence = self.project / "preflight.json"
        transport = patch.object(NativeProbe, "available", return_value=True)
        transport.start()
        self.addCleanup(transport.stop)

    def write_observations(self, code):
        observed.observed_tests_path(self.evidence).write_text(json.dumps({"entries": [
            {"is_test_command": True, "worktree_fingerprint": "old", "exit_code": 0, "command": "old"},
            {"is_test_command": True, "worktree_fingerprint": "new", "exit_code": code, "command": "pytest"},
        ]}))

    def test_shell_exit_policy_receives_only_prepared_segments(self):
        with patch.object(NativeProbe, "request", return_value={"eligible": False}) as probe:
            self.assertFalse(observed.is_test_or_check_command("pytest | tee local.log"))
            protocol, operation, fields = probe.call_args.args
            self.assertEqual((protocol, operation), ("--completion-probe", "observed-test-shell-chain"))
            self.assertNotIn("local.log", json.dumps(fields))
            self.assertNotIn("pytest", json.dumps(fields))
            probe.return_value = None
            self.assertFalse(observed.is_test_or_check_command("pytest | tee local.log"))
            self.assertTrue(observed.is_test_or_check_command("set -o pipefail; pytest | tee local.log"))

    def test_finish_diagnostic_remains_tied_to_latest_current_observation(self):
        self.write_observations(4)
        with (patch.object(observed, "worktree_fingerprint", return_value="new"),
              patch.object(NativeProbe, "request", return_value={"status": "failed", "index": 1}) as probe):
            failures = observed.validate_observed_test_execution(self.evidence, self.project, "pytest exit 0")
            self.assertIn("latest observed test command failed (exit code 4)", failures[0])
            probe.assert_called_once_with("--completion-probe", "observed-test-diagnostic", {
                "rows": [[False, True], [True, False]],
            })
            probe.return_value = None
            self.assertEqual(observed.validate_observed_test_execution(self.evidence, self.project, "pytest exit 0"), failures)

    def test_promotion_uses_local_command_after_probe_selects_a_fresh_pass(self):
        self.write_observations(0)
        with (patch.object(observed, "worktree_fingerprint", return_value="new"),
              patch.object(NativeProbe, "request", return_value={"index": 1}) as probe):
            expected = ("pytest: exit 0 (observed on current worktree)", [])
            self.assertEqual(observed.promote_observed_test_evidence(self.evidence, self.project), expected)
            probe.assert_called_once_with("--completion-probe", "observed-test-promotion", {
                "rows": [[False, True], [True, True]],
            })
            for decline in (None, {"index": 0}, {"index": True}):
                probe.return_value = decline
                self.assertEqual(observed.promote_observed_test_evidence(self.evidence, self.project), expected)
