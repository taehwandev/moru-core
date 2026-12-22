"""Offline Figma variable batches keep one ordered cross-collection graph."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_variable_parse as variables
from figma_native_probe import _summary_text
from figma_parse import parse_variables


def graph():
    def alias(key):
        return {"type": "VARIABLE_ALIAS", "id": key}

    groups = {"x": {"id": "c", "name": "Old"}, "y": {
        "id": "c", "name": "팔레트", "defaultModeId": "dark",
        "modes": [None, {"modeId": "dark", "name": "Dark"}]}}
    rows = {str(i): {"id": str(i), "name": "Ink", "resolvedType": "COLOR",
                     "variableCollectionId": "semantic", "valuesByMode": {"m": alias("paint")}}
            for i in range(2000)}
    rows.update(old={"id": "paint", "name": "Ignored"},
                loop={"id": "loop", "valuesByMode": {"a": alias("loop"), "b": alias("missing")}},
                chain={"id": "chain", "valuesByMode": {"m": alias("0"), "light": alias("paint")}},
                last={"id": "paint", "name": "Blue", "variableCollectionId": "c", "resolvedType": "COLOR",
                      "valuesByMode": {"light": {"r": 1, "g": 0, "b": 0}, "dark": {"r": 0, "g": 0, "b": 1}}})
    return {"meta": {"variableCollections": groups, "variables": rows}}


class VariableRowsTests(unittest.TestCase):
    def test_mode_templates_keep_distinct_headers_and_last_target_in_one_graph(self):
        data = graph()
        rows = data["meta"]["variables"]
        for i in range(1200):
            rows[f"more-{i}"] = dict(rows["0"], id=f"new-{i}", name=f"Ink-{i}")
        reference = variables._parse_variables_reference
        expected = reference(data)
        self.assertEqual(expected["variables"][-1]["valuesByMode"]["m"]["resolvedHex"], "#0000FF")
        self.assertEqual(expected["variables"][-1]["valuesByMode"]["m"]["aliasName"], "팔레트/Blue")
        keys = ("id", "name", "resolvedType", "variableCollectionId", "valuesByMode")
        old = [[row.get(k, {} if k == keys[-1] else "") for k in keys] for row in rows.values()]
        self.assertIsNone(_summary_text(["variableRows", [], old]))

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-variables")
            tag, groups, (templates, refs) = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(tag, "variableSlots")
            self.assertEqual(len(templates), 5)
            self.assertEqual(len(refs), 3204)
            self.assertEqual(refs[-1], ["new-1199", "Ink-1199", 0])
            self.assertEqual(groups[-1][-1], "dark")
            self.assertEqual([[key, name, *templates[slot].values()] for key, name, slot in refs], old)
            receipt = {"variables_json": json.dumps(expected, ensure_ascii=False, separators=(",", ":"))}
            body = json.dumps({"schema_version": 1, "result": receipt}, ensure_ascii=False).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                patch.object(variables, "_parse_variables_reference", side_effect=AssertionError("Python alias graph")):
            result = parse_variables(data)
            self.assertTrue(result == expected)
            run.assert_called_once()
        self.assertIsNot(result["variables"][0]["valuesByMode"], result["variables"][-1]["valuesByMode"])

    def test_stale_mode_order_and_graph_identity_replay_original_variables(self):
        data = graph()
        expected = variables._parse_variables_reference(data)
        for field, index in (("id", 1), ("name", -1), ("collectionId", 0), ("resolvedType", -1), ("valuesByMode", -1)):
            result = dict(expected, variables=list(expected["variables"]))
            value = result["variables"][index][field]
            bad = dict(reversed(list(value.items()))) if field == "valuesByMode" else "stale"
            result["variables"][index] = dict(result["variables"][index], **{field: bad})
            with patch.object(variables, "_probe", return_value={"variables_json": json.dumps(result)}), \
                    patch.object(variables, "_parse_variables_reference", wraps=variables._parse_variables_reference) as local:
                self.assertTrue(parse_variables(data) == expected)
                local.assert_called_once()
        data["meta"]["variables"]["0"]["valuesByMode"] = None
        with patch.object(variables, "_probe", return_value=None), self.assertRaises(AttributeError):
            parse_variables(data)

    def test_shared_unresolved_paths_are_mode_specific_and_preserve_each_alias(self):
        def alias(key):
            return {"type": "VARIABLE_ALIAS", "id": key}

        size = 384
        rows = {}
        for index in range(size):
            following = str(index + 1)
            rows[str(index)] = {"id": str(index), "valuesByMode": {
                "cycle": alias(str((index + 1) % size)),
                "missing": alias(following),
                "empty": alias(following if index + 1 < size else "empty"),
                "color": alias(following if index + 1 < size else "paint")}}
        rows["empty"] = {"id": "empty"}
        rows["paint"] = {"id": "paint", "name": "Blue", "resolvedType": "COLOR",
                         "valuesByMode": {"fallback": {"r": 0, "g": 0, "b": 1}}}
        data = {"meta": {"variables": rows}}
        expected = variables._parse_variables_reference(data)
        for index, row in enumerate(expected["variables"][:size]):
            modes = row["valuesByMode"]
            self.assertEqual(modes["cycle"]["aliasName"], str((index + 1) % size))
            for key in ("cycle", "missing", "empty"):
                self.assertEqual(set(modes[key]), {"alias", "aliasId", "aliasName"})
            self.assertEqual(modes["color"]["resolvedHex"], "#0000FF")
        self.assertGreater(size * (size + 1), 65536)
        self.assertIsNotNone(_summary_text(data))
        receipt = {"variables_json": json.dumps(expected, separators=(",", ":"))}
        self.assertLess(len(json.dumps(receipt).encode()), 1024 * 1024)
        for reply, fallbacks in ((receipt, 0), ({"variables_json": "[]"}, 1), (None, 1)):
            with patch.object(variables, "_probe", return_value=reply) as send, \
                    patch.object(variables, "_parse_variables_reference",
                                 wraps=variables._parse_variables_reference) as reference:
                self.assertEqual(parse_variables(data), expected)
                send.assert_called_once_with("figma-variables", {**data, "meta": {
                    **data["meta"], "variableCollections": {}}}, variables.__file__)
                self.assertEqual(reference.call_count, fallbacks)

    def test_single_packet_keeps_duplicate_targets_default_and_requested_modes(self):
        data = graph()
        self.assertIsNone(_summary_text(data))
        reference = variables._parse_variables_reference
        expected = reference(data)
        values = expected["variables"]
        self.assertEqual(values[0]["valuesByMode"]["m"]["aliasName"], "팔레트/Blue")
        self.assertEqual(values[-2]["valuesByMode"]["m"]["resolvedHex"], "#0000FF")
        self.assertEqual(values[-2]["valuesByMode"]["light"]["resolvedHex"], "#FF0000")
        for mode in values[-3]["valuesByMode"].values():
            self.assertNotIn("resolvedHex", mode)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-variables")
            tag, groups, rows = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(tag, "variableRows")
            self.assertEqual(groups[0], ["c", "Old", [], ""])
            self.assertEqual([r[0] for r in rows[-4:]], ["paint", "loop", "chain", "paint"])
            group_fields = ("id", "name", "modes", "defaultModeId")
            fields = ("id", "name", "resolvedType", "variableCollectionId", "valuesByMode")
            restored = {"variableCollections": {i: dict(zip(group_fields, r)) for i, r in enumerate(groups)},
                        "variables": {i: dict(zip(fields, r)) for i, r in enumerate(rows)}}
            result = reference({"meta": restored})
            self.assertEqual(json.dumps(result), json.dumps(expected))
            receipt = {"variables_json": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                patch.object(variables, "_parse_variables_reference", side_effect=AssertionError):
            self.assertEqual(parse_variables(data), expected)
            run.assert_called_once()

    def test_truncated_receipts_rollback_and_oversized_values_use_original(self):
        data = graph()
        expected = variables._parse_variables_reference(data)
        for key in ("collections", "variables"):
            partial = {**expected, key: expected[key][1:]}
            with patch.object(variables, "_probe", return_value={"variables_json": json.dumps(partial)}):
                self.assertEqual(parse_variables(data), expected)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            self.assertEqual(parse_variables(data), expected)
            data["meta"]["variables"]["0"]["name"] = "x" * 1048576
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}):
                self.assertEqual(parse_variables(data), variables._parse_variables_reference(data))
            run.assert_not_called()
