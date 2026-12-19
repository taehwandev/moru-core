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
            with patch.object(NativeProbe, "available", return_value=False), patch.object(
                NativeProbe, "request", return_value={"owner": "project"}
            ) as probe:
                self.assertEqual(resolve_verification_target(project, rules, "target.py"), expected)
                probe.assert_called_once_with("--completion-probe", "repair-target-owner", {
                    "resolved": str(target), "project": str(project), "rules": str(rules),
                })
                for decline in (None, {"owner": "unknown"}, {"owner": "rules"}):
                    probe.return_value = decline
                    self.assertEqual(resolve_verification_target(project, rules, "target.py"), expected)

    def test_existing_file_batch_binds_owner_and_candidate_order(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            NativeProbe, "available", return_value=True
        ), patch.object(NativeProbe, "request") as probe:
            rules = Path(temporary).resolve()
            project = rules / "nested"
            project.mkdir()
            (rules / "target.py").touch()
            probe.return_value = {"index": 1, "owner": "rules"}
            resolve = lambda: resolve_verification_target(project, rules, "target.py")
            self.assertEqual((rules / "target.py", "rules", "target.py", rules), resolve())
            self.assertEqual(1, probe.call_count)
            self.assertEqual("existing_file", probe.call_args.args[2]["mode"])
            (project / "target.py").touch()
            for index in (1, 0, False):
                probe.return_value = {"index": index, "owner": "rules"}
                self.assertEqual((project / "target.py", "project", "target.py", project), resolve())

    def test_active_batch_uses_only_prevalidated_coverage_and_falls_back(self):
        project = Path("/fixture")
        tests_dir = str(project / "tests")
        selectors = [f"test_{index:02}" for index in range(67)]
        result = {"next": selectors[1:65], "remaining": selectors[65:]}
        with (patch("agent_verification_receipts.ExecutionReceipts") as reader,
              patch("agent_verification_receipts.covered_execution_plan", return_value=({selectors[0]: "observed"}, None)),
              patch.object(NativeProbe, "request", return_value=result) as probe):
            reader.return_value.history.return_value = [{"test_directory": tests_dir}]
            limit = {"kind": "batch_limit", "path": "", "reason": "exceeds_runner_64_selector_limit", "count": 2}
            full = dict(result, complete=False, commands=["keep"], limit=limit)
            commands = ["keep", "PYTHONPATH=tests:scripts python3 -B -m unittest old"]
            for reply in (full, result, None, dict(full, next=selectors[:64]), dict(full, complete=True),
                          dict(full, commands=[]), dict(full, commands=["keep", "keep"]),
                          dict(full, commands=commands)):
                probe.reset_mock()
                probe.return_value = reply
                verification = {"test_selectors": selectors, "omissions": [], "suggested_commands": commands}
                self.assertTrue(reconcile_verify_batches(
                    verification, project=project, rules=project, evidence_path=project / "preflight.json"))
                self.assertEqual(verification["next_verify_batch"], result["next"])
                self.assertEqual(verification["remaining_test_selectors"], result["remaining"])
                self.assertFalse(verification["observed_selection_complete"])
                self.assertEqual(verification["suggested_commands"], ["keep"])
                self.assertEqual(verification["omissions"], [limit])
                probe.assert_called_once_with("--completion-probe", "active-verify-batch", {
                    "selectors": selectors, "covered": selectors[:1], "commands": commands,
                })

    def test_batch_boundaries_and_stale_limit(self):
        project = Path("/fixture").resolve()
        selectors = [str(i) for i in range(65)]
        with (patch("agent_verification_receipts.ExecutionReceipts") as reader,
              patch("agent_verification_receipts.covered_execution_plan") as coverage,
              patch.object(NativeProbe, "request") as probe):
            reader.return_value.history.return_value = [{"test_directory": str(project / "tests")}]
            for size in (0, 64, 65):
                coverage.return_value = dict.fromkeys(selectors[size:]), None
                limit = {"kind": "batch_limit", "path": "", "reason": "exceeds_runner_64_selector_limit",
                         "count": 1} if size == 65 else None
                probe.return_value = dict(next=selectors[:size][:64], remaining=selectors[64:size],
                                          complete=size == 0, limit=limit, commands=[])
                state = dict(test_selectors=selectors, suggested_commands=[],
                             omissions=[{"kind": "other"}, {"kind": "batch_limit"}])
                reconcile_verify_batches(state, project=project, rules=project, evidence_path=project / "run")
                self.assertEqual(state["observed_selection_complete"], size == 0)
                self.assertEqual(state["omissions"], [{"kind": "other"}] + ([limit] if limit else []))
                self.assertIs(state["next_verify_batch"], probe.return_value["next"])
