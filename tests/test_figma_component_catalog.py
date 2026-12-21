"""Offline usage aggregation across screens with repeated instance metadata."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_component_analysis as catalog
from figma_native_probe import _summary_text


class ComponentCatalogTests(unittest.TestCase):
    def test_large_overlapping_screens_keep_occurrences_and_first_visible_variant(self):
        template = dict(type="INSTANCE", componentId="8-3", name="카드",
                        componentProperties={"Size": {"type": "VARIANT", "value": "L"},
                                             "Text": {"type": "TEXT", "value": "skip"}})
        rows = [dict(template, id=f"3-{i}") for i in range(4000)]
        docs = {"Z": {"children": [{"id": "3:0"}, dict(rows[1], name="", componentProperties={}),
                                   *rows[:2000]]},
                "A": {"children": rows[1999:] + [dict(template, componentId="8:4")]}}
        included = {f"3:{i}" for i in range(3999)} | {""}
        expected = catalog._summarize_components(docs, None, included)
        self.assertEqual(expected[0]["usageCount"], 3998)
        self.assertEqual(expected[0]["variantProperties"], {"Size": "L"})
        self.assertEqual(expected[0]["usedInScreens"], ["Z", "A"])
        self.assertEqual(expected[1]["instanceNodeIds"], [])
        receipt = dict(rows_json=json.dumps(expected), observations=4004, labels_json='["카드","카드"]')

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-component-catalog")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            definitions = packet["instanceTemplates"]
            self.assertEqual(len(definitions), 3)
            self.assertEqual(list(packet["instanceScreens"]), ["Z", "A"])
            restored = {}
            for screen, observations in packet["instanceScreens"].items():
                children = [{"id": v} if type(v) is str else dict(definitions[v[1]], id=v[0])
                            for v in observations]
                restored[screen] = {"children": children}
            self.assertEqual(catalog._summarize_components(restored, packet["index"], set(packet["included"])),
                             expected)
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertIsNone(_summary_text(catalog._catalog_documents(docs)))
            self.assertEqual(catalog.ComponentAnalysis.catalog(docs, None, included),
                             (expected, {"8:3": "카드", "8:4": "카드"}))
            run.assert_called_once()
            receipt.update(observations=4003, rows_json="[]")
            self.assertEqual(catalog.ComponentAnalysis.catalog(docs, None, included), (expected, None))

    def test_distinct_names_remain_per_occurrence_until_after_selection(self):
        template = dict(type="INSTANCE", componentId="9-1",
                        componentProperties={"Mode": {"type": "VARIANT", "value": "On"}})
        rows = [dict(template, id=f"1-{i}", name=f"카드 {i}") for i in range(3200)]
        rows[1]["name"] = ""
        docs = {"Z": {"children": [{"id": "1:0"}, *rows[:3]]}, "A": {"children": rows[1:]}}
        included = {f"1:{i}" for i in range(3200)} - {"1:2"}
        expected = catalog._summarize_components(docs, None, included)
        self.assertEqual(expected[0]["name"], "카드 3")
        self.assertEqual(expected[0]["usageCount"], 3198)
        self.assertEqual(expected[0]["variantProperties"], {"Mode": "On"})

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-component-catalog")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet["instanceTemplates"], [template])
            restored = {}
            for key, cells in packet["namedInstanceScreens"].items():
                children = [{"id": c} if type(c) is str else
                            dict(packet["instanceTemplates"][c[1]], id=c[0], name=c[2]) for c in cells]
                restored[key] = {"children": children}
            self.assertEqual(restored, docs)
            result = dict(observations=3203, rows_json=json.dumps(expected), labels_json='["카드 3"]')
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                patch.object(catalog, "_summarize_components", side_effect=AssertionError):
            self.assertIsNone(_summary_text(catalog._catalog_documents(docs)))
            self.assertEqual(catalog.ComponentAnalysis.catalog(docs, None, included),
                             (expected, {"9:1": "카드 3"}))
            run.assert_called_once()
        self.assertEqual(rows[2]["name"], "카드 2")
        rows[3]["name"] = None
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            recovered, labels = catalog.ComponentAnalysis.catalog(docs, None, included)
            self.assertEqual(recovered[0]["name"], "None")
            self.assertIsNone(labels)
            run.assert_not_called()

    def test_oversized_ids_and_forced_rollback_do_not_start_transport(self):
        node = dict(type="INSTANCE", componentId="7:1", name="Card")
        docs = {"screen": {"children": [dict(node, id=str(i)) for i in range(11000)]}}
        expected = catalog._summarize_components(docs, None)
        for backend in ("", "python"):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": backend}, clear=True), \
                    patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
                self.assertEqual(catalog.ComponentAnalysis.catalog(docs, None, None), (expected, None))
                run.assert_not_called()
