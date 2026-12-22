"""Network-free screen assembly with ordered geometry and sparse image paths."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_summary as summary
from figma_native_probe import _summary_text
from figma_util import round_number


class ScreenRowsTests(unittest.TestCase):
    def test_dense_screen_slots_round_typed_pairs_once_and_bind_sparse_images(self):
        pairs = [(2.675, 7.9998), (True, -1.125), (1, -0.0), (8.125, -0.002)]
        docs = {str(i): {"name": f"private screen {i}", "type": "FRAME",
                         "absoluteBoundingBox": dict(zip(("width", "height"), pairs[i % 4]))}
                for i in reversed(range(12000))}
        docs["0"]["name"] = None
        docs["3"]["absoluteBoundingBox"] = []
        images = {str(i): f"private path {i}" for i in range(0, len(docs), 3)}
        images.update({"0": "", "unused": "extra"})
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._screen_rows(docs, images)
        self.assertIsNone(_summary_text([list(pair) for pair in pairs] * 3000))

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            kind, (tag, table, slots, keys) = json.loads(text)
            self.assertEqual((kind, tag), ("screen-rows", "screen-slots"))
            self.assertEqual(list(slots), list(docs))
            self.assertEqual(len(table), 5)
            self.assertEqual(keys, list(images))
            sizes = [[round_number(w), round_number(h)] for w, h in table]
            lookup = {key: i for i, key in enumerate(keys)}
            order = [[slot, lookup.get(key)] for key, slot in slots.items()]
            receipt = {"result_json": json.dumps([tag, sizes, order])}
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024 - 64)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(summary, "_screen_dimensions", side_effect=AssertionError("dimension fallback")), \
             patch.object(summary, "round_number", wraps=round_number) as verify:
            actual = summary._screen_rows(docs, images)
        self.assertEqual(verify.call_count, 10)
        run.assert_called_once()
        self.assertTrue(json.dumps(actual) == json.dumps(expected))
        self.assertIs(actual[-4]["imagePath"], images["3"])
        self.assertEqual(actual[-1]["imagePath"], "")

    def test_dense_screen_slot_budget_accounts_for_every_key_and_image(self):
        docs = {str(i): {} for i in range(15995)}
        packet = summary._screen_slots(docs, {})
        self.assertIsNotNone(_summary_text(["screen-rows", packet]))
        self.assertIsNone(summary._screen_slots(docs, {"0": "frame.png"}))
        docs["extra"] = {}
        self.assertIsNone(summary._screen_slots(docs, {}))

    def test_dense_screen_slots_reject_stale_dimensions_and_image_positions(self):
        docs = {str(i): {"absoluteBoundingBox": {"width": 10}} for i in range(6000)}
        images = {"1": "s.png"}
        order = [[0, 0 if key == "1" else None] for key in docs]
        sizes = [[10, None]]
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._screen_rows(docs, images)
        for table, positions in (([[True, None]], order), ([[99, None]], order), ([], order),
                                 (sizes, order[:-1]), (sizes, order[::-1]), (sizes, [[False, None], *order[1:]]),
                                 (sizes, [[0, 0], *order[1:]]), (sizes, [order[0], [0, False], *order[2:]])):
            with patch.object(summary, "bundle_projection", return_value=["screen-slots", table, positions]), \
                 patch.object(summary, "_probe", return_value=None):
                self.assertTrue(summary._screen_rows(docs, images) == expected)

    def test_large_screen_set_keeps_geometry_and_sparse_paths_in_one_request(self):
        bounds = {"x": 10, "y": 20, "width": 2.675, "height": 7.9998}
        docs = {str(i): {"name": "홈", "type": "FRAME", "absoluteBoundingBox": bounds}
                for i in reversed(range(3400))}
        docs["1"] = {"name": None, "absoluteBoundingBox": {"width": True, "height": -1.125}}
        docs["0"] = {"type": False, "absoluteBoundingBox": []}
        images = {"0": "", "2": "2.png", "extra": "x" * 1048576}
        self.assertIsNone(_summary_text(docs))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._screen_rows(docs, images)
        self.assertEqual((expected[0]["width"], expected[0]["height"]), (2.67, 8))
        self.assertEqual(expected[-2]["height"], -1.12)
        self.assertIsNone(expected[-2]["width"])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            kind, (tag, rows, paths) = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual((kind, tag), ("screen-rows", "screen-cells"))
            self.assertEqual(list(rows), list(docs))
            self.assertEqual(paths, {"2": "2.png", "0": ""})
            self.assertEqual(rows["2"], ["홈", "FRAME", 2.675, 7.9998])
            self.assertEqual(rows["0"], ["", False, None, None])
            result = [dict(id=key, name=name, type=style, width=round_number(w),
                           height=round_number(h), imagePath=paths.get(key))
                      for key, (name, style, w, h) in rows.items()]
            self.assertEqual(json.dumps(result), json.dumps(expected))
            receipt = {"result_json": json.dumps(result, separators=(",", ":"), ensure_ascii=False)}
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                patch.object(summary, "_screen_dimensions", side_effect=AssertionError("second projection")):
            self.assertEqual(summary._screen_rows(docs, images), expected)
            run.assert_called_once()
        self.assertIs(docs["2"]["absoluteBoundingBox"], bounds)

    def test_invalid_bounds_and_oversize_fields_preserve_reference_behavior(self):
        huge = "x" * 1048576
        docs = {"s": {"name": huge, "absoluteBoundingBox": True}}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            with self.assertRaises(AttributeError):
                summary._screen_rows(docs, {})
            run.assert_not_called()
            docs["s"]["absoluteBoundingBox"] = {"width": 1}
            with patch.object(summary, "_probe", return_value=None):
                self.assertEqual(summary._screen_rows(docs, {})[0]["name"], huge)
            run.assert_not_called()

    def test_declined_compact_reply_uses_original_document(self):
        docs = {"s": {"absoluteBoundingBox": {"unused": "x" * 1048576, "height": 2.675}}}
        body = json.dumps({"schema_version": 1, "result": {"result_json": "[]"}}).encode()
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run, \
                patch.object(summary, "_probe", return_value=None) as dimension:
            run.return_value = subprocess.CompletedProcess([], 0, body, b"")
            self.assertEqual(summary._screen_rows(docs, {})[0]["height"], 2.67)
            run.assert_called_once()
            dimension.assert_called_once_with("figma-screen-dimensions", [[None, 2.675]], summary.__file__)
