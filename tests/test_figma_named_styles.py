"""Offline named-style summaries and standalone palette extraction."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import figma_native_probe as bridge
from figma_style_parse import StyleParser
from figma_summary import _named_style_groups


class NamedStyleGroups(unittest.TestCase):
    def test_dense_metadata_stays_local_for_palette_and_mixed_style_groups(self):
        detail = {"fills": [{"type": "SOLID", "color": {"r": 0, "g": 0, "b": 1}}],
                  "style": {"fontFamily": "Inter"}, "effects": [{"type": "LAYER_BLUR", "radius": 2.675}]}
        docs = {"1:1": detail, "1:2": detail}
        kinds = ["FILL"] * 8 + ["TEXT", "EFFECT"]
        styles = [dict(style_type=kinds[i % 10], node_id=f"1-{1 + i % 2}", key=str(i),
                       name=f"private{i}", description="x" * 125) for i in range(4800)]
        named = {"meta": {"styles": styles}}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = _named_style_groups(named, docs)
        self.assertGreater(len(json.dumps(expected)), 1024 * 1024)
        self.assertIsNone(bridge._summary_text([styles, docs]))

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            self.assertNotIn("description", text)
            bundled = command[-1] == "figma-bundle-projection"
            wire = json.loads(text)
            columns, details = wire[1] if bundled else wire["named"]
            self.assertEqual(details[0], "named-details")
            self.assertEqual(len(details[1]), 1)
            self.assertEqual(columns["kinds"], "FFFFFFFFTE" * 480 if bundled else "F" * 3840)
            groups = []
            for kind, values in zip("FTE", expected.values()):
                if not bundled and kind != "F":
                    break
                ids = [key.replace("-", ":") for key, tag in zip(columns["ids"], columns["kinds"]) if tag == kind]
                self.assertEqual(ids, [row["nodeId"] for row in values])
                fields = {k: v for k, v in values[0].items() if k not in ("nodeId", "name", "key", "description")}
                groups.append(["named-slots", [fields], [[key, 0] for key in ids]])
            receipt = {"result_json": json.dumps(groups if bundled else groups[0])}
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024 - 64)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            actual = _named_style_groups(named, docs)
            run.assert_called_once()
            self.assertTrue(json.dumps(actual) == json.dumps(expected))
            self.assertIsNot(actual["effectStyles"][0]["effects"][0], actual["effectStyles"][1]["effects"][0])
            run.reset_mock()
            palette = StyleParser.parse_named_color_styles(named, docs)
            run.assert_called_once()
            self.assertTrue(palette == expected["colorStyles"])
            self.assertIsNot(palette[0]["hexValues"], palette[1]["hexValues"])

    def test_invalid_named_slots_never_publish_partial_styles(self):
        items = [{"node_id": "1-2", "style_type": "FILL"}] * 2
        value = {"named": [items, {}]}
        fields = {"hexValues": ["#000000"], "gradientValues": []}
        refs = [["1:2", 0], ["1:2", 0]]
        for table, order in (([fields], refs[:1]), ([fields], [["1:2", False], refs[1]]),
                             ([fields], [["1-2", 0], refs[1]]), ([fields, fields], refs),
                             ([fields], [refs[0], ["1:2", -1]]), ([dict(fields, key="bad")], refs),
                             ([dict(fields, hexValues=["x" * 530000])], refs)):
            reply = {"result_json": json.dumps(["named-slots", table, order])}
            with patch.object(bridge, "request", return_value=reply):
                self.assertIsNone(bridge.extraction_rows("figma-named-fill", value, __file__))

    def test_shared_details_keep_distinct_metadata_and_normalized_lookups(self):
        palette = [dict(style_type="FILL", key=str(i), name=f"Color {i}", description="", node_id=f"1-{i}")
                   for i in range(1600)]
        styles = palette + [dict(style_type="TEXT", node_id="1:2"), dict(style_type="EFFECT", node_id="1-3"),
                            dict(style_type="TEXT", node_id="9:9")]
        documents = {f"1:{i}": {"fills": [{"type": "SOLID", "color": {"r": 0, "g": 0, "b": i % 2}}],
                                  "style": {"fontFamily": "Inter"},
                                  "effects": [{"type": "LAYER_BLUR", "radius": 8}]}
                     for i in reversed(range(len(palette)))}
        named = {"meta": {"styles": styles}}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = _named_style_groups(named, documents)
        self.assertEqual(expected["textStyles"][0]["fontFamily"], "Inter")
        self.assertIsNone(expected["textStyles"][1]["fontFamily"])
        self.assertEqual(expected["effectStyles"][0]["effects"][0]["radius"], 8)
        self.assertEqual(expected["colorStyles"][1]["hexValues"], ["#0000FF"])

        def reply(command, **kwargs):
            payload = json.loads(json.loads(kwargs["input"])["text"])
            bundled = command[-1] == "figma-bundle-projection"
            if bundled:
                self.assertEqual(payload[0], "named-style-groups")
                rows, (tag, groups) = payload[1]
                self.assertEqual(rows, styles)
            else:
                self.assertEqual(command[-1], "figma-named-fill")
                rows, (tag, groups) = payload["named"]
                self.assertEqual(rows, palette)
            self.assertEqual(tag, "named-details")
            self.assertEqual(len(groups), 2)
            restored = {key: detail for ids, detail in groups for key in ids}
            self.assertEqual(len(restored), 1600)
            self.assertIsNone(bridge._summary_text([rows, restored]))
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                result = _named_style_groups({"meta": {"styles": rows}}, restored)
            encoded = json.dumps(list(result.values()) if bundled else result["colorStyles"])
            body = json.dumps({"schema_version": 1, "result": {"result_json": encoded}}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(_named_style_groups(named, documents), expected)
            run.assert_called_once()
            run.reset_mock()
            self.assertEqual(StyleParser.parse_named_color_styles(named, documents), expected["colorStyles"])
            run.assert_called_once()

    def test_unsupported_detail_keys_and_oversized_metadata_keep_python_fallback(self):
        document = {"style": {"fontFamily": "Inter"}}
        named = {"meta": {"styles": [{"style_type": "TEXT", "node_id": "1-2", "name": "x" * 1048576}]}}
        documents = {"1:2": document, "1:3": document}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            result = StyleParser.parse_named_text_styles(named, documents)
            run.assert_not_called()
        self.assertEqual(result[0]["fontFamily"], "Inter")
        self.assertIsNone(bridge._named_style_text([[], {1: document, "1:3": document}], bundled=True))
