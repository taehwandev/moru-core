"""Focused native-caller contract tests for structural repair receipt validation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_repair_receipt_validation as mod
from support.native_probe_transport import NativeProbe


class NativeRepairReceiptValidationTests(unittest.TestCase):
    def _fixture(self) -> tuple[Path, Path, dict, Path, Path]:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        project = Path(temporary.name)
        evidence_path = project / ".moru" / "preflight.json"
        evidence_path.parent.mkdir(parents=True)
        preflight = {"route": {"command": "bugfix", "gates": ["tests"]}}
        evidence_path.write_text(json.dumps(preflight), encoding="utf-8")
        target = project / "target.py"
        target.write_text("VALUE = 1\n", encoding="utf-8")
        receipt = project / ".moru" / "receipt.json"
        receipt.write_text("{}", encoding="utf-8")
        return project, evidence_path, preflight, target, receipt

    def test_validate_uses_native_probe_success_and_executes_verification(self) -> None:
        project, evidence_path, preflight, target, receipt = self._fixture()
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(
                    NativeProbe,
                    "request",
                    return_value={
                        "ok": True,
                        "verification_kind": "py_compile",
                        "test_selector": "",
                    },
                ) as probe, \
                patch.object(
                    mod,
                    "run_verification_command",
                    return_value={"returncode": 0},
                ) as runner:
            failures = mod.validate_repair_receipt(
                project=project,
                rules=ROOT,
                evidence_path=evidence_path,
                preflight=preflight,
                target="target.py",
                checkpoint="tests",
                receipt_path=receipt,
            )
            self.assertEqual([], failures)
            self.assertEqual(
                ("--completion-probe", "repair-receipt-validate"),
                probe.call_args.args[:2],
            )
            sent = probe.call_args.args[2]
            self.assertEqual(str(target.resolve()), sent["target_path"])
            self.assertEqual("project", sent["target_scope"])
            self.assertEqual("target.py", sent["target_relative"])
            runner.assert_called_once()

    def test_validate_returns_native_refusal_without_running_command(self) -> None:
        project, evidence_path, preflight, _, receipt = self._fixture()
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(
                    NativeProbe,
                    "request",
                    return_value={
                        "ok": False,
                        "failures": ["repair receipt identity is invalid or has been modified"],
                    },
                ) as probe, \
                patch.object(mod, "run_verification_command") as runner:
            failures = mod.validate_repair_receipt(
                project=project,
                rules=ROOT,
                evidence_path=evidence_path,
                preflight=preflight,
                target="target.py",
                checkpoint="tests",
                receipt_path=receipt,
            )
            self.assertEqual(
                ["repair receipt identity is invalid or has been modified"],
                failures,
            )
            self.assertEqual("repair-receipt-validate", probe.call_args.args[1])
            runner.assert_not_called()

    def test_validate_falls_back_when_native_declines_or_returns_malformed_reply(self) -> None:
        project, evidence_path, preflight, _, receipt = self._fixture()
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(
                    NativeProbe,
                    "request",
                    return_value={"ok": True, "verification_kind": "not_allowlisted", "test_selector": ""},
                ):
            failures = mod.validate_repair_receipt(
                project=project,
                rules=ROOT,
                evidence_path=evidence_path,
                preflight=preflight,
                target="target.py",
                checkpoint="tests",
                receipt_path=receipt,
            )
            self.assertTrue(
                any("does not match current repair state" in item for item in failures),
                failures,
            )
            self.assertTrue(
                any("invalid or has been modified" in item for item in failures),
                failures,
            )


if __name__ == "__main__":
    unittest.main()
