"""Focused native-caller contract tests for unittest selection, verification command, and hook receipt."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


def _load_worktree_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sel_mod = _load_worktree_module("_wt_agent_unittest_selection", "scripts/agent_unittest_selection.py")
import agent_verification_command as cmd_mod
import agent_verification_hook as hook_mod
from support.native_probe_transport import NativeProbe


class NativeUnittestSelectionTests(unittest.TestCase):
    def test_encode_probes_native_and_propagates_encoded_error_or_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            (directory / "pkg").mkdir()
            (directory / "pkg" / "test_ok.py").write_text("pass\n", encoding="utf-8")
            with patch.object(
                sel_mod,
                "_native_encode_probe",
                return_value={"encoded": '@selectors:["pkg.test_ok"]'},
            ) as probe:
                self.assertEqual(
                    '@selectors:["pkg.test_ok"]',
                    sel_mod.UnittestSelection.encode(directory, ["pkg.test_ok"]),
                )
                self.assertEqual(["pkg.test_ok"], probe.call_args.args[0]["names"])
                self.assertEqual(str(directory), probe.call_args.args[0]["directory"])
                probe.return_value = {"error": "named test selectors require exact filesystem casing"}
                with self.assertRaisesRegex(ValueError, "exact filesystem casing"):
                    sel_mod.UnittestSelection.encode(directory, ["pkg.test_ok"])
                probe.return_value = None
                self.assertEqual(
                    '@selectors:["pkg.test_ok"]',
                    sel_mod.UnittestSelection.encode(directory, ["pkg.test_ok"]),
                )


class NativeVerificationCommandTests(unittest.TestCase):
    def test_skill_bundle_new_target_and_target_changed_probe_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            expected_path = root / "new_skill" / "SKILL.md"
            native_found = {
                "found": True,
                "resolved": str(expected_path),
                "scope": "rules",
                "relative": "new_skill/SKILL.md",
                "root": str(root),
            }
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=native_found) as probe:
                resolved = cmd_mod.resolve_skill_bundle_target(root, root, "new_skill/SKILL.md")
                self.assertEqual((expected_path, "rules", "new_skill/SKILL.md", root), resolved)
                self.assertEqual("skill_bundle_new", probe.call_args.args[2]["mode"])
                probe.return_value = {"found": False}
                self.assertIsNone(cmd_mod.resolve_skill_bundle_target(root, root, "new_skill/SKILL.md"))
                probe.return_value = None
                self.assertEqual(
                    (expected_path, "rules", "new_skill/SKILL.md", root),
                    cmd_mod.resolve_skill_bundle_target(root, root, "new_skill/SKILL.md"),
                )

            doc = root / "doc.md"
            doc.write_text("body\n", encoding="utf-8")
            with patch.object(cmd_mod, "run_verification_command", return_value={"returncode": 0, "stdout": ""}), \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"changed": True}) as probe:
                self.assertTrue(cmd_mod.verification_target_is_changed(root, doc))
                self.assertEqual(
                    ("--completion-probe", "verification-target-changed"),
                    probe.call_args.args[:2],
                )
                probe.return_value = None
                self.assertFalse(cmd_mod.verification_target_is_changed(root, doc))


class NativeVerificationHookReceiptTests(unittest.TestCase):
    def test_receipt_read_and_evaluate_execution_probe_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "result.json"
            receipt.write_text(json.dumps({
                "tests_run": 1,
                "successful": True,
                "passed_ids": ["t.Case.test_a"],
                "failed_ids": [],
                "ids_complete": True,
                "passed_selectors": ["t.Case.test_a"],
                "failed_selectors": [],
                "passed_count": 1,
                "skip_events": 0,
            }), encoding="utf-8")
            observed: dict = {}
            native_reply = {
                "valid": True,
                "count": 1,
                "passed": True,
                "observed": {
                    "passed_ids": ["t.Case.test_a"],
                    "failed_ids": [],
                    "passed_selectors": ["t.Case.test_a"],
                    "failed_selectors": [],
                    "ids_complete": True,
                    "passed_count": 1,
                    "skip_events": 0,
                },
            }
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=native_reply) as probe:
                self.assertEqual(
                    (1, True),
                    hook_mod._native_read_receipt(receipt, '@selectors:["t.Case.test_a"]', observed),
                )
                self.assertEqual("receipt_read", probe.call_args.args[2]["mode"])
                self.assertEqual(1, observed["passed_count"])
                probe.return_value = {"valid": False, "count": 0, "passed": False}
                self.assertEqual((0, False), hook_mod._native_read_receipt(receipt, "test_*.py", observed))

            verdict_reply = {
                "success": True,
                "result": "exit=0; tests=1; passed=1; skip_events=0; elapsed=0.100s; inputs_unchanged=True",
                "execution_json": '{"schema_version":1}',
                "failure_signature_input": "verify exit=0; tests=1; inputs_unchanged=True",
            }
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=verdict_reply) as probe:
                out = hook_mod._evaluate_execution_verdict({"schema_version": 1}, 0, 1, True, True, 0.1, observed)
                self.assertEqual((True, verdict_reply["result"], '{"schema_version":1}', verdict_reply["failure_signature_input"]), out)
                self.assertEqual("evaluate_execution", probe.call_args.args[2]["mode"])
                probe.return_value = None
                fallback = hook_mod._evaluate_execution_verdict({"schema_version": 1}, 0, 1, True, True, 0.1, observed)
                self.assertTrue(fallback[0])
                self.assertIn("inputs_unchanged=True", fallback[1])


if __name__ == "__main__":
    unittest.main()
