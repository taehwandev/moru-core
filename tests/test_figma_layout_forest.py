"""Offline layout traversal transport and rollback on deeply nested frames."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_layout_analysis as layout
from figma_native_probe import _summary_text
from figma_summary import _layout_sources
from figma_visibility_analysis import _build_inventory_reference


def nested(depth):
    leaf = {"id": "1-2", "name": "Label", "itemSpacing": 0.002, "characters": "private"}
    node = leaf
    for index in range(depth):
        node = {"id": f"9:{index}", "children": [None, node]}
    return [node, {"id": "3:1", "visible": False, "children": [leaf]}], leaf


class LayoutForestTests(unittest.TestCase):
    def test_deep_snapshot_crosses_transport_once_without_losing_overlap_or_paths(self):
        docs, leaf = nested(40)
        rows = layout._summarize_layout_nodes_reference(docs)
        paths = [[0] + [1] * i for i in range(41)] + [[1]]
        inventory = _build_inventory_reference(rows)
        self.assertIsNone(_summary_text(docs))
        self.assertEqual(rows[-2]["visibilityReasons"], ["ancestor:3:1.visible=false"])
        receipt = dict(layout_nodes_json=json.dumps(rows), inventory_json=json.dumps(inventory),
                       source_paths_json=json.dumps(paths), metrics_json="{}")

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-nodes")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            packet = json.loads(text)
            self.assertTrue(packet["sourcePaths"] and packet["includeMetrics"])
            forest = packet["documents"]
            self.assertEqual(forest["roots"], 2)
            records = iter(forest["preorder"])

            def read():
                count, row = next(records)
                if count:
                    row["children"] = [read() for _ in range(count)]
                return row

            decoded = [read() for _ in range(2)]
            self.assertIsNone(next(records, None))
            self.assertEqual(layout._summarize_layout_nodes_reference(decoded), rows)
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            result = layout.LayoutAnalysis.layout_snapshot(docs)
        run.assert_called_once()
        self.assertEqual(result, (rows, inventory, paths, {}))
        selected, names = _layout_sources(docs, paths, rows, set(inventory["renderedNodeIds"]))
        self.assertEqual(names["1:2"], "Label")
        self.assertNotIn(leaf, selected)
        self.assertIs(docs[1]["children"][0], leaf)

    def test_standalone_decline_and_malformed_reply_restore_python(self):
        docs, _ = nested(32)
        expected = layout._summarize_layout_nodes_reference(docs)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}):
            for receipt in (None, {"layout_nodes_json": "{"}, {"layout_nodes_json": "[null]"}):
                with patch.object(layout, "_probe", return_value=receipt) as probe:
                    self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)
                    self.assertEqual(probe.call_args.args[1]["roots"], 2)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertIs(layout._layout_documents(docs), docs)
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)

    def test_depth_and_invalid_children_do_not_truncate(self):
        docs, leaf = nested(128)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}):
            self.assertIsNotNone(_summary_text(layout._layout_documents(docs)))
            leaf["children"] = [{}]
            self.assertIs(layout._layout_documents(docs), docs)
            leaf["children"] = 1
            self.assertIs(layout._layout_documents(docs), docs)
            with self.assertRaises(TypeError):
                layout.LayoutAnalysis.summarize_layout_nodes(docs)
