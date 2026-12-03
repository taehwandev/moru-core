"""Observe prepared-data verification probes at their normal Python callers."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_next_verification import reconcile_verify_batches
from agent_verification_command import resolve_verification_target
from support.native_probe_transport import NativeProbe


class NativeVerificationOwnersAndBatchesTest(unittest.TestCase):
    def test_nested_repair_target_dispatch_and_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            rules = Path(temporary).resolve()
            project = rules / "nested"
            project.mkdir()
            target = project / "target.py"
            target.touch()
            expected = (target, "project", "target.py", project)
            with patch.object(NativeProbe, "request", return_value={"owner": "project"}) as probe:
                self.assertEqual(resolve_verification_target(project, rules, "target.py"), expected)
                probe.assert_called_once_with("--completion-probe", "repair-target-owner", {
                    "resolved": str(target), "project": str(project), "rules": str(rules),
                })
                for decline in (None, {"owner": "unknown"}):
                    probe.return_value = decline
                    self.assertEqual(resolve_verification_target(project, rules, "target.py"), expected)

    def test_active_batch_uses_only_prevalidated_coverage_and_falls_back(self):
        project = Path("/fixture")
        tests_dir = str(project / "tests")
        selectors = [f"test_{index:02}" for index in range(67)]
        result = {"next": selectors[1:65], "remaining": selectors[65:]}
        with (patch("agent_verification_receipts.ExecutionReceipts") as reader,
              patch("agent_verification_receipts.covered_executions", return_value={selectors[0]: "observed"}),
              patch.object(NativeProbe, "request", return_value=result) as probe):
            reader.return_value.history.return_value = [{"test_directory": tests_dir}]
            for reply in (result, None, {"next": [], "remaining": []}):
                probe.reset_mock()
                probe.return_value = reply
                verification = {"test_selectors": selectors, "omissions": [], "suggested_commands": []}
                self.assertTrue(reconcile_verify_batches(
                    verification, project=project, rules=project, evidence_path=project / "preflight.json"))
                self.assertEqual(verification["next_verify_batch"], result["next"])
                self.assertEqual(verification["remaining_test_selectors"], result["remaining"])
                self.assertFalse(verification["observed_selection_complete"])
                probe.assert_called_once_with("--completion-probe", "active-verify-batch", {
                    "selectors": selectors, "covered": selectors[:1],
                })
