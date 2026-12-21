from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_component_analysis as comp


class ComponentBlueprintTests(unittest.TestCase):
    def test_unicode_document_component_ids(self):
        instance = {"id": "　I١-٢;３%2D4　", "componentId": "９-1", "type": "INSTANCE",
                    "children": [{"id": "3:4", "type": "INSTANCE", "componentId": "²-3"}]}
        documents = {"s": instance}
        catalog = comp._summarize_components(documents, {"components": {"９:1": {"name": "Label"}}})
        entry = next(row for row in catalog if row["componentId"] == "９:1")
        self.assertEqual(entry["instanceNodeIds"], ["I١:٢;３:4"])
        blueprint = comp._summarize_component_blueprints(documents, catalog)[0]
        self.assertEqual(blueprint["representativeInstanceId"], "I١:٢;３:4")
        self.assertEqual(blueprint["structure"][0]["componentId"], "²-3")
        self.assertEqual(blueprint["name"], "Label")

    def setUp(self) -> None:
        self.small = {
            "id": "2-1",
            "name": "Card",
            "type": "INSTANCE",
            "componentId": "10-1",
            "absoluteBoundingBox": {"width": 100.0, "height": 40.0},
            "children": [{"id": "2:2", "name": "Title", "type": "TEXT", "characters": "Hi"}],
        }
        self.rich = {
            "id": "3-1",
            "name": "Card Rich",
            "type": "INSTANCE",
            "componentId": "10:1",
            "absoluteBoundingBox": {"width": 120.0002, "height": 44.675},
            "children": [
                {
                    "id": "3:2",
                    "name": "Icon",
                    "type": "INSTANCE",
                    "componentId": "20-1",
                    "children": [{"id": "3:3", "name": "Inner", "type": "VECTOR"}],
                },
                {
                    "id": "3:4",
                    "name": "Body",
                    "type": "TEXT",
                    "characters": "  Line 1\nLine 2 with extra text beyond forty characters!  ",
                },
            ],
        }
        self.documents = {"s1": {"id": "1:1", "children": [self.small, self.rich, self.rich]}}
        self.components = [
            {
                "componentId": "10:1",
                "name": "CardItem",
                "componentSetName": "Cards",
                "variantProperties": {"Size": "M"},
            }
        ]

    def test_asset_key_pairs_share_blueprint_request_and_keep_last_valid_key(self):
        candidates = [{"id": "3:2", "dedupKey": "old", "fills": ["private"]}, {},
                      {"id": "3:2", "dedupKey": "asset:icon"}, {"id": "3:2", "dedupKey": ""}]
        build = comp.ComponentAnalysis.summarize_component_blueprints
        with patch.object(comp, "_probe", return_value=None) as probe:
            expected = build(self.documents, self.components, {"3:2": "asset:icon"})
            probe.reset_mock()
            self.assertEqual(build(self.documents, self.components, asset_candidates=candidates), expected)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1]["asset_dedup_by_id"],
                             [["3:2", "old"], [None, None], ["3:2", "asset:icon"], ["3:2", ""]])
            probe.return_value = {"rows_json": json.dumps(expected)}
            with patch.object(comp, "_summarize_component_blueprints", side_effect=AssertionError("fallback")):
                self.assertEqual(build(self.documents, self.components, asset_candidates=candidates), expected)
            probe.return_value = {"rows_json": "[false]"}
            self.assertEqual(build(self.documents, self.components, asset_candidates=candidates), expected)

    def test_reference_blueprints_preserve_representative_order_limits_and_filter(self) -> None:
        with patch.object(comp, "_probe", return_value=None):
            rows = comp.ComponentAnalysis.summarize_component_blueprints(
                self.documents,
                self.components,
                asset_dedup_by_id={"3:2": "asset:icon"},
            )
        self.assertEqual([row["componentId"] for row in rows], ["10:1", "20:1"])
        card = rows[0]
        self.assertEqual(card["name"], "Cards")
        self.assertEqual(card["usageCount"], 2)
        self.assertEqual(card["representativeInstanceId"], "3:1")
        self.assertEqual(card["size"], {"w": 120, "h": 44.67})
        self.assertEqual(len(card["structure"]), 2)
        self.assertEqual(card["structure"][0]["componentId"], "20:1")
        self.assertEqual(card["structure"][0]["assetDedupKey"], "asset:icon")
        self.assertEqual(card["structure"][1]["text"], "Line 1 Line 2 with extra text beyond for")

        with patch.object(comp, "_probe", return_value=None):
            filtered = comp.ComponentAnalysis.summarize_component_blueprints(
                self.documents,
                self.components,
                max_nodes=1,
                included_node_ids={"1:1", "3:1", "3:4"},
            )
        self.assertEqual(len(filtered), 1)
        self.assertEqual(len(filtered[0]["structure"]), 1)
        self.assertEqual(filtered[0]["structure"][0]["name"], "Body")

    def test_deep_blueprints_share_layout_preorder_and_keep_original_fallback(self):
        from figma_native_probe import _summary_text

        nested = self.rich
        for _ in range(48):
            nested = {"type": "FRAME", "children": [None, nested], "fills": ["unused"] * 1000}
        documents = {"small": self.small, "nested": nested}
        self.assertIsNone(_summary_text(documents))
        build = comp.ComponentAnalysis.summarize_component_blueprints
        expected = comp._summarize_component_blueprints(documents, self.components)
        self.assertEqual(expected[0]["representativeInstanceId"], "3:1")
        receipt = {"rows_json": json.dumps(expected)}
        reference = comp._summarize_component_blueprints

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-component-blueprints")
            payload = json.loads(json.loads(kwargs["input"])["text"])
            self.assertNotIn("documents", payload)
            self.assertNotIn("unused", str(payload))
            forest = payload["forest"]
            self.assertEqual(forest["roots"], 2)
            self.assertEqual(forest["preorder"][2:4], [[2, {"type": "FRAME"}], [0, None]])
            self.assertEqual(forest["preorder"][-1][1]["characters"], self.rich["children"][1]["characters"])
            records = iter(forest["preorder"])

            def subtree():
                count, node = next(records)
                if count:
                    node["children"] = [subtree() for _ in range(count)]
                return node

            decoded = {str(i): subtree() for i in range(forest["roots"])}
            self.assertEqual(list(records), [])
            self.assertEqual(reference(decoded, payload["components"]), expected)
            output = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, output, b"")

        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            with patch.object(comp, "_summarize_component_blueprints", side_effect=AssertionError("retry")):
                self.assertEqual(build(documents, self.components), expected)
            run.assert_called_once()
            receipt["rows_json"] = "[false]"
            self.assertEqual(build(documents, self.components), expected)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(len(nested["fills"]), 1000)

    def test_repeated_blueprints_keep_first_visible_tie_across_input_encodings(self):
        from figma_native_probe import _summary_text

        build = comp.ComponentAnalysis.summarize_component_blueprints
        for count in (1000, 2000, 3000):
            cards = [dict(type="INSTANCE", componentId="10:1", id=f"1-{i}", name="Card",
                          absoluteBoundingBox={"x": i * 80, "y": 0, "width": 80, "height": 56},
                          children=[dict(id=f"2:{i}", type="TEXT", name="Label", characters="Title")])
                     for i in range(count)]
            docs = {"s": {"id": "3:1", "children": cards}}
            included = {"3:1"} | {f"{x}:{i}" for x in (1, 2) for i in range(count)}
            included.remove("2:0")
            included.remove("1:1")
            components = comp._summarize_components(docs, None, included)
            expected = comp._summarize_component_blueprints(docs, components, {"2:2": "asset"},
                                                            included_node_ids=included)
            self.assertEqual(expected[0]["representativeInstanceId"], "1:2")
            self.assertEqual(expected[0]["usageCount"], count - 1)
            self.assertEqual(expected[0]["structure"][0]["assetDedupKey"], "asset")

            def reply(command, **kwargs):
                self.assertEqual(command[-1], "figma-component-blueprints")
                packet = json.loads(json.loads(kwargs["input"])["text"])
                forest = packet["forest"]
                templates = forest["blueprintTemplates"]
                self.assertEqual(len(templates), 3)
                self.assertEqual(templates[1]["absoluteBoundingBox"], {"width": 80, "height": 56})
                self.assertNotIn("instanceNodeIds", packet["components"][0])
                records = iter(forest["preorder"])

                def read():
                    size, slot, node_id = next(records)
                    node = dict(templates[slot], id=node_id)
                    if size:
                        node["children"] = [read() for _ in range(size)]
                    return node

                restored = {str(i): read() for i in range(forest["roots"])}
                self.assertIsNone(next(records, None))
                result = comp._summarize_component_blueprints(
                    restored, packet["components"], dict(packet["asset_dedup_by_id"]),
                    packet["max_nodes"], set(packet["included"]))
                self.assertEqual(result, expected)
                body = json.dumps({"schema_version": 1, "result": {"rows_json": json.dumps(result)}})
                return subprocess.CompletedProcess(command, 0, body.encode(), b"")

            with self.subTest(count=count), patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                    patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
                self.assertIsNone(_summary_text(dict(comp._blueprint_documents(docs), components=components,
                                                     included=list(included))))
                result = build(docs, components, included_node_ids=included,
                               asset_candidates=[{"id": "2:2", "dedupKey": "asset"}])
                self.assertEqual(result, expected)
                run.assert_called_once()
                self.assertEqual(cards[1]["absoluteBoundingBox"]["x"], 80)

    def test_per_node_content_keeps_filtered_representative_text_and_asset(self):
        from figma_native_probe import _summary_text

        cards = [dict(type="INSTANCE", componentId="4-2", id=f"1-{i}", name=f"카드 {i}",
                      absoluteBoundingBox={"width": 80, "height": 56},
                      children=[dict(id=f"2-{i}", type="TEXT", name=f"제목 {i}",
                                     characters=f"  {i}\n" + "글" * 45)])
                 for i in range(2000)]
        docs = {"s": {"id": "root", "children": cards}}
        included = {"root"} | {f"{x}:{i}" for x in (1, 2) for i in range(len(cards))}
        included.remove("2:0")
        included.remove("1:1")
        expected = comp._summarize_component_blueprints(docs, [], {"2:2": "asset"}, 1, included)
        self.assertEqual(expected[0]["name"], "카드 2")
        self.assertEqual(expected[0]["structure"][0]["text"], "2 " + "글" * 38)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-component-blueprints")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            forest = packet["forest"]
            templates = forest["contentTemplates"]
            self.assertEqual(len(templates), 3)
            self.assertFalse(any("name" in t or "characters" in t for t in templates))
            records = iter(forest["preorder"])

            def read():
                size, slot, key, name, characters = next(records)
                node = dict(templates[slot], id=key, name=name, characters=characters)
                if size:
                    node["children"] = [read() for _ in range(size)]
                return node

            restored = {"s": read()}
            self.assertIsNone(next(records, None))
            result = comp._summarize_component_blueprints(
                restored, packet["components"], dict(packet["asset_dedup_by_id"]),
                packet["max_nodes"], set(packet["included"]))
            self.assertEqual(result, expected)
            body = json.dumps({"schema_version": 1, "result": {"rows_json": json.dumps(result)}})
            return subprocess.CompletedProcess(command, 0, body.encode(), b"")

        build = comp.ComponentAnalysis.summarize_component_blueprints
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertIsNone(_summary_text(comp._blueprint_documents(docs)))
            self.assertEqual(build(docs, [], max_nodes=1, included_node_ids=included,
                                   asset_candidates=[{"id": "2:2", "dedupKey": "asset"}]), expected)
            run.assert_called_once()
            self.assertEqual(cards[2]["children"][0]["name"], "제목 2")
            cards[2]["children"][0]["characters"] = None
            recovered = build(docs, [], included_node_ids=included)
            self.assertEqual(recovered[0]["structure"][0]["text"], "None")
            run.assert_called_once()

    def test_declined_template_request_and_over_budget_forest_use_original_instances(self):
        build = comp.ComponentAnalysis.summarize_component_blueprints
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            for count in (1800, 4100):
                cards = [dict(self.small, id=f"5:{i}") for i in range(count)]
                docs = {"s": {"children": cards}}
                expected = comp._summarize_component_blueprints(docs, self.components)
                run.reset_mock()
                run.return_value = subprocess.CompletedProcess([], 0, b'{"schema_version":1,"result":{"rows_json":"[1]"}}', b"")
                self.assertEqual(build(docs, self.components), expected)
                if count == 1800:
                    run.assert_called_once()
                    self.assertIn(b"blueprintTemplates", run.call_args.kwargs["input"])
                else:
                    run.assert_not_called()

    def test_native_receipt_and_fallbacks(self) -> None:
        native_rows = [{"componentId": "10:1", "name": "Cards", "usageCount": 2, "structure": []}]
        with patch.object(comp, "_probe", return_value={"rows_json": json.dumps(native_rows)}) as probe, patch.object(
            comp, "_summarize_component_blueprints", side_effect=AssertionError("unexpected Python fallback")
        ):
            result = comp.ComponentAnalysis.summarize_component_blueprints(
                self.documents, self.components, max_nodes=40
            )
        self.assertEqual(result, native_rows)
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0], "figma-component-blueprints")

        for bad_receipt in (
            None,
            {"rows_json": "not-json"},
            {"rows_json": "{}"},
            {"rows_json": "[1]"},
            {"rows_json": "[]", "extra": True},
        ):
            with self.subTest(bad_receipt=bad_receipt), patch.object(comp, "_probe", return_value=bad_receipt):
                result = comp.ComponentAnalysis.summarize_component_blueprints(self.documents, self.components)
                self.assertEqual(result[0]["componentId"], "10:1")

        with patch.object(comp, "_probe", side_effect=AssertionError("probe should be skipped")):
            result = comp.ComponentAnalysis.summarize_component_blueprints(
                self.documents, self.components, max_nodes=True  # type: ignore[arg-type]
            )
        self.assertEqual(result[0]["componentId"], "10:1")

        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            result = comp.ComponentAnalysis.summarize_component_blueprints(self.documents, self.components)
        self.assertEqual(result[0]["componentId"], "10:1")


if __name__ == "__main__":
    unittest.main()
