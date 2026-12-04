"""Focused DTO and fallback fixtures for workflow_catalog and guided help projections."""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import workflow
import workflow_request
from workflow_catalog import (
    COMMANDS,
    CONCERNS,
    EXECUTION_CONCERNS_REQUIRED_WHEN_INFERRED,
    PLATFORM_CONCERNS,
    PLATFORMS,
    RISK_CONCERNS_REQUIRED_WHEN_INFERRED,
)


class WorkflowCatalogProjectionFixtureTests(unittest.TestCase):
    def test_supported_values_dto_and_fallbacks(self) -> None:
        buf = io.StringIO()
        with patch.object(workflow.NativeProbe, "request", return_value={"text": "NATIVE\n"}) as request:
            with redirect_stdout(buf):
                workflow.print_supported_values()
        self.assertEqual(buf.getvalue(), "NATIVE\n")
        request.assert_called_once_with(
            "--workflow-query-probe",
            "catalog-supported-values",
            {
                "commands": list(COMMANDS),
                "platforms": list(PLATFORMS),
                "concerns": list(CONCERNS),
                "platform_concerns": [key[1] for key in PLATFORM_CONCERNS],
            },
        )

        expected = io.StringIO()
        with patch.object(workflow.NativeProbe, "request", return_value=None):
            with redirect_stdout(expected):
                workflow.print_supported_values()
        expected_text = expected.getvalue()
        self.assertIn("Commands:\n", expected_text)
        self.assertIn("Platforms:\n", expected_text)
        self.assertIn("Concerns:\n", expected_text)

        for bad_reply in (None, {}, {"text": 42}, {"text": "ok", "extra": 1}):
            with self.subTest(reply=bad_reply):
                out = io.StringIO()
                with patch.object(workflow.NativeProbe, "request", return_value=bad_reply):
                    with redirect_stdout(out):
                        workflow.print_supported_values()
                self.assertEqual(out.getvalue(), expected_text)

    def test_supported_values_skips_probe_when_unbounded(self) -> None:
        oversized = {f"cmd-{i}": object() for i in range(257)}
        with patch.object(workflow, "COMMANDS", oversized), patch.object(
            workflow.NativeProbe, "request"
        ) as request:
            out = io.StringIO()
            with redirect_stdout(out):
                workflow.print_supported_values()
            request.assert_not_called()
            self.assertIn("- cmd-0\n", out.getvalue())

    def test_inferred_concern_note_dto_and_fallbacks(self) -> None:
        concerns = ["device-scenario-qa", "blender", "testing", "security"]
        with patch.object(
            workflow_request.NativeProbe, "request", return_value={"note": "NATIVE NOTE"}
        ) as request:
            self.assertEqual(workflow_request.inferred_concern_note(concerns), "NATIVE NOTE")
        request.assert_called_once_with(
            "--workflow-query-probe",
            "catalog-inferred-concern-note",
            {
                "concerns": concerns,
                "risk_required": sorted(RISK_CONCERNS_REQUIRED_WHEN_INFERRED),
                "execution_required": sorted(EXECUTION_CONCERNS_REQUIRED_WHEN_INFERRED),
            },
        )

        with patch.object(workflow_request.NativeProbe, "request", return_value=None):
            expected = workflow_request.inferred_concern_note(concerns)
        self.assertIn("device scenario QA contract", expected)
        self.assertIn("Blender asset pipeline card", expected)
        self.assertIn("`testing`", expected)
        self.assertIn("`security`", expected)

        for bad_reply in (None, {}, {"note": False}, {"note": "x", "extra": True}):
            with self.subTest(reply=bad_reply):
                with patch.object(workflow_request.NativeProbe, "request", return_value=bad_reply):
                    self.assertEqual(workflow_request.inferred_concern_note(concerns), expected)

    def test_inferred_concern_note_skips_probe_on_empty_or_invalid(self) -> None:
        with patch.object(workflow_request.NativeProbe, "request") as request:
            self.assertEqual(workflow_request.inferred_concern_note([]), "")
            self.assertIn("`bad\nname`", workflow_request.inferred_concern_note(["bad\nname"]))
            self.assertIn("`c0`", workflow_request.inferred_concern_note([f"c{i}" for i in range(129)]))
            request.assert_not_called()
