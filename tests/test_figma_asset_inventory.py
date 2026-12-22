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
    def test_individual_names_and_interleaved_keys_keep_first_metadata_and_ranking(self):
        rows = [dict(id=f"1:{i}", type="VECTOR", name=f" Vector {i} ", dedupKey="abc"[i % 3],
                     nearestComponentName=f"Private {i}", imageRefs=[f"ref{i}"]) for i in range(7900)]
        rows[0].update(id="", name="확인")
        rows[3]["name"] = "Later"
        rows[1]["nearestComponentName"] = ""
        for row in rows[2::3]:
            row.pop("nearestComponentName")
        expected = assets._build_asset_inventory_reference(rows)
        self.assertEqual([x["name"] for x in expected], ["확인", "Private 4", " Vector 2 "])
        groups = [[list(range(i, len(rows), 3)), 0 if i == 0 else None, (0, 4, None)[i], i]
                  for i in range(3)]

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-asset-inventory")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet, {"occurrences": [
                [r["dedupKey"], r["name"], int(bool(r["id"])) + 2 * bool(r.get("nearestComponentName"))]
                for r in rows]})
            body = json.dumps({"schema_version": 1, "result": {"groups": groups}}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(assets, "_build_asset_inventory_reference", side_effect=AssertionError("fallback")):
            self.assertEqual(assets.AssetAnalysis.build_asset_inventory(rows), expected)
            run.assert_called_once()

    def test_incomplete_ranked_groups_or_wrong_name_provenance_fall_back_atomically(self):
        rows = [dict(id=str(i), name=name, dedupKey=key, nearestComponentName=str(i))
                for i, (name, key) in enumerate([("Vector", "b"), ("Save", "b"), ("Search", "a")])]
        expected = assets._build_asset_inventory_reference(rows)
        left, right = [[0, 1], 1, 0, 0], [[2], 2, 2, 2]
        for groups in ([right, left], [left], [left, left], [[[1, 0], 1, 0, 0], right],
                       [[[0, True], 1, 0, 0], right], [[[0, 1], 0, 0, 0], right],
                       [[[0, 1], None, 0, 0], right], [[[0, 1], 1, 1, 0], right],
                       [[[0, 1], 1, 0, False], right], [[[0, 3], 1, 0, 0], right]):
            with self.subTest(groups=groups), patch.object(assets, "_probe", return_value={"groups": groups}), \
                 patch.object(assets, "_build_asset_inventory_reference", return_value=expected) as fallback:
                self.assertEqual(assets.AssetAnalysis.build_asset_inventory(rows), expected)
                fallback.assert_called_once_with(rows)

    def test_distinct_metadata_over_visit_budget_does_not_dispatch(self):
        rows = [dict(id=str(i), name=f"Vector {i}", dedupKey="a") for i in range(8000)]
        expected = assets._build_asset_inventory_reference(rows)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            self.assertEqual(assets.AssetAnalysis.build_asset_inventory(rows), expected)
            run.assert_not_called()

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
