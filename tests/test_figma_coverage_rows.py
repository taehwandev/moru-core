"""Offline coverage of large summaries through the guarded batch transport."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
from figma_coverage import coverage_report


def fixture():
    extra = {"ignored": list(range(32000))}
    return {
        "layoutNodes": [{"opacity": 0, "strokeWeight": False, "rotation": None,
                         "absoluteRenderBounds": {}, "constraints": [], **extra}, None],
        "warnings": ["Variables not renderable standalone"],
        "assetCandidates": [None, {"id": "a", "imageRefs": ["x"], **extra},
                            {"id": "a", "assetPath": "ignored"}],
        "assetInventory": [{"nameUnclear": True, "nearestComponentName": "Menu", **extra}],
        "implementationInventory": {"renderedNodeIds": ["a", "a", None], "excludedNodes": [extra, 0]},
        "components": [{"usageCount": -1.5, **extra}, {"usageCount": 3, "variantProperties": {"x": 1}}],
    }


def projected(data, rows):
    sent = []

    def reply(command, **kwargs):
        sent.append(json.loads(json.loads(kwargs["input"])["text"]))
        result = {"result_json": json.dumps(rows)}
        output = json.dumps({"schema_version": 1, "result": result}).encode()
        return subprocess.CompletedProcess(command, 0, output, b"")

    with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
         patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply):
        return coverage_report(data), sent


class CoverageRows(unittest.TestCase):
    def test_large_layout_and_assets_keep_null_truth_and_duplicate_order(self):
        node = {"renderedPaints": {}, "opacity": 0, "strokeWeight": False, "rotation": None,
                "absoluteRenderBounds": {}, "constraints": ["x"]}
        data = {"layoutNodes": [node] * 6000, "warnings": ["Variables not renderable standalone"],
                "assetCandidates": [{"id": "a", "imageRefs": ["img"], "assetPath": ""},
                                    {"id": "a", "assetPath": "later"}, None, {"id": []}] * 2000}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = coverage_report(data)
        rows = [["asset-coverage", [1, 0, 1, 0, 0, 0]], ["layout-coverage", [0, 6000, 6000, 0, 6000, 6000, 1, 1]]]
        report, sent = projected(data, rows)
        self.assertEqual(report, expected)
        self.assertEqual(len(sent), 1)
        kind, sections = sent[0]
        self.assertEqual(kind, "coverage-rows")
        self.assertEqual(sections["layout-coverage"], ["111012" * 6000, data["warnings"]])
        self.assertEqual(sections["asset-coverage"], {"ids": ["a", "a", None] * 2000,
                                                     "states": "120020000000" * 2000})
        rows[0][1] = [1, 1, 1, 1, 0, 0]
        rows[1][1] = None
        changed, _ = projected(data, rows)
        self.assertEqual(changed["assets"]["withPath"], 1)
        self.assertEqual(changed["layoutNodes"], expected["layoutNodes"])
        self.assertIs(data["layoutNodes"][0], node)
        self.assertEqual(projected({"layoutNodes": [node] * 32000, "warnings": ["x"]}, [0] * 8)[1], [])
        invalid = dict(node, renderedPaints=object())
        self.assertEqual(projected({"layoutNodes": [invalid] * 6000}, [0] * 8)[1], [])

    def test_one_batch_keeps_order_and_partial_decline(self):
        data = fixture()
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = coverage_report(data)
        rows = [["layout-coverage", [0, 1, 1, 0, 1, 1, 1, 1]], ["component-coverage", None],
                ["asset-coverage", [1, 0, 1, 0, 0, 0]], ["icon-coverage", [1, 1, 1]],
                ["implementation-coverage", [1, 1]]]
        result, sent = projected(data, rows)
        self.assertEqual(result, expected)
        self.assertEqual(len(sent), 1)
        kind, sections = sent[0]
        self.assertEqual(kind, "coverage-rows")
        self.assertEqual(sections["layout-coverage"], [[[None, 0, False, None, {}, []]], data["warnings"]])
        self.assertEqual([row[0] for row in sections["asset-coverage"]], ["a", "a"])
        self.assertEqual(sections["implementation-coverage"], [["a", "a", None], [{}, None]])
        self.assertLess(len(json.dumps(sent)), 512)
        self.assertEqual(len(data["layoutNodes"][0]["ignored"]), 32000)
        rows[2][1] = [1, 1, 1, 1, 0, 0]
        self.assertEqual(projected(data, rows)[0]["assets"]["withPath"], 1)
        self.assertEqual(projected(data, rows[:-1])[0], expected)

    def test_single_section_receipt_and_unencodable_inputs(self):
        data = {"components": fixture()["components"]}
        self.assertEqual(projected(data, [2, 1])[0]["components"]["instances"], 2)
        for invalid in (None, [False, 1], [2, 3], [-2, 1]):
            self.assertEqual(projected(data, invalid)[0]["components"]["instances"], 1.5)
        data["components"] = [{"usageCount": 1 << 1025}]
        self.assertEqual(projected(data, [2, 1])[1], [])
        self.assertEqual(projected({"layoutNodes": [{}] * 32001}, [0] * 8)[1], [])
