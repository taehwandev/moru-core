"""Focused native-caller contract tests for verification receipt binding and dispatch assessment."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_verification_receipts as receipts_mod
import workflow_dispatch_verification as dispatch_mod
from support.native_probe_transport import NativeProbe


class NativeVerificationReceiptBindingTests(unittest.TestCase):
    def test_native_bound_preflight_accepts_valid_and_raises_receipt_error_on_refusal(self) -> None:
        sha = "a" * 64
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(
                    NativeProbe,
                    "request",
                    return_value={"ok": True, "preflight": {"project": "/p"}, "preflight_sha256": sha, "ledger_sha256": sha},
                ) as probe:
            bound = receipts_mod._native_bound_preflight(
                Path("/p"), Path("/r"), Path("/p/.moru"), Path("/p/.moru/p.json"), Path("/p/.moru/g.json"), {"run_id": "1"},
            )
            self.assertEqual(({"project": "/p"}, sha, sha), bound)
            self.assertEqual(
                ("--completion-probe", "verification-receipt-binding"),
                probe.call_args.args[:2],
            )
            self.assertEqual("bound_preflight", probe.call_args.args[2]["mode"])
            probe.return_value = {"ok": False, "reason": "foreign_preflight_binding"}
            with self.assertRaisesRegex(receipts_mod._ReceiptError, "foreign_preflight_binding"):
                receipts_mod._native_bound_preflight(
                    Path("/p"), Path("/r"), Path("/p/.moru"), Path("/p/.moru/p.json"), Path("/p/.moru/g.json"), {"run_id": "1"},
                )

    def test_verify_unchanged_rechecks_legacy_and_replayed_success_locally(self) -> None:
        import hashlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "preflight.json"
            ledger = path.with_name("ledger.json")
            path.write_bytes(b"original")
            ledger.write_bytes(b"ledger")
            args = (path, ledger, hashlib.sha256(path.read_bytes()).hexdigest(),
                    hashlib.sha256(ledger.read_bytes()).hexdigest())
            with patch.object(NativeProbe, "request", return_value={"ok": True}) as probe:
                self.assertTrue(receipts_mod._native_verify_unchanged(*args))
                old = probe.call_args.args[2]["nonce"]
                path.write_bytes(b"changed")
                for stale in ({"ok": True}, {"ok": True, "nonce": old}, {"ok": 1, "nonce": old}):
                    probe.return_value = stale
                    self.assertFalse(receipts_mod._native_verify_unchanged(*args))
                    self.assertNotEqual(old, probe.call_args.args[2]["nonce"])

    def test_native_verify_unchanged_detects_race(self) -> None:
        with patch.object(
            NativeProbe,
            "request",
            return_value={"ok": False, "reason": "verification_changed_during_read"},
        ) as probe:
            self.assertFalse(
                receipts_mod._native_verify_unchanged(Path("/p/a"), Path("/p/b"), "0" * 64, "1" * 64)
            )
            self.assertEqual("verify_unchanged", probe.call_args.args[2]["mode"])


class NativeDispatchVerificationAssessTests(unittest.TestCase):
    def test_assess_uses_native_plan_and_verdict_with_retry_command(self) -> None:
        prepared = {
            "rules": "/rules",
            "worker_preflight_evidence": "/work/.moru/runs/a/preflight.json",
            "required_verification": {"selectors": ["test_a.Case.test_ok"]},
        }
        observed_fail = {
            "ok": False,
            "reason": "missing_required_selector",
            "missing_selectors": ["test_a.Case.test_ok"],
        }

        def fake_request(_protocol, operation, payload):
            if operation == "dispatch-verification-classify":
                return {"classification": "process_completion"}
            if operation == "dispatch-verification-spec":
                return {"required": True, "spec": {"selectors": ["test_a.Case.test_ok"], "test_directory": "tests"}}
            if operation == "dispatch-verification-plan":
                return {"evidence_paths": ["/work/.moru/runs/a/preflight.json"]}
            if operation == "dispatch-verification-verdict":
                return {
                    "verdict": {
                        "verification_required": True,
                        "satisfied": False,
                        "classification": "process_completion",
                        "reason": "missing_required_selector",
                        "missing_selectors": ["test_a.Case.test_ok"],
                    },
                    "retry_evidence_path": "/work/.moru/runs/a/preflight.json",
                }
            return None

        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", side_effect=fake_request), \
                patch.object(dispatch_mod.ExecutionReceipts, "inspect_selection", return_value=observed_fail):
            verdict = dispatch_mod.assess_completion_verification(
                {"checks": [{"provenance": "process_completion", "cmd": "worker process exit"}]},
                prepared=prepared,
                working_dir="/work",
            )
            self.assertFalse(verdict["satisfied"])
            self.assertEqual("missing_required_selector", verdict["reason"])
            self.assertIn("retry_command", verdict)

    def test_assess_early_verdict_and_fallback_when_native_declines(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(
                    NativeProbe,
                    "request",
                    return_value={
                        "early_verdict": {
                            "verification_required": False,
                            "satisfied": True,
                            "classification": "missing",
                            "reason": "verification_not_required",
                        }
                    },
                ) as probe:
            verdict = dispatch_mod.assess_completion_verification({}, required_verification=False)
            self.assertTrue(verdict["satisfied"])
            self.assertEqual("dispatch-verification-plan", probe.call_args.args[1])
            probe.return_value = None
            fallback = dispatch_mod.assess_completion_verification({}, required_verification=False)
            self.assertEqual(verdict, fallback)


if __name__ == "__main__":
    unittest.main()
