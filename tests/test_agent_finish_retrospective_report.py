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
from agent_hq_report import emit_hq_report_for_finish
from support.native_probe_transport import NativeProbe


class FinishRetrospectiveReportTests(unittest.TestCase):
    def report(self, required, signals):
        output = io.StringIO()
        result = {"retrospective_required": False,
                  "gate_signals": [{"status": "executed", **signal} for signal in signals],
                  "failures": []}
        with redirect_stdout(output), patch.object(finish, "skill_backlog_summary", return_value={}):
            finish.print_result(Path("unused.json"), required, "Ready", result)
        return output.getvalue()

    def test_console_sends_one_batch_and_falls_back_on_invalid_reply(self):
        signals = [{"gate": "retrospective check", "signal": "SUCCESS", "evidence": "private"}]
        with patch.object(NativeProbe, "available", return_value=False):
            expected = self.report(["retrospective check"], signals)
        for reply in ({"lines": expected.splitlines()}, {"lines": ["invalid"]}, None):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=reply
            ) as probe:
                self.assertEqual(expected, self.report(["retrospective check"], signals))
            probe.assert_called_once()
            _, operation, dto = probe.call_args.args
            self.assertEqual(operation, "finish-console-report")
            self.assertNotIn("evidence", dto["signals"][0])

    def test_friction_rejects_boolean_count_and_reads_local_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "preflight.json"
            evidence.with_name("timings.jsonl").write_text('{"status":"FAIL"}\n', encoding="utf-8")
            for reply, count in (({"failures": True}, 1), ({"failures": 2}, 2)):
                with patch.object(NativeProbe, "request", return_value=reply) as probe:
                    self.assertTrue(friction_summary(evidence).endswith(f"failures={count}"))
                probe.assert_called_once_with("--completion-probe", "finish-friction-report",
                                              {"path": str(evidence.with_name("timings.jsonl"))})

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
