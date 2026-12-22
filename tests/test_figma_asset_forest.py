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
    def test_distinct_geometry_splits_without_rebuilding_the_parent_map_in_python(self):
        nodes = [dict(id=f"1-{i}", name=f"title {i}", type="TEXT", size={"x": i, "y": 10},
                      opacity=.9) for i in range(4096)]
        nodes[2].update(type="VECTOR")
        nodes[2049].update(fills=[{"type": "IMAGE", "imageRef": "photo"}])
        nodes[-1].update(id="1:2", type="BOOLEAN_OPERATION")
        docs = {"s": {"id": "s", "children": [
            dict(id="q", name="상위", componentId="9-1", children=nodes[:2048]),
            dict(id="p", name="Next", componentId="9-2", children=nodes[2048:])]}}
        labels = {"9:1": "First", "9:2": "Second"}
        call = summary._asset_candidates_with_fallback
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = call(nodes, docs, labels)
        ids = ["1:2", "1:2049", "1:2"]
        self.assertEqual([row["nearestComponentName"] for row in expected[0]], ["First", "Second", "First"])
        self.assertIsNone(_summary_text(nodes))
        seen, contexts = [], []

        def reply(command, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["text"])
            if command[-1] == "figma-asset-inventory":
                result = {"assets_json": json.dumps(expected[1])}
            elif type(packet) is list:
                seen.extend(packet)
                result = {"assets_json": json.dumps(assets._summarize_asset_candidates_reference(packet))}
            else:
                contexts.append(packet)
                self.assertEqual(packet["asset_ids"], ids)
                self.assertEqual(packet["component_labels"], labels)
                self.assertEqual(packet["documents"]["s"]["children"][1]["children"][-1],
                                 {"id": "1:2", "name": "title 4095"})
                self.assertNotIn("size", repr(packet))
                result = {"ancestry_json": json.dumps([
                    {key: row[key] for key in ("id", "nearestComponentName", "renderFallbackIds")}
                    for row in expected[0]])}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply), \
             patch.object(summary, "_asset_candidates_with_fallback_reference", side_effect=AssertionError):
            actual = call(nodes, docs, labels)
        self.assertEqual(actual, expected)
        self.assertEqual(seen, nodes)
        self.assertEqual(len(contexts), 1)
        self.assertIsNot(actual[0][0]["renderFallbackIds"], actual[0][-1]["renderFallbackIds"])

    def test_split_ancestry_rejects_incomplete_stale_and_malformed_chains_atomically(self):
        nodes, docs, labels = fixture()
        nodes = [dict(nodes[0], size={"x": "x" * 600000}), dict(id="9-5", type="VECTOR", name="y" * 500000)]
        call = summary._asset_candidates_with_fallback
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = call(nodes, docs, labels)
        first = {"id": "٣:４", "nearestComponentName": "Card"}
        last = {"id": "9:5"}
        parent = {"id": "p", "name": "x"}
        for rows in ([first], [last, first], [first, dict(last, name="stale")],
                     [first, dict(last, nearestComponentName=False)], [first, dict(last, renderFallbackIds=[{}])],
                     [first, dict(last, renderFallbackIds=[parent] * 4)], [first, dict(last, renderFallbackIds=[])]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch.object(assets, "_probe", side_effect=[None, {"ancestry_json": json.dumps(rows)}, None]), \
                 patch.object(assets, "_candidate_batches", side_effect=lambda batch:
                              assets._summarize_asset_candidates_reference(batch)) as split:
                self.assertEqual(call(nodes, docs, labels), expected)
                split.assert_called_once()

    def test_repeated_geometry_is_batched_once_with_or_without_ancestry(self):
        vector = {"name": "Vector", "type": "VECTOR", "size": {"x": 2, "y": 3},
                  "fillGeometry": [{"path": "M0 0 L2 3", "windingRule": "NONZERO"}]}
        picture = {"name": "Photo", "type": "RECTANGLE", "exportSettings": [{"format": "PNG"}],
                   "fills": [{"type": "IMAGE", "imageRef": "img"}]}
        ignored = {"name": "Body", "type": "TEXT"}
        templates = [vector, picture, ignored]
        nodes = [dict(templates[i % 3], id=f"1-{i}") for i in range(2400)]
        docs = {"screen": {"id": "s", "children": [
            {"id": "p", "componentId": "9-1", "children": nodes[:1200]},
            {"id": "q", "componentId": "9-2", "children": nodes[1200:]}]}}
        labels = {"9:1": "First", "9:2": "Second"}
        self.assertIsNone(_summary_text(nodes))
        call = summary._asset_candidates_with_fallback
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = call(nodes, docs, labels)
            plain = assets.AssetAnalysis.summarize_asset_candidates(nodes)
        self.assertEqual(len(plain), 1600)
        self.assertEqual(expected[0][0]["nearestComponentName"], "First")
        self.assertEqual(expected[0][800]["nearestComponentName"], "Second")
        self.assertEqual(expected[0][0]["dedupKey"], expected[0][800]["dedupKey"])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-asset-candidates")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            enriched = type(packet) is dict
            tag, definitions, order, ids = packet["nodes"] if enriched else packet
            self.assertEqual(tag, "asset-templates")
            self.assertEqual(definitions, templates)
            self.assertEqual([dict(definitions[i], id=key) for i, key in zip(order, ids)], nodes)
            if enriched:
                self.assertEqual(packet["component_labels"], labels)
                self.assertEqual(packet["documents"]["screen"]["children"][1]["children"][0]["id"], "1-1200")
                result = dict(assets_json=json.dumps(expected[0]), inventory_json=json.dumps(expected[1]))
            else:
                result = dict(assets_json=json.dumps(plain))
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                patch.object(assets, "_summarize_asset_candidates_reference", side_effect=AssertionError):
            self.assertEqual(call(nodes, docs, labels), expected)
            run.assert_called_once()
            self.assertEqual(assets.AssetAnalysis.summarize_asset_candidates(nodes), plain)
            self.assertEqual(run.call_count, 2)

    def test_unsupported_or_unique_candidate_templates_decline_without_mutation(self):
        from figma_native_probe import _asset_candidate_text
        rows = [{"id": "a", "type": "VECTOR", "opacity": True},
                {"id": "b", "type": "VECTOR", "opacity": 1}]
        self.assertIsNone(_asset_candidate_text(rows))
        self.assertIsNone(_asset_candidate_text([rows[0], dict(rows[0], id=None)]))
        self.assertIsNone(_asset_candidate_text([rows[0]] * 16000))
        self.assertEqual(rows[0]["id"], "a")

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
