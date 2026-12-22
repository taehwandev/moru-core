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
    def test_dense_sources_return_first_visible_objects_and_all_hidden_names(self):
        ids = ["I١%2D２", "I١:２", "", "  ", "1-2"] + [f"I12345:12345;{i}:100" for i in range(31995)]
        nodes = [dict(id=key, name=f"private-{i}") for i, key in enumerate(ids)]
        docs = dict(enumerate(nodes))
        rendered = set(ids[5::2]) | {"I١:２", "1:2"}
        self.assertIsNone(_summary_text(["summary-index", ["rendered-lines", ids, "\n".join(rendered)]]))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._summary_index(docs, rendered)
        flags = "v---v" + "".join("v" if key in rendered else "h" for key in ids[5:])
        changes = [[0, "I١:２"], [3, ""], [4, "1:2"]]
        good = ["index-flags", flags, changes]

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            text = json.loads(kwargs["input"])["text"]
            self.assertLess(len(text), 1024 * 1024)
            self.assertNotIn("private", text)
            kind, (tag, source, mask, extra) = json.loads(text)
            self.assertEqual((kind, tag), ("summary-index", "source-lines"))
            self.assertEqual(source.split("\n"), ids)
            self.assertEqual(extra, ["1:2"])
            self.assertEqual(mask, "".join("1" if key in rendered else "0" for key in ids))
            result = {"result_json": json.dumps(rows)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            self.assertLess(len(body), 40000)
            return subprocess.CompletedProcess(command, 0, body, b"")

        for rows in (good, ["index-flags", flags[:-1], changes], ["index-flags", "h" + flags[1:], changes],
                     ["index-flags", "vv" + flags[2:], changes], ["index-flags", flags, changes[:-1]],
                     ["index-flags", flags, [[False, "I١:２"], *changes[1:]]],
                     ["index-flags", flags, [*changes, [5, "stale"]]]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                 patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                 patch.object(summary, "normalize_node_id", wraps=normalize_node_id) as normalize:
                selected, names = summary._summary_index(docs, rendered)
                run.assert_called_once()
                self.assertEqual(normalize.call_count < 10, rows is good)
                self.assertEqual((selected, names), expected)
                self.assertIs(selected[0], nodes[0])
                self.assertIn(ids[6], names)

    def test_source_lines_do_not_join_ambiguous_or_over_budget_ids(self):
        for ids in (["a\nb"] * 32000, ["1:2"] * 32001, ["x" * 100] * 32000, [True] * 32000):
            self.assertIsNone(_summary_index_text([ids, ["1:2"]]))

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
