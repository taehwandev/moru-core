from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

from figma_coverage import coverage_report
from figma_summary_validate import validate_summary
from figma_validate import main


def _valid_summary() -> dict:
    return {
        "meta": {"fileKey": "FILE", "startNodeId": "1:1", "generatedAt": "2026-08-12T00:00:00Z"},
        "screens": [],
        "flowEdges": [],
        "flowInteractions": [],
        "designTokens": {"variables": {}},
        "components": [],
        "componentBlueprints": [],
        "colors": [],
        "gradients": [],
        "textStyles": [],
        "textRuns": [],
        "effects": [],
        "layoutMetrics": {},
        "layoutNodes": [],
        "assetCandidates": [],
        "assetInventory": [],
        "warnings": [],
    }


def _valid_v4_summary() -> dict:
    summary = _valid_summary()
    summary.update(
        {
            "schemaVersion": 4,
            "layoutNodes": [
                {
                    "id": "1:1",
                    "name": "Screen",
                    "type": "FRAME",
                    "effectiveVisible": True,
                },
                {
                    "id": "1:2",
                    "name": "HiddenFilter",
                    "type": "INSTANCE",
                    "visible": False,
                    "effectiveVisible": False,
                    "visibilityReasons": ["self.visible=false"],
                },
            ],
            "implementationInventory": {
                "renderedNodeIds": ["1:1"],
                "excludedNodes": [
                    {
                        "id": "1:2",
                        "name": "HiddenFilter",
                        "type": "INSTANCE",
                        "reasons": ["self.visible=false"],
                    }
                ],
            },
        }
    )
    return summary


class FigmaValidatorShapeTests(unittest.TestCase):
    def test_inventory_requires_display_fields_and_frequency_then_key_order(self):
        from unittest.mock import patch
        import figma_asset_analysis as assets

        candidates = [{"id": str(i), "dedupKey": key, "name": "Save", "type": "VECTOR"}
                      for i, key in enumerate(["b", "a", "c", "c"])]
        groups = assets._build_asset_inventory_reference(candidates)
        self.assertEqual(["c", "a", "b"], [group["dedupKey"] for group in groups])
        malformed = [groups[::-1], [groups[0], groups[2], groups[1]]]
        for field in ("name", "type", "nameUnclear"):
            malformed.append([{k: v for k, v in groups[0].items() if k != field}, *groups[1:]])
        for rows in malformed:
            with patch.object(assets, "_probe", return_value={"assets_json": json.dumps(rows)}):
                self.assertEqual(groups, assets.AssetAnalysis.build_asset_inventory(candidates))

    def test_unicode_asset_parent_and_component_lookup(self):
        from figma_summary import _asset_candidates_with_fallback_reference
        from figma_asset_analysis import _summarize_asset_candidates_reference

        asset = {"id": "٣-４", "type": "VECTOR", "fills": {"skip": {}}}
        parent = {"id": "２-٢", "componentId": "９-1", "children": [{"id": "٣:４"}]}
        docs = {"1:1": {"id": "1-1", "children": [parent]}}
        row, = _asset_candidates_with_fallback_reference([asset], docs, {"９:1": "Label"})
        self.assertEqual(row["id"], "٣:４")
        self.assertEqual(row["nearestComponentName"], "Label")
        self.assertEqual(row["renderFallbackIds"], [{"id": "２:٢", "name": ""}])
        with self.assertRaises(TypeError):
            _summarize_asset_candidates_reference([{**asset, "fills": 1}])

    def test_inventory_receipt_uses_id_then_empty_group_key(self):
        from unittest.mock import patch
        import figma_asset_analysis as assets

        candidates = [{"id": "1:2"}, {"dedupKey": "", "id": "1:2"}, {}]
        groups = assets._build_asset_inventory_reference(candidates)
        self.assertEqual([(g["dedupKey"], g["usageCount"]) for g in groups], [("1:2", 2), ("", 0)])
        with patch.object(assets, "_probe", return_value={"assets_json": json.dumps(groups)}), patch.object(
                assets, "_build_asset_inventory_reference", side_effect=AssertionError("unexpected fallback")):
            self.assertEqual(assets.AssetAnalysis.build_asset_inventory(candidates), groups)
        self.assertFalse(assets._matches_inventory(candidates, [{**groups[0], "dedupKey": "wrong"}, groups[1]]))

    def test_inventory_receipt_keeps_candidates_on_partial_decline(self):
        from unittest.mock import patch
        import figma_asset_analysis as assets
        import figma_summary

        icon = {"id": "1:1", "type": "VECTOR", "name": "Save"}
        candidates = [{**icon, "dedupKey": "vec:1"}]
        groups = assets._build_asset_inventory_reference(candidates)
        base = {"assets_json": json.dumps(candidates)}
        with patch.dict(assets.os.environ, {"MORU_LAUNCHER_BACKEND": "auto"}), patch.object(
            figma_summary, "_asset_candidates_with_fallback_reference", side_effect=AssertionError("lost candidates")
        ):
            for inventory in (groups, [], [{**groups[0], "nodeIds": ["foreign"]}], None):
                reply = dict(base, inventory_json=json.dumps(inventory)) if inventory is not None else base
                with patch.object(assets, "_probe", side_effect=[reply, None]) as probe:
                    self.assertEqual((candidates, groups),
                                     figma_summary._asset_candidates_with_fallback([icon], {"1:1": icon}))
                    self.assertEqual(1 if inventory == groups else 2, probe.call_count)

    def test_component_coverage_projection(self) -> None:
        from unittest.mock import ANY, patch

        rows = [{"usageCount": 3, "variantProperties": {"a": 0}}, {"usageCount": True}]
        summary = {"components": [None, *rows]}
        with patch("figma_coverage.bundle_projection", return_value=None) as probe:
            baseline = coverage_report(summary)
            probe.assert_called_once_with("component-coverage", rows, ANY)
            self.assertEqual(baseline["components"]["instances"], 3)
            self.assertEqual(baseline["components"]["withVariant"], 1)
            for counts in ([3, 1], [True, 0], [-1, 0], [0, 3], [1]):
                probe.return_value = counts
                self.assertEqual(coverage_report(summary), baseline)
            probe.return_value = [2, 0]
            self.assertEqual(coverage_report(summary)["components"]["instances"], 2)
            probe.return_value = None
            rows[0]["usageCount"] = -0.5
            self.assertEqual(coverage_report(summary)["components"]["instances"], -0.5)

    def test_fractional_component_totals_keep_python_sum_and_reject_bad_receipts(self):
        from unittest.mock import patch

        summary = {"components": [{"usageCount": -0.5}, {"usageCount": 1}, {"usageCount": True}]}
        with patch("figma_coverage.bundle_projection", return_value=None) as probe:
            expected = coverage_report(summary)
            self.assertEqual(expected["components"]["instances"], 0.5)
            for invalid in ([float("inf"), 0], [float("nan"), 0], [-1.5, 0], [1.5, True]):
                probe.return_value = invalid
                self.assertEqual(coverage_report(summary), expected)
            probe.return_value = [0.5, 0]
            with patch("figma_coverage._is_number", side_effect=AssertionError("unexpected fallback")):
                self.assertEqual(coverage_report(summary), expected)
            self.assertEqual(coverage_report({"components": [{"usageCount": 3}]})["components"]["instances"], 3)

    def test_wide_component_totals_keep_exact_integer_corrections(self):
        from unittest.mock import patch

        wide = 1 << 127
        for terms, total in (([wide - 1, 1], wide), ([-wide - 1, True, wide + 3], 2), ([-wide - 1], -wide - 1)):
            rows = [{"usageCount": n} for n in terms]
            rows[-1]["variantProperties"] = {"size": 1}
            with patch("figma_coverage.bundle_projection", return_value=None) as probe:
                expected = coverage_report({"components": rows})
                self.assertEqual(expected["components"]["instances"], total)
                probe.return_value = [total, 1] if total >= 0 else [-1, 1]
                self.assertEqual(coverage_report({"components": rows}), expected)

    def test_implementation_coverage_projection(self) -> None:
        from unittest.mock import ANY, patch

        ids = ["", "a", "a", 1]
        excluded = [{}, None]
        summary = {"implementationInventory": {"renderedNodeIds": ids, "excludedNodes": excluded}}
        with patch("figma_coverage.bundle_projection", return_value=None) as probe:
            baseline = coverage_report(summary)
            probe.assert_called_once_with("implementation-coverage", [ids, excluded], ANY)
            layout = baseline["layoutNodes"]
            self.assertEqual((layout["rendered"], layout["excluded"]), (2, 1))
            for counts in ([2, 1], [True, 0], [5, 0], [0, 3], [-1, 0], [0]):
                probe.return_value = counts
                self.assertEqual(coverage_report(summary), baseline)
            probe.return_value = [1, 0]
            self.assertEqual(coverage_report(summary)["layoutNodes"]["rendered"], 1)

    def test_non_object_summary_returns_violation_and_safe_coverage(self) -> None:
        self.assertEqual(validate_summary([]), ["summary is not an object"])
        coverage = coverage_report([])
        self.assertEqual(coverage["screens"], 0)
        self.assertEqual(coverage["layoutNodes"]["total"], 0)

    def test_wrong_container_types_are_reported_without_exception(self) -> None:
        summary = _valid_summary()
        summary.update(
            {
                "meta": [],
                "screens": {},
                "designTokens": [],
                "layoutMetrics": [],
                "layoutNodes": [None],
                "components": ["bad"],
                "warnings": [42],
            }
        )
        problems = validate_summary(summary)
        self.assertIn("meta is not an object", problems)
        self.assertIn("screens is not a list", problems)
        self.assertIn("designTokens is not an object", problems)
        self.assertIn("layoutNodes[0] is not an object", problems)
        self.assertIn("components[0] is not an object", problems)
        coverage_report(summary)

    def test_cli_reports_non_object_json_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "summary.json"
            path.write_text(json.dumps([]), encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = main(["figma_validate.py", str(path)])
        self.assertEqual(result, 1)
        self.assertIn("summary is not an object", stdout.getvalue())
        self.assertNotIn("Traceback", stdout.getvalue())

    def test_valid_summary_remains_valid(self) -> None:
        self.assertEqual(validate_summary(_valid_summary()), [])

    def test_valid_schema_v4_visibility_inventory_passes(self) -> None:
        self.assertEqual(validate_summary(_valid_v4_summary()), [])

    def test_schema_v4_rejects_partition_overlap_and_hidden_asset_leak(self) -> None:
        summary = _valid_v4_summary()
        summary["implementationInventory"]["renderedNodeIds"].append("1:2")
        summary["assetCandidates"].append({"id": "1:2"})
        summary["flowEdges"].append({"fromNodeId": "1:2", "toNodeId": "1:1"})
        summary["flowInteractions"].append({"fromNodeId": "1:2"})
        problems = validate_summary(summary)
        self.assertIn(
            "implementationInventory rendered and excluded node ids overlap: 1:2",
            problems,
        )
        self.assertIn("assetCandidates includes excluded node id: 1:2", problems)
        self.assertIn("flowEdges includes excluded source node id: 1:2", problems)
        self.assertIn("flowInteractions includes excluded source node id: 1:2", problems)


class OfflineReportTests(unittest.TestCase):
    def test_coverage_batch_uses_one_probe_and_falls_back_per_section(self):
        from unittest.mock import patch

        summary = {
            "assetCandidates": [{"id": "a", "assetPath": "icon.svg"}],
            "assetInventory": [{"nameUnclear": True}],
            "implementationInventory": {"renderedNodeIds": ["a", "a"], "excludedNodes": [{}]},
            "layoutNodes": [{"opacity": 0}],
            "warnings": ["Variables not renderable standalone"],
            "components": [{"usageCount": 3, "variantProperties": {"size": "S"}}],
        }
        rows = [
            ["component-coverage", [3, 1]],
            ["asset-coverage", [1, 1, 0, 0, 0, 0]],
            ["layout-coverage", [0, 1, 0, 0, 0, 0, 1, 1]],
            ["icon-coverage", [1, 1, 0]],
            ["implementation-coverage", [1, 1]],
        ]
        with patch("figma_coverage.bundle_projection", return_value=None) as probe:
            expected = coverage_report(summary)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[0], "coverage-batch")
            self.assertEqual(set(probe.call_args.args[1]), {key for key, _ in rows})
            for receipt in (rows, rows[:-1], rows[:1] * 5, [[[], []], *rows[1:]],
                            [["unknown", []], *rows[1:]], [["component-coverage", True], *rows[1:]]):
                probe.reset_mock()
                probe.return_value = receipt
                self.assertEqual(coverage_report(summary), expected)
                probe.assert_called_once()
            probe.return_value = [["component-coverage", [2, 0]], ["asset-coverage", None], *rows[2:]]
            result = coverage_report(summary)
            self.assertEqual(result["components"]["instances"], 2)
            self.assertEqual(result["assets"], expected["assets"])

    def test_report_projection_and_invalid_receipts(self):
        from unittest.mock import patch
        import figma_validation_report as report

        coverage = coverage_report(_valid_summary())
        for issues in ([], ["잘못된 값"]):
            with patch.object(report, "bundle_projection", return_value=None):
                expected = report.format_report(issues, coverage)
            with patch.object(report, "bundle_projection", return_value=[expected]) as probe:
                self.assertIs(report.format_report(issues, coverage), expected)
                probe.assert_called_once_with("validation-report", [issues, coverage], report.__file__)
            for invalid in ([], [None], ["truncated"], [expected.rstrip()], [expected, expected]):
                with patch.object(report, "bundle_projection", return_value=invalid):
                    self.assertEqual(report.format_report(issues, coverage), expected)


class AssetCoverageTests(unittest.TestCase):
    def test_projection_and_invalid_counts(self):
        from unittest.mock import patch

        candidates = [None, {"id": False}, {"id": ""}, {"id": "a", "imageRefs": ["x"]},
                      {"id": "a", "assetPath": "ignored"},
                      {"id": "b", "assetPath": "p", "renderFallbackIds": [1]}]
        summary = {"assetCandidates": candidates}
        with patch("figma_coverage.bundle_projection") as probe:
            probe.return_value = None
            expected = coverage_report(summary)
            self.assertEqual(list(expected["assets"].values()), [2, 1, 1, 0, 1, 0])
            for result in ([2, 1, 1, 0, 1, 0], [False] * 6, [1], [2, 0, 1, 1, 0, 0]):
                probe.return_value = result
                self.assertEqual(coverage_report(summary), expected)
            probe.return_value = [1, 0, 0, 0, 0, 0]
            self.assertEqual(coverage_report(summary)["assets"]["total"], 1)


    def test_icon_counts(self):
        from unittest.mock import patch

        summary = {"assetInventory": [None, {"nameUnclear": True, "nearestComponentName": "x"}, {}]}
        with patch("figma_coverage.bundle_projection") as probe:
            for result in (None, [2, 1, 1], [2, 0, 1], [2, False, False]):
                probe.return_value = result
                self.assertEqual(list(coverage_report(summary)["iconInventory"].values()), [2, 1, 1])

    def test_layout_projection_and_overlapping_warnings(self):
        from unittest.mock import patch

        nodes = [{"opacity": 0, "rotation": None, "constraints": False, "renderedPaints": []}]
        warnings = ["Variables not renderable standalone"]
        summary = {"layoutNodes": [None, *nodes], "warnings": [3, *warnings]}
        with patch("figma_coverage.bundle_projection", return_value=None) as probe:
            baseline = coverage_report(summary)
            self.assertEqual(probe.call_args.args[:2], ("layout-coverage", [nodes, warnings]))
            self.assertEqual(baseline["warnings"]["other"], -1)
            for counts in ([0, 1, 0, 0, 0, 1, 1, 1], [True] * 8, [0], [2] * 8, [0] * 7 + [-1]):
                probe.return_value = counts
                self.assertEqual(coverage_report(summary), baseline)
            probe.return_value = [0] * 8
            self.assertEqual(coverage_report(summary)["layoutNodes"]["withOpacity"], 0)


if __name__ == "__main__":
    unittest.main()
