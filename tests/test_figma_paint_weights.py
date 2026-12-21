"""Offline checks of repeated paint templates at the real transport boundary."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_color_analysis as color
import figma_native_probe as probe


def intercept(callback, response):
    sent = []

    def reply(command, **kwargs):
        sent.append((command[-1], json.loads(json.loads(kwargs["input"])["text"])))
        body = json.dumps({"schema_version": 1, "result": response}).encode()
        return subprocess.CompletedProcess(command, 0, body, b"")

    with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
         patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply):
        return callback(), sent


class PaintWeights(unittest.TestCase):
    def test_combined_batch_keeps_binding_priority_gradient_order_and_effect_deferral(self):
        solid = {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}
        gradient = {"type": "GRADIENT_LINEAR", "gradientStops": [{"position": 0.25}]}
        first = {"name": "가", "fills": [gradient, solid], "boundVariables": {"fills": [None, "v"]},
                 "effects": [{"type": "LAYER_BLUR", "radius": 2}]}
        second = {"name": "B", "background": [gradient], "backgroundColor": solid["color"],
                  "boundVariableIds": {"background": "w"}}
        nodes = [first, second, first] * 600
        labels = {"collections": [{"id": "k", "name": "Palette"}],
                  "variables": [{"id": "v", "collectionId": "k", "name": "One"}, {"id": "w", "name": "Two"}]}
        colors = color._summarize_colors(nodes, labels)
        gradients = color._summarize_gradients(nodes)
        effects = color._summarize_effects(nodes)
        self.assertEqual(colors[0]["boundVariableNames"], ["Palette/One", "Two"])
        self.assertEqual(gradients[0]["sources"], ["가 (fills)", "B (background)"])
        self.assertEqual([rows[0]["count"] for rows in (colors, gradients, effects)], [1800, 1800, 1200])
        receipt = {"colors_json": json.dumps(colors), "gradients_json": json.dumps(gradients),
                   "effects_json": json.dumps(effects)}
        run = lambda: color.ColorAnalysis.summarize_paint_effect_candidates(nodes, labels)
        with patch.object(color, "_summarize_colors", side_effect=AssertionError("unexpected fallback")):
            actual, sent = intercept(run, receipt)
            self.assertEqual(actual, (colors, gradients, effects))
            self.assertEqual(sent, [("figma-paint-candidates", {
                "nodes": ["paint-templates", [first, second], [0, 1, 0] * 600], "variables": labels})])
            deferred, _ = intercept(run, dict(receipt, effects_json=None))
            self.assertEqual(deferred, (colors, gradients, None))
        self.assertEqual(intercept(run, None)[0], (colors, gradients, None))

    def test_standalone_color_and_gradient_routes_share_weights_and_decline_unsafe_labels(self):
        node = {"name": "A", "fills": [{"type": "GRADIENT_RADIAL"},
                                       {"type": "SOLID", "color": {"r": 0, "g": 0, "b": 1}}]}
        nodes = [node] * 1700
        batch = ["paint-templates", [node], [0] * len(nodes)]
        labels = {"collections": [], "variables": []}
        for kind, run, expected, packet in [
            ("solid-colors", lambda: color.ColorAnalysis.summarize_colors(nodes, labels),
             color._summarize_colors(nodes, labels), {"nodes": batch, "variables": labels}),
            ("gradients", lambda: color.ColorAnalysis.summarize_gradients(nodes),
             color._summarize_gradients(nodes), batch),
        ]:
            actual, sent = intercept(run, {"result_json": json.dumps(expected)})
            self.assertEqual(actual, expected)
            self.assertEqual(sent, [("figma-bundle-projection", [kind, packet])])
        huge = {"variables": [{"id": "x", "name": "x" * (1024 * 1024)}]}
        result, sent = intercept(lambda: color.ColorAnalysis.summarize_paint_effect_candidates(nodes, huge), None)
        self.assertEqual(sent, [])
        self.assertEqual(result, (color._summarize_colors(nodes, huge), color._summarize_gradients(nodes), None))

    def test_effect_weights_keep_distinct_names_and_original_order(self):
        blur = {"type": "LAYER_BLUR", "radius": 2.5}
        templates = [{"name": str(i), "effects": [blur, blur, {"visible": False}]} for i in range(7)]
        nodes = templates * 300
        expected = color._summarize_effects(nodes)
        self.assertEqual(expected[0]["count"], 4200)
        self.assertEqual(expected[0]["sources"], ["0", "1", "2", "3", "4"])
        self.assertIsNone(probe._summary_text(["effects", nodes]))
        with patch.object(color, "_summarize_effects", side_effect=AssertionError("unexpected fallback")):
            actual, sent = intercept(lambda: color.ColorAnalysis.summarize_effects(nodes),
                                     {"result_json": json.dumps(expected)})
        self.assertEqual(actual, expected)
        self.assertEqual(sent, [("figma-bundle-projection", [
            "effects", ["paint-templates", templates, list(range(7)) * 300]])])

    def test_decline_preserves_exception_and_over_budget_never_spawns(self):
        bad = {"type": "DROP_SHADOW", "offset": None, "ignored": "x" * 4096}
        nodes = [{"effects": [bad]}] * 300
        with self.assertRaises(AttributeError):
            intercept(lambda: color.ColorAnalysis.summarize_effects(nodes), None)
        nodes = [{"effects": [{"type": "BLUR", "raw": "x" * (1024 * 1024)}]}] * 2
        actual, sent = intercept(lambda: color.ColorAnalysis.summarize_effects(nodes), None)
        self.assertEqual(actual, color._summarize_effects(nodes))
        self.assertEqual(sent, [])

    def test_distinct_json_types_and_normal_packets(self):
        nodes = [{"effects": [{"radius": v}]} for v in [True, 1, 1.0, -0.0, 0.0]]
        self.assertIsNone(probe._paint_templates(nodes))
        self.assertEqual(probe._paint_templates(nodes * 2)[2], list(range(5)) * 2)
        self.assertIsNone(probe._paint_templates([{}, {"effects": [float("nan")]}]))
        self.assertIsNone(probe._paint_templates([{}] * 32001))
        result, sent = intercept(lambda: color.ColorAnalysis.summarize_effects(nodes), None)
        self.assertEqual(result, color._summarize_effects(nodes))
        self.assertEqual(sent, [("figma-bundle-projection", ["effects", nodes])])
