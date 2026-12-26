"""Validation reporting preserves ordered diagnostics across probe outcomes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_validate as workflow


class ValidationReportTests(unittest.TestCase):
    counts = [1, 2, 3]
    groups = [("Missing workflow references:", ["private.md"])] + [("", [])] * 6 + [
        ("Invalid guidance nodes or frontmatter relations:", ["a", "b"])
    ]
    failure = {"status": 1, "headers": [groups[0][0], groups[-1][0]], "summary": ""}
    success = {
        "status": 0, "headers": [],
        "summary": "OK: 1 workflow references exist; 2 markdown frontmatter blocks and links are valid; "
                   "3 route contracts are valid.",
    }

    def test_exact_replies_and_decline(self):
        for groups, expected in ((self.groups, self.failure), ([("", [])] * 8, self.success)):
            with patch.object(workflow.NativeProbe, "request", return_value=expected):
                self.assertIs(workflow._validation_report(self.counts, groups), expected)
            with patch.object(workflow.NativeProbe, "request", return_value=None):
                self.assertEqual(workflow._validation_report(self.counts, groups), expected)

    def test_wrong_or_incomplete_reports_cannot_hide_failures(self):
        for reply in (self.success, [], {}, dict(self.failure, status=True),
                      dict(self.failure, status=1.0), dict(self.failure, extra=True),
                      dict(self.failure, headers=self.failure["headers"][::-1]),
                      dict(self.failure, summary="unexpected"), dict(self.failure, headers=[])):
            with self.subTest(reply=reply), patch.object(workflow.NativeProbe, "request", return_value=reply):
                result = workflow._validation_report(self.counts, self.groups)
                self.assertIsNot(result, reply)
                self.assertEqual(result, self.failure)

    def test_isolated_transport_only_sends_counts(self):
        output = json.dumps({"schema_version": 1, "result": self.failure}).encode()
        with patch.dict(os.environ, {"AMBIENT_CANARY": "test"}, clear=True), patch.object(
            workflow.NativeProbe, "available", return_value=True
        ), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, b"")) as run:
            self.assertEqual(workflow._validation_report(self.counts, self.groups), self.failure)
        self.assertEqual(run.call_args.args[0][-2:], ["--completion-probe", "workflow-validation-report"])
        self.assertNotIn("AMBIENT_CANARY", run.call_args.kwargs["env"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]),
                         {"counts": self.counts, "failures": [1, 0, 0, 0, 0, 0, 0, 2]})

    def test_missing_binary(self):
        with patch.object(workflow.NativeProbe, "available", return_value=False), patch("subprocess.run") as run:
            self.assertEqual(workflow._validation_report(self.counts, self.groups), self.failure)
            run.assert_not_called()
