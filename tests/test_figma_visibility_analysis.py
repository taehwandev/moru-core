from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_layout_analysis as layout
from figma_visibility_analysis import VisibilityAnalysis, _build_inventory_reference


def read_inventory(command, **kwargs):
    if command[-1] != "figma-visibility-inventory":
        raise AssertionError(command[-1])
    rows = json.loads(json.loads(kwargs["input"])["text"])["visibility_rows"]
    nodes = []
    for node_id, visible, *details in rows:
        node = {"id": node_id, "effectiveVisible": visible}
        if visible is False:
            node["name"], node["type"], node["visibilityReasons"] = details
        elif details:
            raise AssertionError("unexpected metadata")
        nodes.append(node)
    result = {"inventory_json": json.dumps(_build_inventory_reference(nodes))}
    body = json.dumps({"schema_version": 1, "result": result}).encode()
    return subprocess.CompletedProcess(command, 0, body, b"")


class VisibilityAnalysisTests(unittest.TestCase):
    def test_wide_layout_decline_still_partitions_the_full_inventory_once(self):
        docs = [dict(id=f"1:{i}", name="hidden" if i % 8 == 0 else "unused",
                     type="FRAME", visible=i % 8 != 0, layoutMode="VERTICAL",
                     rotation=0, itemSpacing=2, opacity=1) for i in range(4000)]
        rows = layout._summarize_layout_nodes_reference(docs)
        expected = _build_inventory_reference(rows)
        self.assertEqual(len(expected["excludedNodes"]), 500)
        self.assertEqual(expected["excludedNodes"][-1]["reasons"], ["self.visible=false"])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=read_inventory) as run, \
             patch("figma_visibility_analysis._build_inventory_reference", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.layout_snapshot(docs), (rows, expected, [], None))
            run.assert_called_once()
            self.assertNotIn("unused", run.call_args.kwargs["input"].decode())

    def test_duplicate_anonymous_and_non_boolean_rows_keep_exact_order(self):
        large = "unused" * 180000
        rows = [{"id": "z", "name": large, "effectiveVisible": True}, {"id": "z", "effectiveVisible": True},
                {"id": "x", "effectiveVisible": 1}, {"id": "x", "effectiveVisible": 0},
                {"id": "", "effectiveVisible": False}, {"effectiveVisible": False},
                {"id": "z", "name": "숨김", "type": None, "effectiveVisible": False, "visibilityReasons": ["self"]},
                {"id": "z", "effectiveVisible": False}, {"id": "a", "effectiveVisible": False,
                "name": None, "visibilityReasons": None}]
        expected = _build_inventory_reference(rows)
        self.assertEqual(expected["renderedNodeIds"], ["z", "z"])
        self.assertEqual([row["reasons"] for row in expected["excludedNodes"]], [["self"], [], None])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=read_inventory) as run:
            self.assertEqual(VisibilityAnalysis.build_inventory(rows), expected)
            run.assert_called_once()
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 0, b'{"schema_version":1,"result":{"inventory_json":"{}"}}', b"")
            self.assertEqual(VisibilityAnalysis.build_inventory(rows), expected)
            self.assertEqual(run.call_count, 2)
            rows[-1]["visibilityReasons"] = [large]
            self.assertEqual(VisibilityAnalysis.build_inventory(rows), _build_inventory_reference(rows))
            self.assertEqual(run.call_count, 2)
        self.assertIs(rows[0]["name"], large)

    def test_over_budget_and_python_override_do_not_launch_a_probe(self):
        rows = [{"id": "a", "effectiveVisible": True}] * 11000
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            self.assertEqual(VisibilityAnalysis.build_inventory(rows), _build_inventory_reference(rows))
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(VisibilityAnalysis.build_inventory(rows[:8000]), _build_inventory_reference(rows[:8000]))
            run.assert_not_called()

    def test_visibility_reasons_distinguish_self_and_ancestor(self) -> None:
        hidden = {"id": "1:9", "visible": False}
        transparent = {"id": "1:11", "opacity": 0}

        self.assertEqual(VisibilityAnalysis.own_reasons(hidden), ["self.visible=false"])
        self.assertEqual(
            VisibilityAnalysis.ancestor_reasons(hidden, "1:9"),
            ["ancestor:1:9.visible=false"],
        )
        self.assertEqual(VisibilityAnalysis.own_reasons(transparent), ["self.opacity=0"])

    def test_rendered_paints_keep_exact_solid_alpha_and_gradient_stops(self) -> None:
        paints = VisibilityAnalysis.rendered_paints(
            {
                "fills": [
                    {
                        "type": "SOLID",
                        "opacity": 0.5,
                        "color": {"r": 1, "g": 0, "b": 0, "a": 0.5},
                    }
                ],
                "strokes": [
                    {
                        "type": "GRADIENT_LINEAR",
                        "gradientHandlePositions": [{"x": 0, "y": 0}, {"x": 1, "y": 1}],
                        "gradientStops": [
                            {"position": 0, "color": {"r": 1, "g": 1, "b": 1, "a": 0.45}},
                            {"position": 1, "color": {"r": 1, "g": 1, "b": 1, "a": 0.05}},
                        ],
                    }
                ],
            }
        )

        self.assertEqual(paints["fills"][0]["hex"], "#FF000040")
        self.assertEqual(
            [stop["hex"] for stop in paints["strokes"][0]["gradient"]["stops"]],
            ["#FFFFFF73", "#FFFFFF0D"],
        )

    def test_inventory_partitions_rendered_and_excluded_nodes(self) -> None:
        inventory = VisibilityAnalysis.build_inventory(
            [
                {"id": "1:1", "effectiveVisible": True},
                {
                    "id": "1:2",
                    "name": "HiddenFilter",
                    "type": "INSTANCE",
                    "effectiveVisible": False,
                    "visibilityReasons": ["self.visible=false"],
                },
            ]
        )

        self.assertEqual(inventory["renderedNodeIds"], ["1:1"])
        self.assertEqual(inventory["excludedNodes"][0]["id"], "1:2")


if __name__ == "__main__":
    unittest.main()
