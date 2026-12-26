from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "figma-handoff"))

import figma_validate
import figma_validation_report
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS, _process_environment


class FigmaValidatePolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_figma_validate_policy_ops(self) -> None:
        for op in (
            "figma-recovery-report",
            "figma-validation-output",
            "figma-validate-cli-policy",
            "figma-validate-classify-problems",
            "figma-validate-coverage-metrics",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_validation_output_isolated_exact_and_absent(self):
        from test_figma_validate import _valid_summary

        op = "figma-recovery-report"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        coverage = figma_validate.coverage_report(_valid_summary())
        coverage["assets"].update(imageFillWithPath=2, imageFillTotal=3, withPath=0, total=0, withFallbackChain=7)
        with (patch.object(figma_validation_report, "bundle_projection", return_value=None),
              patch.object(NativeProbe, "available", return_value=False) as available,
              patch.object(NativeProbe, "request") as probe):
            for problems, code in (([], 0), (["첫", "next", "첫"], 1)):
                available.return_value = False
                probe.reset_mock()
                expected = figma_validation_report.format_report(problems, coverage)
                self.assertEqual(figma_validate.validation_output(problems, coverage), (expected, code))
                probe.assert_not_called()
                available.return_value = True
                reply = {"report": expected, "exit_code": code}
                probe.return_value = reply
                report, status = figma_validate.validation_output(problems, coverage)
                self.assertIs(report, expected)
                self.assertEqual(status, code)
                lines = expected.split("## Fidelity Coverage\n")[1].splitlines()
                self.assertEqual(len(lines), 9)
                self.assertEqual(lines[4:6], ["- Image-fill recovery: 2/3 (66%)",
                                              "- Overall asset recovery: 0/0 (0%), fallback chains 7"])
                probe.assert_called_once_with("--completion-probe", op, {
                    "problems": problems, "coverage_lines": lines[:4] + lines[6:], "recovery": [2, 3, 0, 0, 7],
                })
                for bad in (None, {}, dict(reply, exit_code=1-code), dict(reply, exit_code=bool(code)),
                            dict(reply, report=expected.replace("(66%)", "(67%)")),
                            dict(reply, report=expected.rstrip()), dict(reply, extra=True)):
                    probe.return_value = bad
                    report, status = figma_validate.validation_output(problems, coverage)
                    self.assertEqual((report, status), (expected, code))
                    self.assertIs(type(status), int)
                    self.assertIsNot(report, expected)
            coverage["assets"]["total"] = 2**64
            probe.return_value = None
            report, code = figma_validate.validation_output([], coverage)
            self.assertEqual(probe.call_args.args[1], "figma-validation-output")
            self.assertIn(f"0/{2**64} (0%)", report)
            self.assertEqual(code, 0)

    def test_cli_fallback_preserves_failure_and_print_newline(self):
        from test_figma_validate import _valid_summary

        coverage = figma_validate.coverage_report(_valid_summary())
        with (patch.object(figma_validate, "_probe", None),
              patch.object(figma_validate, "open", mock_open(read_data="{}"), create=True),
              patch.object(figma_validate, "_validate_summary_reference", return_value=["bad"]),
              patch.object(figma_validate, "coverage_report", return_value=coverage),
              patch.object(figma_validation_report, "bundle_projection", return_value=None),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"report": "ok", "exit_code": 0}) as probe,
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(figma_validate.main(["validate", "summary.json"]), 1)
            self.assertEqual(out.getvalue(), figma_validation_report.format_report(["bad"], coverage) + "\n")
            probe.assert_called_once()

    def test_cli_policy_handles_argv_errors_receipt_guards_and_forgeries(self) -> None:
        bad_argv = figma_validate._validate_cli_policy(
            "parse_args", {"argv": ["figma_validate.py"]}, native=False
        )
        self.assertFalse(bad_argv["valid"])
        self.assertEqual(bad_argv["exit_code"], 2)
        self.assertIn("usage: python3 figma_validate.py", bad_argv["stderr"])

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(figma_validate.main(["figma_validate.py"]), 2)
        self.assertEqual(stderr.getvalue(), bad_argv["stderr"])

        ok_argv = figma_validate._validate_cli_policy(
            "parse_args", {"argv": ["figma_validate.py", "/tmp/summary.json"]}, native=False
        )
        self.assertTrue(ok_argv["valid"])
        self.assertEqual(ok_argv["summary_path"], "/tmp/summary.json")

        read_err = figma_validate._validate_cli_policy(
            "read_error", {"error": "No such file"}, native=False
        )
        self.assertEqual(read_err, {"exit_code": 2, "stderr": "ERROR: cannot read summary: No such file\n"})

        self.assertTrue(
            figma_validate._validate_cli_policy(
                "cli_receipt_guard",
                {"receipt": {"code": 1, "stdout": "ok", "stderr": ""}},
                native=False,
            )["valid"]
        )
        self.assertFalse(
            figma_validate._validate_cli_policy(
                "cli_receipt_guard",
                {"receipt": {"code": True, "stdout": "ok", "stderr": ""}},
                native=False,
            )["valid"]
        )
        self.assertFalse(
            figma_validate._validate_cli_policy(
                "loaded_receipt_guard",
                {"receipt": {"report": "# r\n", "code": 2}},
                native=False,
            )["valid"]
        )
        self.assertTrue(
            figma_validate._validate_cli_policy(
                "report_envelope_guard",
                {"rows": ["# Figma Handoff Validation Report\n\n## ✅ No Schema Violations\n\n## Fidelity Coverage\n"]},
                native=False,
            )["valid"]
        )
        self.assertFalse(
            figma_validate._validate_cli_policy(
                "report_envelope_guard", {"rows": ["truncated"]}, native=False
            )["valid"]
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=ok_argv) as req,
        ):
            self.assertEqual(
                figma_validate._validate_cli_policy(
                    "parse_args", {"argv": ["figma_validate.py", "/tmp/summary.json"]}
                ),
                ok_argv,
            )
            req.assert_called_once_with(
                "--completion-probe",
                "figma-validate-cli-policy",
                {"mode": "parse_args", "argv": ["figma_validate.py", "/tmp/summary.json"]},
            )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**bad_argv, "valid": True}),
        ):
            self.assertEqual(
                figma_validate._validate_cli_policy("parse_args", {"argv": ["figma_validate.py"]}),
                bad_argv,
            )

    def test_classify_problems_buckets_and_falls_back_on_decline(self) -> None:
        problems = [
            "missing top-level key: screens",
            "meta.fileKey missing",
            "implementationInventory rendered and excluded node ids overlap: 1:2",
            "flowEdges includes excluded source node id: 1:2",
            "layoutNodes[0].strokeWeight invalid: -1",
            "components[0].componentId missing",
            "unexpected diagnostic",
        ]
        expected = figma_validation_report._classify_problems_policy(problems, native=False)
        self.assertFalse(expected["valid"])
        self.assertEqual(expected["exit_code"], 1)
        self.assertTrue(expected["has_visibility_violation"])
        self.assertEqual(expected["section_header"], "## ❌ Schema Violations (7)")
        self.assertEqual(
            expected["counts"],
            {
                "root": 1,
                "metadata": 1,
                "visibility": 2,
                "layout": 1,
                "components_assets": 1,
                "other": 1,
            },
        )

        clean = figma_validation_report._classify_problems_policy([], native=False)
        self.assertTrue(clean["valid"])
        self.assertEqual(clean["exit_code"], 0)
        self.assertEqual(clean["section_header"], "## ✅ No Schema Violations")

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected, "exit_code": 0}),
        ):
            self.assertEqual(figma_validation_report._classify_problems_policy(problems), expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(figma_validation_report._classify_problems_policy(problems), expected)

    def test_coverage_metrics_projects_percentages_and_anomalies(self) -> None:
        payload = {
            "screens": 1,
            "layout_total": 0,
            "image_fill_with_path": 3,
            "image_fill_total": 4,
            "assets_with_path": 5,
            "assets_total": 8,
            "variables_metadata_available": False,
            "warnings_other": -1,
        }
        expected = figma_validation_report._coverage_metrics_policy(payload, native=False)
        self.assertEqual(
            expected,
            {
                "image_percent": 75,
                "asset_percent": 62,
                "variables_status": "unavailable",
                "has_overlapping_warnings": True,
                "has_empty_layout_for_screens": True,
            },
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(figma_validation_report._coverage_metrics_policy(payload), expected)
            req.assert_called_once_with("--completion-probe", "figma-validate-coverage-metrics", payload)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected, "image_percent": 100}),
        ):
            self.assertEqual(figma_validation_report._coverage_metrics_policy(payload), expected)


if __name__ == "__main__":
    unittest.main()
