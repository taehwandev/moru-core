from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_style_parse as style_parse


class ReferencedStyleCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.file_styles = {
            "1:1": {"key": "k-fill", "name": "Brand", "styleType": "FILL", "remote": False},
            "1:2": {"key": "k-fill-dup", "name": "Brand", "styleType": "FILL", "remote": True},
            "2:1": {"key": "k-text", "name": "Heading", "styleType": "TEXT"},
            "3:1": {"key": "k-fx", "name": "Elevation", "styleType": "EFFECT"},
        }
        self.documents = {
            "s1": {
                "id": "10:1",
                "children": [
                    {
                        "id": "10:2",
                        "styles": {"fill": "1-1"},
                        "fills": [
                            {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0, "a": 0}},
                            {"type": "SOLID", "color": {"r": 0, "g": 0.5, "b": 1}},
                        ],
                    },
                    {
                        "id": "10:3",
                        "styles": {"text": "2:1"},
                        "style": {"fontFamily": "Inter", "fontSize": 16.0},
                    },
                    {
                        "id": "10:4",
                        "styles": {"effect": "3:1"},
                        "effects": [{"type": "LAYER_BLUR", "radius": 8.0}],
                    },
                ],
            }
        }

    def test_reference_sampling_ordering_and_deduplication(self) -> None:
        with patch("figma_native_probe.request", return_value=None):
            catalogs = style_parse.StyleParser.build_referenced_styles(self.file_styles, self.documents)
        self.assertEqual(len(catalogs["colorStyles"]), 1)
        self.assertEqual(catalogs["colorStyles"][0]["nodeId"], "1:1")
        self.assertEqual(catalogs["colorStyles"][0]["hex"], "#0080FF")
        self.assertEqual(catalogs["textStyles"][0]["fontFamily"], "Inter")
        self.assertEqual(catalogs["textStyles"][0]["fontSize"], 16)
        self.assertEqual(catalogs["effectStyles"][0]["effects"][0]["type"], "LAYER_BLUR")
        self.assertEqual(catalogs["effectStyles"][0]["effects"][0]["radius"], 8)

        bg_styles = {
            "1:1": {"key": "k1", "name": "Bg", "styleType": "FILL"},
            "1:2": {"key": "k2", "name": "Bg", "styleType": "FILL"},
        }
        bg_docs = {
            "s1": {
                "id": "10:1",
                "styles": {"backgroundColor": "1:2"},
                "backgroundColor": {"r": 1, "g": 1, "b": 1},
            }
        }
        with patch("figma_native_probe.request", return_value=None):
            bg_catalogs = style_parse.StyleParser.build_referenced_styles(bg_styles, bg_docs)
        self.assertEqual(len(bg_catalogs["colorStyles"]), 1)
        self.assertEqual(bg_catalogs["colorStyles"][0]["nodeId"], "1:2")
        self.assertEqual(bg_catalogs["colorStyles"][0]["hex"], "#FFFFFF")

    def test_unicode_style_id_lookup_and_duplicate_precedence(self):
        import figma_summary

        styles = {"1:1": {"name": "Brand", "styleType": "FILL"},
                  "١:２": {"name": "Brand", "styleType": "FILL"}}
        source = {"styles": {"fill": "١%2D２"}, "fills": [
            {"type": "SOLID", "color": {"r": 0, "g": 1, "b": 0}}]}
        metadata = {"meta": {"styles": [{"node_id": "١-２", "style_type": "FILL"}]}}
        with patch("figma_native_probe.request", return_value=None):
            named = figma_summary._named_style_groups(metadata, {"١:２": source})
            refs = style_parse.StyleParser.build_referenced_styles(styles, {"s": source})
        self.assertEqual(named["colorStyles"][0]["hexValues"], ["#00FF00"])
        self.assertEqual([row["nodeId"] for row in refs["colorStyles"]], ["١:２"])
        self.assertEqual(refs["colorStyles"][0]["hex"], "#00FF00")

    def test_unicode_stroke_and_iterable_effects(self):
        node = {"styles": {"stroKe": "1:1", "effect": "3:1"},
                "fills": [{"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}],
                "strokes": [{"type": "SOLID", "color": {"r": "０.５", "g": None, "b": "bad"}}],
                "effects": {"ignored": {}}}
        with patch("figma_native_probe.request", return_value=None):
            build = style_parse.StyleParser.build_referenced_styles
            self.assertEqual(build(self.file_styles, {"s": node})["colorStyles"][0]["hex"], "#800000")
            with self.assertRaises(TypeError):
                build(self.file_styles, {"s": {**node, "effects": 1}})

    def test_native_receipt_and_fallbacks(self) -> None:
        native_catalogs = {
            "colorStyles": [{"nodeId": "1:1", "hex": "#0080FF"}],
            "textStyles": [],
            "effectStyles": [],
        }
        with patch(
            "figma_native_probe.request",
            return_value={"catalogs_json": json.dumps(native_catalogs)},
        ) as probe:
            result = style_parse.StyleParser.build_referenced_styles(self.file_styles, self.documents)
        self.assertEqual(result, native_catalogs)
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0], "figma-referenced-styles")

        for bad_receipt in (
            None,
            {"catalogs_json": "not-json"},
            {"catalogs_json": "{}"},
            {"catalogs_json": '{"colorStyles": [], "textStyles": []}'},
            {"catalogs_json": '{"colorStyles": [1], "textStyles": [], "effectStyles": []}'},
            {"catalogs_json": json.dumps(native_catalogs), "extra": 1},
        ):
            with self.subTest(bad_receipt=bad_receipt), patch(
                "figma_native_probe.request", return_value=bad_receipt
            ):
                result = style_parse.StyleParser.build_referenced_styles(self.file_styles, self.documents)
                self.assertEqual(result["colorStyles"][0]["nodeId"], "1:1")

        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            result = style_parse.StyleParser.build_referenced_styles(self.file_styles, self.documents)
        self.assertEqual(result["colorStyles"][0]["nodeId"], "1:1")


if __name__ == "__main__":
    unittest.main()
