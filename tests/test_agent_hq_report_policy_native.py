#!/usr/bin/env python3
"""Focused tests for HqReportPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_hq_report as hq
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class HqReportPolicyNativeTests(unittest.TestCase):
    def test_option_budget_exact_bytes_and_isolation(self):
        op = "hq-report-option-budget"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENAI_API_KEY": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        source = {"decisionNeeded": "private", "decisionOptions": ["가", '"', "last"]}
        base = len(hq._encode_compact(dict(source, decisionOptions=[])))
        for extra, expected in ((4, 0), (5, 1), (9, 1), (10, 2)):
            for reply in ({"keep": expected}, None, FileNotFoundError(), {"keep": True},
                          {"keep": -1}, {"keep": 3}, {"keep": 0, "extra": True}):
                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                    actual = hq._remaining_option_budget(source, base + extra)
                probe.assert_called_once_with("--completion-probe", op, {
                    "base": base, "sizes": [5, 4], "cap": base + extra,
                })
                self.assertIs(type(actual), int)
                self.assertEqual(expected, actual)

    def test_overflow_skips_impossible_prefixes_and_preserves_reference_bytes(self):
        args = (ROOT, {}, "id", "질문" * 100, "evidence", ["🙂" * 60] * 3, "result", "project", 123)
        source = hq._decision_payload(*args)
        for count in (0, 1, 2):
            minimum = hq._decision_floor(dict(source, decisionOptions=source["decisionOptions"][:count]))
            cap = len(hq._encode_compact(minimum))
            with (patch.object(hq, "MAX_REPORT_BYTES", cap),
                  patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None),
                  patch.object(hq, "_bound_payload", wraps=hq._bound_payload) as bound):
                actual = hq._decision_bytes_reference(*args)
            self.assertEqual(2, bound.call_count)
            for keep in range(3, -1, -1):
                candidate = dict(source, decisionOptions=source["decisionOptions"][:keep])
                expected = hq._bound_payload_reference(candidate, cap)
                if len(expected) <= cap:
                    break
            self.assertEqual(expected, actual)

    def test_fallback_gates_preserve_first_success_and_exact_types(self):
        op = "hq-report-successful-gates"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENAI_API_KEY": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        rows = [{"gate": gate, "signal": signal} for gate, signal in (
            (1, "FAIL"), ("1", "SUCCESS"), ("QA", "SUCCESS"), (1, "SUCCESS"),
            ("QA", "SUCCESS"), ("", "SUCCESS"), (0, "SUCCESS"), ("blocked", "FAIL"),
        )]
        signals = [dict(row, detail="private") for row in rows]
        expected = ["1", "QA", 1]
        valid = {"gates": expected.copy()}
        for reply in (valid, None, FileNotFoundError(), {"gates": ["1", "QA", True]},
                      {"gates": [1, "QA", "1"]}, {"gates": ["blocked"]}, dict(valid, extra=True)):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                actual = hq._fallback_gates(signals)
            probe.assert_called_once_with("--completion-probe", op, {"signals": rows})
            self.assertEqual(expected, actual)
            self.assertIs(type(actual[-1]), int)
            if reply is valid:
                self.assertIs(actual, valid["gates"])

    def test_unsupported_gates_and_missing_binary_keep_python_behavior(self):
        with patch.object(NativeProbe, "request") as probe:
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual(["QA"], hq._fallback_gates([{"gate": "QA", "signal": "SUCCESS"}]))
            with patch.object(NativeProbe, "available", return_value=True):
                for gate in (True, 2**80):
                    self.assertEqual([gate], hq._fallback_gates([{"gate": gate, "signal": "SUCCESS"}]))
            probe.assert_not_called()

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "hq-report-successful-gates",
            "hq-report-cli-validate",
            "hq-report-normalize-fields",
            "hq-report-overwrite-guard",
            "hq-report-validate-envelope",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_validate_dispatches_native_and_rejects_forged_replies(self) -> None:
        argv = ["decision", "--p", "/tmp/proj", "--q", "-", "--e", "-17", "--r=-literal", "--o", "-.5"]
        expected = {
            "status": "ok", "action": "decision", "project": "/tmp/proj", "question": "-",
            "evidence": "-17", "result": "-literal", "options": ["-.5"],
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, hq.validate_hq_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "hq-report-cli-validate", {"argv": argv})

        # Forged {"status": "ok"} on missing --question or bad action fails closed.
        for bad_argv, expected_kind in (
            (["decision", "--project", "/tmp/proj"], "missing_required"),
            (["unknown"], "invalid_action"),
            ([], "missing_action"),
        ):
            for forged in (None, expected, {**expected, "exit_code": False}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = hq.validate_hq_cli_args(bad_argv)
                    self.assertEqual("error", res["status"])
                    self.assertEqual(expected_kind, res["error_kind"])
                    self.assertIs(2, res["exit_code"])

    def test_normalize_fields_dispatches_native_and_rejects_forged_replies(self) -> None:
        fin_payload = {
            "env_result": "  ", "preflight_result": None, "target_summary": " checked\nscope ",
            "route_command": "implement", "env_evidence": None,
            "gate_signals": [
                {"gate": "lint", "signal": "SUCCESS"},
                {"gate": "build", "signal": "FAIL"},
                {"gate": "lint", "signal": "SUCCESS"},
                {"gate": "QA", "signal": "SUCCESS"},
            ],
            "env_decision": None, "preflight_decision": " approve\tnow ",
        }
        expected_fin = {"result": "checked scope", "evidence": "lint, QA", "decision_needed": "approve now"}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_fin) as probe,
        ):
            self.assertIs(expected_fin, hq.normalize_hq_fields("finish_fields", fin_payload))
            self.assertEqual("hq-report-normalize-fields", probe.call_args.args[1])

        dec_payload = {
            "question": " 어느\n쪽? ", "evidence": "", "result": "",
            "options": ["  ", " 첫째 ", "second", "가" * 70, "fourth"],
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"question": "forged", "question_valid": True,
                                                              "result": "ok", "evidence": "ok", "options": []}),
        ):
            safe = hq.normalize_hq_fields("decision_options", dec_payload)
            self.assertEqual("어느 쪽?", safe["question"])
            self.assertEqual(["첫째", "second", "가" * 60], safe["options"])

    def test_overwrite_guard_and_envelope_validation_fail_closed(self) -> None:
        # Forged {"allow_write": True} cannot overwrite a pending decision_needed report or accept ../escape.
        for kwargs, expected_reason in (
            (dict(run_id="hq-1", encoded_bytes=200, failure_present=True, previous_status="decision_needed"),
             "preserve_decision_needed"),
            (dict(run_id="../escape", encoded_bytes=200), "unsafe_run_id"),
            (dict(run_id="hq-1", encoded_bytes=501), "exceeds_byte_budget"),
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"allow_write": True, "reason": None}) as probe,
            ):
                res = hq.evaluate_overwrite_guard(**kwargs)
                self.assertEqual({"allow_write": False, "reason": expected_reason}, res)
                self.assertEqual("hq-report-overwrite-guard", probe.call_args.args[1])

        valid_env = {
            "schema": 1, "runId": "hq-1", "projectId": "proj", "taskId": "task",
            "operatorLabel": "moru-core", "status": "decision_needed",
            "result": "stopped", "evidence": "ev", "decisionNeeded": "Which?",
            "decisionOptions": ["A"], "finishedAt": 1700000000000,
        }
        valid_reply = {"valid": True, "reason": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=valid_reply) as probe,
        ):
            self.assertIs(valid_reply, hq.validate_report_envelope(valid_env, encoded_bytes=220))
            self.assertEqual("hq-report-validate-envelope", probe.call_args.args[1])

        # Negative controls: schema=True, empty question, >3 options, or forged {"valid": True}.
        for bad_env, expected_reason in (
            ({**valid_env, "schema": True}, "invalid_schema"),
            ({**valid_env, "decisionNeeded": ""}, "empty_question"),
            ({**valid_env, "decisionOptions": ["a", "b", "c", "d"]}, "invalid_decision_options"),
            ({**valid_env, "runId": "bad..id"}, "unsafe_run_id"),
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=valid_reply),
            ):
                verdict = hq.validate_report_envelope(bad_env, encoded_bytes=220)
                self.assertEqual({"valid": False, "reason": expected_reason}, verdict)

    def test_fallback_when_native_probe_unavailable(self) -> None:
        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            self.assertEqual("help", hq.validate_hq_cli_args(["--help"])["status"])
            norm = hq.normalize_hq_fields("finish_fields", {"route_command": "refactor", "passed_gates": ["lint", "lint"]})
            self.assertEqual({"result": "finish passed (refactor)", "evidence": "lint", "decision_needed": ""}, norm)
            self.assertEqual({"allow_write": True, "reason": None}, hq.evaluate_overwrite_guard("hq-1", 120))
            self.assertEqual({"valid": False, "reason": "envelope_shape"}, hq.validate_report_envelope("not-a-dict"))


if __name__ == "__main__":
    unittest.main()
