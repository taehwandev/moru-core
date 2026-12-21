"""Offline inventory batches for repeated illustrations across screens."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_asset_analysis as assets
from figma_native_probe import _summary_text


def repeated():
    rows = []
    for index in range(3600):
        generic = index % 2 == 0
        row = {"id": f"1:{index}", "name": "Vector", "dedupKey": "b" if generic else "a",
               "type": "VECTOR", "imageRefs": ["ref"], "nearestComponentName": "Button"}
        rows.append(row)
    # Metadata changes within a single group. A missing ID still supplies a name.
    rows.insert(4, dict(rows[1], id="", name="확인", imageRefs=["other"], nearestComponentName="Other"))
    rows[-1] = dict(rows[-1], name="Later")
    return rows


class AssetInventoryTests(unittest.TestCase):
    def test_group_names_ties_and_interleaved_ids_across_shared_templates(self):
        candidates = repeated()
        self.assertIsNone(_summary_text(candidates))
        expected = assets._build_asset_inventory_reference(candidates)
        self.assertEqual([row["name"] for row in expected], ["확인", "Button"])
        self.assertEqual([row["usageCount"] for row in expected], [1800, 1800])
        self.assertEqual(expected[0]["nearestComponentName"], "Button")
        self.assertEqual(expected[0]["imageRefs"], ["ref"])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-asset-inventory")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(set(packet), {"templates", "order", "ids"})
            self.assertEqual(len(packet["templates"]), 4)
            decoded = [dict(packet["templates"][slot], id=node)
                       for slot, node in zip(packet["order"], packet["ids"])]
            self.assertEqual(decoded, candidates)
            result = {"assets_json": json.dumps(assets._build_asset_inventory_reference(decoded))}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(assets.AssetAnalysis.build_asset_inventory(candidates), expected)
            run.assert_called_once()

    def test_reordered_reply_and_unsupported_rows_use_whole_inventory_fallback(self):
        candidates = repeated()
        expected = assets._build_asset_inventory_reference(candidates)
        broken = [dict(expected[0], nodeIds=expected[0]["nodeIds"][::-1]), expected[1]]
        result = {"assets_json": json.dumps(broken)}
        body = json.dumps({"schema_version": 1, "result": result}).encode()
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, body, b"")
            self.assertEqual(assets.AssetAnalysis.build_asset_inventory(candidates), expected)
            run.assert_called_once()
            for change in ({"dedupKey": ""}, {"name": False}, {"imageRefs": [1]}):
                altered = [dict(candidates[0], **change), *candidates[1:]]
                self.assertEqual(assets.AssetAnalysis.build_asset_inventory(altered),
                                 assets._build_asset_inventory_reference(altered))
            run.assert_called_once()
