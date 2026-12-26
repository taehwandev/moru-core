"""Exercise existing offline extraction through the real, source-bound Rust probes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts" / "figma-handoff"))

import figma_asset_analysis as assets
import figma_interaction_analysis as prototype
from figma_native_probe import request, _summary_text
import figma_summary


class NativeFigmaExtractionFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = os.environ.get("CARGO_TARGET_DIR")
        binary = (
            Path(target) / "debug/moru-native-launcher" if target
            else PROJECT / ".moru/native/bin/moru-native-launcher"
        )
        if not binary.is_file():
            raise unittest.SkipTest("source-bound native launcher build unavailable")
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        cls.env = {"HOME": str(base / "home"), "PYTHONUTF8": "1",
                   "PYTHONDONTWRITEBYTECODE": "1"}
        bin_dir = Path(cls.env["HOME"]) / ".moru/bin"
        bin_dir.mkdir(parents=True)
        (bin_dir.parent / "moru-root").write_text(str(PROJECT), encoding="utf-8")
        (bin_dir / "moru-hook-native").symlink_to(binary.resolve())
        empty_path = base / "no-executables"
        empty_path.mkdir()
        cls.env["PATH"] = str(empty_path)

    def assert_native_parity(self, operation, old_payload, owner, reference, call):
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = call()
        with patch.dict(os.environ, self.env, clear=True):
            self.assertIsNone(request(operation, old_payload, owner.__file__))
            with patch.object(owner, reference, side_effect=AssertionError("Python extraction fallback")):
                observed = call()
        self.assertEqual(expected, observed)
        return observed

    def test_large_vector_candidates_keep_hashes_and_input_order(self):
        nodes = [
            {"id": f"1-{n}", "type": "VECTOR", "name": "Icon",
             "fillGeometry": [{"path": "M0 0 L1 1 " * 55_000, "windingRule": "NONZERO"}]}
            for n in (2, 1)
        ]
        # Repeated geometry fits one request via the shared template encoding.
        self.assertIsNone(_summary_text(nodes))
        with patch.dict(os.environ, self.env, clear=True):
            receipt = request("figma-asset-candidates", nodes, assets.__file__)
        self.assertEqual(assets._summarize_asset_candidates_reference(nodes), json.loads(receipt["assets_json"]))

        # Two distinct templates exceed the transport limit even after sharing.
        nodes.insert(1, {"id": "1-3", "type": "VECTOR", "name": "Icon",
                         "fillGeometry": [{"path": "M0 0 L2 2 " * 55_000, "windingRule": "NONZERO"}]})
        rows = self.assert_native_parity(
            "figma-asset-candidates", nodes, assets, "_summarize_asset_candidates_reference",
            lambda: assets.AssetAnalysis.summarize_asset_candidates(nodes),
        )
        self.assertEqual(["1:2", "1:3", "1:1"], [row["id"] for row in rows])
        self.assertEqual(rows[0]["dedupKey"], rows[2]["dedupKey"])
        self.assertNotEqual(rows[0]["dedupKey"], rows[1]["dedupKey"])

    def test_ancestry_keeps_variant_component_labels_in_large_documents(self):
        icon = {"id": "1-3", "name": "Vector", "type": "VECTOR"}
        instance = {"id": "1-2", "name": "Card Dark", "type": "INSTANCE", "componentId": "2-2",
                    "componentProperties": {"Theme": {"type": "VARIANT", "value": "Dark"}},
                    "children": [icon]}
        documents = {"1:1": {"id": "1:1", "children": [
            instance, {"id": "1-4", "type": "TEXT", "characters": "문자" * 100_000},
        ]}}
        labels = {"2:2": "Card / Dark"}
        rows, inventory = self.assert_native_parity(
            "figma-asset-candidates",
            {"nodes": [icon], "documents": documents, "component_labels": labels},
            figma_summary, "_asset_candidates_with_fallback_reference",
            lambda: figma_summary._asset_candidates_with_fallback([icon], documents, labels),
        )
        self.assertEqual(["1:3"], inventory[0]["nodeIds"])
        self.assertEqual([{"id": "1:2", "name": "Card Dark"}], rows[0]["renderFallbackIds"])
        self.assertEqual("Card / Dark", rows[0]["nearestComponentName"])

    def test_inventory_groups_despite_large_non_inventory_metadata(self):
        candidates = [
            {"id": "1:1", "type": "VECTOR", "name": "Vector", "dedupKey": "vec:key",
             "nearestComponentName": "Card", "renderFallbackIds": [{"id": "2:1", "name": "이름" * 100_000}]},
            {"id": "1:2", "type": "VECTOR", "name": "Icon", "dedupKey": "vec:key"},
        ]
        rows = self.assert_native_parity(
            "figma-asset-inventory", candidates, assets, "_build_asset_inventory_reference",
            lambda: assets.AssetAnalysis.build_asset_inventory(candidates),
        )
        self.assertEqual(("Icon", ["1:1", "1:2"], 2), (rows[0]["name"], rows[0]["nodeIds"], rows[0]["usageCount"]))

    def test_large_prototype_input_preserves_legacy_node_order(self):
        linked = [
            {"id": f"1-{n}", "transitionNodeID": f"2-{n}", "transitionDuration": 125,
             "transitionEasing": "EASE_IN"}
            for n in (2, 1)
        ]
        unlinked = [{"id": f"3-{n}", "name": "Label"} for n in range(8_000)]
        nodes = [linked[0], *unlinked, linked[1]]
        self.assertIsNone(_summary_text(nodes))
        rows = self.assert_native_parity(
            "figma-prototype-interactions", nodes, prototype, "_summarize_flow_interactions_reference",
            lambda: prototype.summarize_flow_interactions(nodes),
        )
        self.assertEqual(["2:2", "2:1"], [row["toNodeId"] for row in rows])

    def test_one_prototype_node_with_amplified_output_preserves_actions(self):
        actions = [{"type": "NODE", "destinationId": f"2-{n}"} for n in (4, 3, 2, 1)]
        nodes = [{"id": "1-1", "transitionNodeID": "3-1", "interactions": [
            {"trigger": {"type": "ON_CLICK", "condition": "x" * 280_000}, "actions": actions},
            {"trigger": {"type": "ON_HOVER"}},
        ]}]
        self.assertIsNotNone(_summary_text(nodes))
        rows = self.assert_native_parity(
            "figma-prototype-interactions", nodes, prototype, "_summarize_flow_interactions_reference",
            lambda: prototype.summarize_flow_interactions(nodes),
        )
        self.assertEqual(["2:4", "2:3", "2:2", "2:1", "3:1"], [row["toNodeId"] for row in rows])

    def test_indivisible_candidate_keeps_complete_python_fallback(self):
        nodes = [{"id": "1-2", "type": "VECTOR"},
                 {"id": "1-1", "type": "VECTOR", "fillGeometry": [{"path": "M0 0 " * 220_000}]}]
        reference = assets._summarize_asset_candidates_reference
        with patch.dict(os.environ, self.env, clear=True), patch.object(
                assets, "_summarize_asset_candidates_reference", wraps=reference) as fallback:
            rows = assets.AssetAnalysis.summarize_asset_candidates(nodes)
        fallback.assert_called_once_with(nodes)
        self.assertEqual(reference(nodes), rows)


if __name__ == "__main__":
    unittest.main()
