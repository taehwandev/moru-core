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
import workflow_output
import workflow_request
from workflow_catalog import (
    COMMANDS,
    CONCERNS,
    EXECUTION_CONCERNS_REQUIRED_WHEN_INFERRED,
    PLATFORM_CONCERNS,
    PLATFORMS,
    RISK_CONCERNS_REQUIRED_WHEN_INFERRED,
)
from workflow_gate_policy import skill_feedback_policy
from workflow_parallel import parallel_execution_plan


class WorkflowGuidedSectionsFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.route = {
            "skill_feedback": skill_feedback_policy("feature"),
            "parallel_execution": parallel_execution_plan("feature", ["tests"]),
        }

    def render(self) -> str:
        output = io.StringIO()
        with redirect_stdout(output):
            workflow_output._print_guided_sections(self.route)
        return output.getvalue()

    def test_sections_are_dispatched_once_in_existing_render_order(self) -> None:
        with patch.object(workflow_output.NativeProbe, "request", return_value={"text": "Native sections\n"}) as request:
            self.assertEqual(self.render(), "Native sections\n")
        request.assert_called_once()
        protocol, operation, payload = request.call_args.args
        self.assertEqual((protocol, operation), ("--workflow-query-probe", "guided-sections-markdown"))
        self.assertEqual(set(payload), {"skill_feedback", "parallel_execution"})
        self.assertIsInstance(payload["parallel_execution"], dict)
        self.assertIsInstance(payload["skill_feedback"], dict)

    def test_declined_batch_preserves_both_python_sections(self) -> None:
        with patch.object(workflow_output.NativeProbe, "request", return_value={"text": False}):
            text = self.render()
        self.assertLess(text.index("## Retrospective Check"), text.index("## Parallel Execution"))

    def test_bad_input_stays_python(self) -> None:
        self.route["skill_feedback"]["candidate_threshold"] = -1
        with patch.object(workflow_output.NativeProbe, "request") as request:
            self.assertIn("`-1` occurrence", self.render())
        request.assert_not_called()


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
