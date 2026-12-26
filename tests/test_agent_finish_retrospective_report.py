"""Finish must distinguish recorded reflection from an absent or failed check."""

import importlib.util
import io
import json
import tempfile
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("finish_report", SCRIPTS / "agent-finish-check.py")
finish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(finish)

from agent_finish_retrospective_default import friction_summary
from agent_hq_report import emit_hq_finish_report, emit_hq_report_for_finish, finish_hq_run_id
from support.native_probe_transport import NativeProbe


class FinishRetrospectiveReportTests(unittest.TestCase):
    def report(self, required, signals):
        output = io.StringIO()
        result = {"retrospective_required": False,
                  "gate_signals": [{"status": "executed", **signal} for signal in signals],
                  "failures": []}
        with redirect_stdout(output), patch.object(finish, "skill_backlog_notice", return_value=""):
            finish.print_result(Path("unused.json"), required, "Ready", result)
        return output.getvalue()

    def test_console_preserves_order_and_omits_private_gate_evidence(self):
        signals = [{"gate": gate, "signal": status, "evidence": "private"}
                   for gate, status in [("tests", "FAIL"), ("retrospective check", "SUCCESS")]]
        with patch.object(NativeProbe, "request", side_effect=AssertionError):
            text = self.report(["retrospective check"], signals)
        self.assertNotIn("private", text)
        self.assertLess(text.index("gate: tests"), text.index("gate: retrospective check"))

    def test_friction_counts_only_failed_calls_and_reports_unknown_on_invalid_input(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(NativeProbe, "request", side_effect=AssertionError):
            evidence = Path(tmp) / "preflight.json"
            self.assertIn("unavailable", friction_summary(evidence))
            for rows, tail in (('{"status":"FAIL"}\n{"status":"SUCCESS"}\n', "failures=1"),
                               ('{"status":true}\n', "failures=0"), ("{}", "unavailable"), ("{", "unavailable")):
                evidence.with_name("timings.jsonl").write_text(rows, encoding="utf-8")
                self.assertTrue(friction_summary(evidence).endswith(tail))

    def test_hq_signal_batch_declines_to_ordered_python_evidence(self):
        signals = [{"gate": gate, "signal": status, "evidence": "private"}
                   for gate, status in [("b", "SUCCESS"), ("a", "SUCCESS"),
                                        ("b", "SUCCESS"), ("fail", "FAIL")]]
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=None
            ) as probe:
                path = emit_hq_report_for_finish(Path(tmp), {"hq_run_id": "report-tests"}, signals)
            self.assertEqual(json.loads(path.read_text())["evidence"], "b, a")
        batches = [args.args[2] for args in probe.call_args_list if args.args[1] == "hq-finish-from-signals"]
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["signals"],
                         [{"gate": row["gate"], "signal": row["signal"]} for row in signals])

    def test_hq_assembly_decline_preserves_selected_id_and_does_not_repeat_resolution(self):
        unused = "unused-hq-field-must-stay-local"
        cases = [
            ("env", unused, unused, "env", {"env_id": "env"}),
            (None, "pre", unused, "pre", {"preflight_id": "pre"}),
            (None, None, "attempt", "attempt", {"env_id": "attempt"}),
            (None, None, None, "agent", {"origin": "HQ", "agent_id": "agent"}),
            ("../invalid", "pre", "attempt", None, {}),
            (None, "not..safe", "attempt", None, {}),
            (None, None, "../invalid", None, {}),
        ]
        for env_id, pre_id, attempt, expected, fields in cases:
            env = {"MORU_HQ_RUN_ID": env_id, "MORU_HQ_ATTEMPT_RUN_ID": attempt, "other": unused}
            pre = {"hq_run_id": pre_id, "origin": "HQ", "agent_run_id": "agent", "other": unused}
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=None) as probe:
                path = emit_hq_finish_report(project=Path(tmp).resolve(), preflight=pre, passed_gates=[], env=env)
                if not expected:
                    self.assertIsNone(path)
                    probe.assert_not_called()
                    continue
                self.assertEqual(expected, path.stem)
                self.assertEqual(expected, json.loads(path.read_bytes())["runId"])
                self.assertEqual(["hq-finish-assemble", "hq-report-encode", "hq-report-replace"],
                                 [call.args[1] for call in probe.call_args_list])
                self.assertNotIn(unused, repr(probe.call_args_list))
                source = dict.fromkeys(("env_id", "preflight_id", "origin", "agent_id")) | fields
                self.assertEqual(source, probe.call_args_list[0].args[2]["run_source"])
                probe.reset_mock()
                self.assertEqual(expected, finish_hq_run_id(pre, env))
                probe.assert_not_called()

    def test_legacy_or_commit_route_does_not_claim_a_check(self):
        output = self.report(["tests", "review hook"], [])
        self.assertIn("not required by this run", output)
        self.assertNotIn("recorded by", output)

    def test_missing_or_failed_check_is_not_reported_as_recorded(self):
        for signals in ([], [{"gate": "retrospective check", "signal": "FAIL"}]):
            with self.subTest(signals=signals):
                output = self.report(["retrospective check"], signals)
                self.assertIn("no successful check", output)
                self.assertNotIn("recorded by", output)

    def test_successful_check_is_reported(self):
        output = self.report(["retrospective check"],
                             [{"gate": "retrospective check", "signal": "SUCCESS"}])
        self.assertIn("recorded by", output)

    def test_unvalidated_evidence_is_not_reported_as_success(self):
        output = self.report(["retrospective check"], [
            {"gate": "retrospective check", "signal": "SUCCESS"},
            {"gate": "gate evidence policy", "signal": "FAIL"},
        ])
        self.assertIn("no successful check", output)


if __name__ == "__main__":
    unittest.main()
