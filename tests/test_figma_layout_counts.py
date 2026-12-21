"""Offline metric batches must reproduce ordered counts without sending node data."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_layout_analysis as layout
from figma_native_probe import _summary_text


class LayoutCountTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"itemSpacing": 2.675, "layoutMode": "Z", "rectangleCornerRadii": [1, 2, 1, True]},
            {"itemSpacing": 4, "layoutMode": "A", "cornerRadius": 2},
            {"itemSpacing": 4, "layoutMode": "A", "cornerRadius": 2},
            {"itemSpacing": 2.67, "layoutMode": "Z", "cornerRadius": 1},
        ] * 1200
        self.expected = layout._summarize_layout_metrics_reference(self.rows)

    def test_real_transport_keeps_first_occurrence_and_typed_radii(self):
        self.assertIsNone(_summary_text(self.rows))
        self.assertEqual(self.expected["itemSpacing"], [
            {"value": "2.67", "count": 2400}, {"value": "4", "count": 2400}])
        self.assertEqual(self.expected["cornerRadius"][0]["count"], 3600)
        nodes = [dict(row, characters="private", id=str(i)) for i, row in enumerate(self.rows)]

        def reply(cmd, **kwargs):
            self.assertEqual(cmd[-1], "figma-layout-metrics")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            data = json.loads(text)
            self.assertEqual(len(data["templates"]), 3)
            self.assertEqual(data["order"], [0, 1, 1, 2] * 1200)
            expanded = [data["templates"][index] for index in data["order"]]
            self.assertEqual(json.dumps(expanded, sort_keys=True), json.dumps(self.rows, sort_keys=True))
            result = {"metrics_json": json.dumps(self.expected), "observations": len(expanded)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(cmd, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_layout_metrics_reference", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(nodes), self.expected)
        run.assert_called_once()

    def test_templates_distinguish_equal_python_values_and_decline_bad_shapes(self):
        rows = [{"itemSpacing": v, "rectangleCornerRadii": [0, v, 1, 2]}
                for v in (True, 1, 1.0)] * 1400
        batch = layout._metric_batch(rows)
        self.assertEqual(batch["order"], [0, 1, 2] * 1400)
        self.assertEqual(len(batch["templates"]), 3)
        rows[-1]["rectangleCornerRadii"] = [1, [], 2, 3]
        self.assertIs(layout._metric_batch(rows), rows)
        unique = [{"itemSpacing": i} for i in range(12000)]
        self.assertIs(layout._metric_batch(unique), unique)
        small = self.rows[:2]
        self.assertIs(layout._metric_batch(small), small)

    def test_malformed_or_missing_counts_restore_the_whole_reference(self):
        receipt = {"observations": len(self.rows), "metrics_json": json.dumps(self.expected)}
        for invalid in (None, {"metrics": {}}, dict(receipt, observations=True),
                        dict(receipt, observations=len(self.rows) - 1),
                        dict(receipt, metrics_json="{"), dict(receipt, metrics_json="{}"),
                        dict(receipt, metrics_json='{"itemSpacing":[{"value":"4","count":4801}]}')):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), \
                 patch.object(layout, "_probe", return_value=invalid) as probe:
                self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(self.rows), self.expected)
                probe.assert_called_once()
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}), \
             patch.object(layout, "_metric_batch", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(self.rows), self.expected)
