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
