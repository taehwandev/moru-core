"""Exercise paired and standalone offline text projections at the transport boundary."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_color_analysis as color
import figma_layout_analysis as layout
import figma_native_probe as bridge
from figma_summary import _summary_text_rows


class TextBlockTests(unittest.TestCase):
    def setUp(self):
        text = "a" * 125 + "한🙂" * 16500 + "end"
        ids = [0] * 125 + [1] * 33000 + [2] * 3
        self.nodes = [{"id": "3-4", "type": "TEXT", "style": {"fontSize": 12},
                       "characters": text, "characterStyleOverrides": ids,
                       "styleOverrideTable": {"1": {"fontWeight": 600}, "2": {"fontWeight": 900}}},
                      {"id": "5-6", "type": "TEXT", "characters": "ab", "style": {},
                       "characterStyleOverrides": [1, 0], "styleOverrideTable": {"1": {}}}]
        self.styles = color._summarize_text_styles_reference(self.nodes)
        self.runs = layout._summarize_text_runs_reference(self.nodes)

    def test_both_callers_share_a_lossless_wire_shape_and_keep_source_arrays(self):
        self.assertIsNone(bridge._summary_text(self.nodes))
        self.assertEqual([row["text"] for row in self.runs], ["한🙂" * 16500, "end", "a"])
        self.assertEqual(self.runs[0]["range"], {"start": 125, "end": 33125})
        original = self.nodes[0]["characterStyleOverrides"]

        def reply(cmd, **kwargs):
            packed = json.loads(json.loads(kwargs["input"])["text"])
            nodes = packed["blockedNodes"]
            ids = nodes[0]["characterStyleOverrides"]
            self.assertLess(len(ids["blocks"]), 6)
            nodes[0]["characterStyleOverrides"] = [
                key for index in ids["order"] for key in ids["blocks"][index]]
            self.assertEqual(nodes, self.nodes)
            if cmd[-1] == "figma-text-styles":
                result = {"rows_json": json.dumps(self.styles), "runs_json": json.dumps(self.runs)}
            else:
                self.assertEqual(cmd[-1], "figma-text-runs")
                result = {"rows_json": json.dumps(self.runs)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(cmd, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_text_runs_reference", side_effect=AssertionError), \
             patch.object(color, "_summarize_text_styles_reference", side_effect=AssertionError):
            self.assertEqual(_summary_text_rows(self.nodes), (self.styles, self.runs))
            run.assert_called_once()
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(self.nodes), self.runs)
            self.assertEqual(run.call_count, 2)
        self.assertIs(original, self.nodes[0]["characterStyleOverrides"])

    def test_declined_and_corrupt_receipts_keep_reference_slices(self):
        for code, body in ((125, b""), (0, b'{"schema_version":1,"result":{"rows_json":"["}}')):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                 patch.object(Path, "is_file", return_value=True), \
                 patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, body, b"")) as run:
                self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(self.nodes), self.runs)
                run.assert_called_once()

    def test_ambiguous_shapes_and_oversized_escaped_text_stay_local(self):
        for key in (True, -1, 1.0, 2**32, "1", {}):
            self.nodes[0]["characterStyleOverrides"][1] = key
            self.assertIsNone(bridge._blocked_text(self.nodes))
        self.nodes[0]["characterStyleOverrides"][1] = 0
        self.nodes[0]["characters"] = "short"
        self.assertIsNone(bridge._blocked_text(self.nodes))
        self.nodes[0].update(characters="x" * 33000, characterStyleOverrides=list(range(33000)))
        self.assertIsNone(bridge._blocked_text(self.nodes))
        self.nodes[0].update(characters="🙂" * 100000, characterStyleOverrides=[1] * 100000)
        self.assertIsNone(bridge._blocked_text(self.nodes))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}), \
             patch.object(bridge, "_blocked_text", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(self.nodes),
                             layout._summarize_text_runs_reference(self.nodes))
