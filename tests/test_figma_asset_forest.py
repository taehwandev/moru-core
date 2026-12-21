"""Offline ancestry lookup across deep and overlapping screen layouts."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_asset_analysis as assets
import figma_summary as summary
from figma_native_probe import _summary_text


def fixture():
    icon = {"id": "٣-４", "name": "Vector", "type": "VECTOR"}
    tree = {"id": "2-2", "componentId": "9-1", "name": "상위", "children": [{"children": [icon]}]}
    for i in range(32):
        tree = {"id": f"7:{i}", "children": [None, tree], "characters": "private"}
    return [icon], {"7:0": tree, "8:1": {"id": "8:1", "children": [icon]}}, {"9:1": "Card"}


class AssetForestTests(unittest.TestCase):
    def test_deep_overlap_maps_screen_keys_in_source_order_in_one_request(self):
        nodes, docs, labels = fixture()
        self.assertIsNone(_summary_text(docs))
        call = summary._asset_candidates_with_fallback
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = call(nodes, docs, labels)
        row, = expected[0]
        self.assertEqual(row["nearestComponentName"], "Card")
        self.assertEqual([item["id"] for item in row["renderFallbackIds"]], ["2:2", "7:1"])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-asset-candidates")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            packet = json.loads(text)
            keys, forest = packet["document_forest"]
            self.assertEqual(keys, list(docs))
            self.assertEqual(forest["roots"], len(keys))
            records = iter(forest["preorder"])

            def read():
                count, item = next(records)
                if count:
                    item["children"] = [read() for _ in range(count)]
                return item

            restored = {key: read() for key in keys}
            self.assertIsNone(next(records, None))
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                rows, groups = call(packet["nodes"], restored, packet["component_labels"])
            result = {"assets_json": json.dumps(rows), "inventory_json": json.dumps(groups)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(call(nodes, docs, labels), expected)
            run.assert_called_once()
        self.assertIs(nodes[0], docs["8:1"]["children"][0])

    def test_decline_and_malformed_reply_preserve_complete_reference(self):
        args = fixture()
        call = summary._asset_candidates_with_fallback
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = call(*args)
        for bad in (None, {"assets_json": "[null]"}, {"assets_json": "{"}):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), \
                 patch.object(assets, "_probe", return_value=bad):
                self.assertEqual(call(*args), expected)
