"""Oversized layout verification uses one guarded batch or the original summary."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_summary_validate as schema
import figma_validate as cli
from figma_coverage import coverage_report
from figma_native_probe import _summary_text, _validation_payload


def summary():
    node = {"id": "1:2", "type": "FRAME", "effectiveVisible": True, "opacity": 0,
            "rotation": 0, "absoluteRenderBounds": {}, "constraints": False,
            "renderedPaints": {"fills": [{"type": "SOLID", "hex": "#FFFFFF"}]},
            "componentProperties": {"ignored": list(range(32000))}}
    return {"schemaVersion": 4, "layoutNodes": [node, None, {"id": "", "visible": 1}],
            "implementationInventory": {"renderedNodeIds": ["1:2"], "excludedNodes": []}}


class ValidationRows(unittest.TestCase):
    def test_large_worklists_keep_indices_leaks_and_coverage_in_both_callers(self):
        large = "private" * 160000
        data = {
            "schemaVersion": 4, "layoutNodes": [],
            "implementationInventory": {"renderedNodeIds": [], "excludedNodes": [
                {"id": "1:2", "reasons": ["hidden"]}]},
            "flowEdges": [0, {"fromNodeId": "1:2", "toName": large}],
            "flowInteractions": [None, {"fromNodeId": [large]}, {"fromNodeId": "1:2", "rawAction": large}],
            "textStyles": [None, {"fontSize": False, "examples": large}, {}, {"fontSize": -1.5}],
            "componentBlueprints": [None, {"componentId": "c", "structure": [large]}, {"structure": {}}],
            "textRuns": [{"text": large}, None], "effects": [{"layers": large}],
        }
        expected = schema._validate_summary_reference(data)
        self.assertIn("flowInteractions[1].fromNodeId is not a string id", expected)
        self.assertIn("flowEdges includes excluded source node id: 1:2", expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["layout_text"]
            self.assertNotIn("private", text)
            rest, rows, sections = json.loads(text)
            self.assertEqual(rows, [])
            self.assertFalse(rest.keys() & sections.keys())
            rest["layoutNodes"] = rows
            for key, column in sections.items():
                if key in ("textRuns", "effects"):
                    rest[key] = [None] * column
                elif key == "componentBlueprints":
                    rest[key] = [None if row is None else {"componentId": row[0],
                                 "structure": [] if row[1] else None} for row in column]
                elif key == "textStyles":
                    rest[key] = [None if row is None else {"fontSize": row[0]} for row in column]
                else:
                    rest[key] = [{"fromNodeId": value} for value in column]
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
        self.assertEqual(run.call_count, 2)
        self.assertIs(data["textRuns"][0]["text"], large)

    def test_combined_budget_and_required_diagnostic_values_decline_without_truncation(self):
        data = summary()
        data["textRuns"] = [None] * 32000
        self.assertIsNone(_validation_payload(data))
        data["textRuns"] = []
        data["textStyles"] = [{"fontSize": "x" * (1024 * 1024)}]
        self.assertIsNone(_validation_payload(data))

    def test_long_valid_text_preserves_layout_mask_and_declined_response_uses_original(self):
        data = {"layoutNodes": [{"id": "1:2", "type": None, "effectiveVisible": True}],
                "textRuns": [{"text": "가" * 200000}], "effects": [None],
                "flowInteractions": "invalid"}
        rest, rows, sections = json.loads(_validation_payload(data)["layout_text"])
        self.assertEqual(rest, {"flowInteractions": "invalid"})
        self.assertEqual(rows, [[19, "1:2", None, True]])
        self.assertEqual(sections, {"textRuns": 1, "effects": 1})
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertIsNone(cli._native_loaded_report(data))
            self.assertEqual(run.call_count, 2)

    def test_both_callers_keep_order_visibility_and_report_fields(self):
        data = summary()
        self.assertIsNone(_summary_text(data))
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            coverage = coverage_report(data)
            report = cli.format_report(expected, coverage)

        def reply(command, **kwargs):
            payload = json.loads(kwargs["input"])
            self.assertNotIn("text", payload)
            rest, rows = json.loads(payload["layout_text"])
            self.assertNotIn("ignored", payload["layout_text"])
            # Decode the wire independently of the encoder, including missing vs null.
            fields = ("id", "type", "visible", "opacity", "effectiveVisible", "visibilityReasons",
                      "renderedPaints", "strokeWeight", "absoluteBoundingBox", "rotation",
                      "absoluteRenderBounds", "constraints")
            rest["layoutNodes"] = [None if row is None else dict(zip(
                [key for i, key in enumerate(fields) if row[0] & (1 << i)], row[1:]
            )) for row in rows]
            self.assertEqual(schema._validate_summary_reference(rest), expected)
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(coverage_report(rest), coverage)
            result = ({"problems": expected} if command[-1] == "figma-summary-schema"
                      else {"report": report, "code": 1})
            response = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, response, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(cli._native_loaded_report(data), (report, 1))
        self.assertEqual(run.call_count, 2)
        self.assertIn("componentProperties", data["layoutNodes"][0])

    def test_decline_malformed_receipt_and_over_budget_use_full_reference(self):
        data = summary()
        expected = schema._validate_summary_reference(data)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            for result in (None, {"problems": [False]}):
                response = json.dumps({"schema_version": 1, "result": result}).encode()
                run.return_value = subprocess.CompletedProcess([], 0, response, b"")
                self.assertEqual(schema.validate_summary(data), expected)
            self.assertEqual(run.call_count, 2)
            data["layoutNodes"][0]["id"] = "x" * (1024 * 1024)
            self.assertEqual(schema.validate_summary(data), schema._validate_summary_reference(data))
            self.assertEqual(run.call_count, 2)
