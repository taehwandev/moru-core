"""Offline summary indexing when the layout receipt has no source paths."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_summary as summary
from figma_native_probe import _summary_index_text, _summary_text
from figma_util import normalize_node_id


class SummaryIndexTests(unittest.TestCase):
    def test_rendered_column_keeps_original_objects_and_hidden_names(self):
        children = [{"id": f"{i}:0"} for i in range(16000)]
        root = {"id": "1%2D0", "name": "first", "children": children}
        docs = {"root": root, "other": {"id": "I١-２", "name": "한글"}, "anonymous": {}}
        rendered = {node["id"] for node in children[1:]} | {"I١:２"}
        ids = [root["id"], *(n["id"] for n in children), "I١-２", ""]
        self.assertIsNone(_summary_text(["summary-index", [ids, list(rendered)]]))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._summary_index(docs, rendered)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            kind, (tag, source, lines) = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual((kind, tag, source), ("summary-index", "rendered-lines", ids))
            self.assertEqual(set(lines.split("\n")), rendered)
            rows = [[i, key, key in rendered] for i, node in enumerate(source)
                    if (key := normalize_node_id(node)) and i != 2]
            result = {"result_json": json.dumps(rows, separators=(",", ":"))}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                patch.object(summary, "normalize_node_id", side_effect=AssertionError("fallback")):
            selected, names = summary._summary_index(docs, rendered)
            run.assert_called_once()
        self.assertEqual((selected, names), expected)
        self.assertIs(selected[0], root)
        self.assertEqual(names["0:0"], "")
        self.assertEqual(names["1:0"], "first")

    def test_ambiguous_or_oversized_columns_decline(self):
        for payload in (([], []), [[], ["id"]], [[None], ["id"]], [["id"], [True]],
                        [["id"], ["a\nb"]], [["id"], [""]], [["id"], ["x" * 1048576]],
                        [["id"] * 32001, ["id"]]):
            self.assertIsNone(_summary_index_text(payload))

    def test_declined_result_does_not_drop_nodes(self):
        children = [{"id": f"{i}:2"} for i in range(16000)]
        docs = {"root": {"id": "1-2", "children": children}}
        rendered = {node["id"] for node in children}
        body = b'{"schema_version":1,"result":{"result_json":"[[false,\\"1:2\\",true]]"}}'
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, body, b"")
            selected, names = summary._summary_index(docs, rendered)
            self.assertEqual(len(selected), len(children))
            self.assertIs(selected[0], docs["root"])
            self.assertEqual(list(names)[:3], ["1:2", "0:2", "2:2"])
            run.assert_called_once()
