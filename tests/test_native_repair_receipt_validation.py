"""Focused native-caller contract tests for structural repair receipt validation."""

from __future__ import annotations

import hashlib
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
        from agent_repair_ledger import record_failure_checkpoints
        from agent_route_state import preflight_evidence_sha256

        record_failure_checkpoints(evidence_path=evidence_path, preflight=preflight,
                                   checkpoints=["tests"], signature="observed")
        core = dict(schema_version=1, checkpoint="tests", failure_signature="observed",
                    preflight_evidence_sha256=preflight_evidence_sha256(evidence_path),
                    route_fingerprint=mod.route_fingerprint(preflight["route"]), target_scope="project",
                    target_relative="target.py", target_sha256=mod.sha256_file(target),
                    verification_kind="py_compile", test_selector="", returncode=0, status="SUCCESS")
        core["receipt_id"] = hashlib.sha256(
            json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        receipt.write_text(json.dumps(core))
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
            probe.return_value["verification_kind"] = "workflow_validate"
            self.assertTrue(mod.validate_repair_receipt(
                project=project, rules=ROOT, evidence_path=evidence_path, preflight=preflight,
                target="target.py", checkpoint="tests", receipt_path=receipt))
            runner.assert_called_once()
            probe.return_value["verification_kind"] = "py_compile"
            runner.side_effect = lambda *_: (target.write_text("changed"), {"returncode": 0})[1]
            self.assertEqual(["repair receipt inputs changed during re-execution"], mod.validate_repair_receipt(
                project=project, rules=ROOT, evidence_path=evidence_path, preflight=preflight,
                target="target.py", checkpoint="tests", receipt_path=receipt))

    def test_native_success_cannot_authorize_an_empty_receipt(self):
        project, evidence, preflight, _, receipt = self._fixture()
        with patch.object(mod, "NativeProbe") as probe, patch.object(mod, "run_verification_command") as runner:
            probe.request.return_value = {"ok": True, "verification_kind": "py_compile", "test_selector": ""}
            self.assertTrue(mod.validate_repair_receipt(
                project=project, rules=ROOT, evidence_path=evidence, preflight=preflight,
                target="target.py", checkpoint="tests", receipt_path=receipt))
            self.assertEqual(probe.request.call_args.args[2]["receipt_sha256"], hashlib.sha256(b"{}").hexdigest())
            runner.assert_not_called()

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
