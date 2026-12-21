from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

from figma_analyze import summarize_component_blueprints, summarize_components, summarize_layout_nodes
from figma_report import build_summary


class CombinedTextSummaryTests(unittest.TestCase):
    def test_text_styles_and_runs_share_one_projection_and_decline_independently(self):
        import figma_color_analysis as color
        import figma_layout_analysis as layout
        import figma_summary as summary

        nodes = [{"type": "FRAME"}, {"type": "TEXT", "id": "1-2", "characters": "한🙂z",
                 "style": {}, "characterStyleOverrides": [0, 1, 1],
                 "styleOverrideTable": {"1": {"fontSize": 17}}, "unused": True}]
        styles = color._summarize_text_styles_reference(nodes)
        runs = layout._summarize_text_runs_reference(nodes)
        self.assertEqual(runs[0]["text"], "🙂z")
        receipt = {"rows_json": json.dumps(styles), "runs_json": json.dumps(runs)}
        with patch.object(summary, "_probe", return_value=receipt) as probe, \
             patch.object(color.ColorAnalysis, "summarize_text_styles", return_value=styles) as style_fallback, \
             patch.object(layout.LayoutAnalysis, "summarize_text_runs", return_value=runs) as run_fallback:
            self.assertEqual(summary._summary_text_rows(nodes), (styles, runs))
            probe.assert_called_once()
            operation, payload, _ = probe.call_args.args
            self.assertEqual(operation, "figma-text-styles")
            self.assertEqual(len(payload["nodes"]), 1)
            self.assertNotIn("unused", payload["nodes"][0])
            style_fallback.assert_not_called()
            run_fallback.assert_not_called()
            for invalid in (None, "{", "[{}]", "true"):
                run_fallback.reset_mock()
                probe.return_value = dict(receipt, runs_json=invalid)
                self.assertEqual(summary._summary_text_rows(nodes), (styles, runs))
                run_fallback.assert_called_once_with(nodes)
                style_fallback.assert_not_called()
            run_fallback.reset_mock()
            probe.return_value = dict(receipt, rows_json="[{}]")
            self.assertEqual(summary._summary_text_rows(nodes), (styles, runs))
            style_fallback.assert_called_once_with(nodes)
            run_fallback.assert_not_called()


class NamedStyleSummaryTests(unittest.TestCase):
    def test_grouped_named_styles_preserve_order_defaults_and_decline_bad_rows(self):
        from figma_summary import _named_style_groups

        styles = {"meta": {"styles": [
            {"style_type": "EFFECT", "node_id": "3-1"},
            {"style_type": "FILL", "node_id": "1-2", "name": "색"},
            {"style_type": "GRID"},
            {"style_type": "TEXT", "node_id": "5:6"},
            {"style_type": "FILL", "node_id": "1:2"},
        ]}}
        docs = {"1:2": {"fills": [], "children": [{"ignored": True}]},
                "5:6": {"style": {"fontFamily": "Inter"}}}
        with patch("figma_summary.bundle_projection", return_value=None) as probe, \
             patch("figma_style_parse.extraction_rows", return_value=None) as legacy:
            self.assertEqual(_named_style_groups({}, {}), {"colorStyles": [], "textStyles": [], "effectStyles": []})
            probe.assert_not_called()
            expected = _named_style_groups(styles, docs)
            self.assertEqual([row["name"] for row in expected["colorStyles"]], ["색", ""])
            self.assertEqual(expected["textStyles"][0]["fontFamily"], "Inter")
            self.assertEqual(expected["effectStyles"][0]["nodeId"], "3:1")
            groups = list(expected.values())
            legacy.reset_mock()
            probe.reset_mock()
            probe.return_value = groups
            self.assertEqual(_named_style_groups(styles, docs), expected)
            legacy.assert_not_called()
            probe.assert_called_once()
            kind, payload, _ = probe.call_args.args
            self.assertEqual(kind, "named-style-groups")
            self.assertNotIn("children", payload[1]["1:2"])
            for invalid in ([groups[0], groups[2], groups[1]], groups[:2], [[], *groups[1:]], [groups[0], [{}], groups[2]], [None] * 3):
                probe.return_value = invalid
                self.assertEqual(_named_style_groups(styles, docs), expected)


class OverlappingDocumentAnalysisTests(unittest.TestCase):
    def test_integral_geometry_reference_at_signed_limits(self):
        from figma_util import round_number

        for value, expected in ((2.0**53, 2**53), (-2.0**63, -2**63),
                                (9.223372036854775e18, 2**63 - 1024),
                                (2.0**63, 2**63), (-0.0, 0)):
            self.assertEqual(round_number(value), expected)
            self.assertIs(type(round_number(value)), int)
        with self.assertRaises(ValueError):
            round_number(float("nan"))

    def test_screen_projection_rounds_dimensions_without_second_request(self):
        import figma_summary as summary

        docs = {"2:1": {"name": "홈", "children": [{}], "absoluteBoundingBox": {"width": 2.675, "height": 7.9998}},
                "1:2": {"absoluteBoundingBox": {"width": True}}}
        images = {"2:1": "s.png"}
        with patch.object(summary, "bundle_projection", return_value=None) as probe, \
             patch.object(summary, "_probe", return_value=None) as dimensions:
            expected = summary._screen_rows(docs, images)
            self.assertEqual([(r["width"], r["height"]) for r in expected], [(2.67, 8), (None, None)])
            dimensions.reset_mock()
            probe.reset_mock()
            probe.return_value = expected
            self.assertIs(summary._screen_rows(docs, images), expected)
            probe.assert_called_once()
            dimensions.assert_not_called()
            self.assertNotIn("children", probe.call_args.args[1][0]["2:1"])
            for bad in (expected[::-1], expected[:1], [dict(expected[0], width=True), expected[1]]):
                probe.return_value = bad
                self.assertEqual(summary._screen_rows(docs, images), expected)
            self.assertEqual(dimensions.call_count, 3)

    def test_summary_index_fallback_and_order(self):
        from figma_summary import _summary_index
        docs = {"a": {"id": "1-2", "name": "first"}, "b": {"id": "1:2"}, "c": {"id": "3:4"}}
        expected = ([docs["a"]], {"1:2": "first", "3:4": ""})
        with patch("figma_summary.bundle_projection", return_value=[[0, "1:2", True], [2, "3:4", False]]) as probe:
            self.assertEqual(_summary_index(docs, {"1:2"}), expected)
            self.assertEqual(probe.call_count, 1)
        for invalid in (None, [[True, "x", True]], [[3, "x", True]], [[0, "x", 1]],
                        [[2, "x", True], [1, "y", False]], [[0, "x", True], [1, "x", True]]):
            with patch("figma_summary.bundle_projection", return_value=invalid):
                self.assertEqual(_summary_index(docs, {"1:2"}), expected)

    def setUp(self) -> None:
        self.instance = {
            "id": "2:2",
            "name": "Card",
            "type": "INSTANCE",
            "componentId": "10:1",
            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 100, "height": 40},
            "children": [{"id": "2:3", "name": "Label", "type": "TEXT", "characters": "Hello"}],
        }
        self.frame = {
            "id": "2:1",
            "name": "Screen",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 375, "height": 812},
            "children": [self.instance],
        }
        self.section = {"id": "1:1", "name": "Flow", "type": "SECTION", "children": [self.frame]}
        self.documents = {"1:1": self.section, "2:1": self.frame}

    def test_layout_transport_omits_unrelated_data_and_keeps_child_positions(self):
        import figma_layout_analysis as layout
        from figma_native_probe import _summary_text

        leaf = {"id": "2:1", "type": "TEXT", "characters": "가" * 200000,
                "itemSpacing": 0.002, "fills": [{"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}]}
        docs = [{"id": "1:1", "fillGeometry": [{"path": "ignored"}], "children": [None, leaf]}]
        expected = layout._summarize_layout_nodes_reference(docs)
        self.assertIsNone(_summary_text(docs))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), patch.object(
                layout, "_probe", return_value={"layout_nodes_json": json.dumps(expected)}) as probe:
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_nodes(docs), expected)
            projected = probe.call_args.args[1]
            self.assertLess(len(_summary_text(projected)), 512)
            self.assertEqual(layout._summarize_layout_nodes_reference(projected), expected)
            self.assertIsNone(projected[0]["children"][0])
            self.assertNotIn("characters", projected[0]["children"][1])
            self.assertIs(docs[0]["children"][1], leaf)
            oversized = [leaf] * 32001
            self.assertIs(layout._layout_documents(oversized), oversized)

    def test_unicode_layout_overlap_and_text_run_ids(self):
        import figma_layout_analysis as layout
        from figma_summary import _layout_sources
        from figma_visibility_analysis import _build_inventory_reference

        child = {"id": "I١-２", "name": "본문", "type": "TEXT", "characters": "가",
                 "characterStyleOverrides": [1], "styleOverrideTable": {"1": {}}}
        docs = [{"id": "３-４", "children": [child]}, {"id": "I١:２", "visible": False}]
        rows = layout._summarize_layout_nodes_reference(docs)
        self.assertEqual([row["id"] for row in rows], ["３:４", "I١:２"])
        self.assertFalse(rows[1]["effectiveVisible"])
        self.assertEqual(rows[1]["parentId"], "３:４")
        rendered = set(_build_inventory_reference(rows)["renderedNodeIds"])
        selected, names = _layout_sources(docs, [[0], [0, 0]], rows, rendered)
        self.assertEqual(selected, [docs[0]])
        run = layout._summarize_text_runs_reference([child])[0]
        self.assertEqual(names[run["nodeId"]], "본문")

    def test_layout_source_paths_reuse_original_nodes_and_skip_summary_index(self):
        import figma_layout_analysis as layout
        from figma_summary import _layout_sources, _summary_index
        from figma_visibility_analysis import _build_inventory_reference

        self.section["children"].append({"id": "3:1", "visible": False, "name": "Hidden"})
        docs = list(self.documents.values())
        rows = layout._summarize_layout_nodes_reference(docs)
        inventory = _build_inventory_reference(rows)
        rendered = set(inventory["renderedNodeIds"])
        paths = [[0], [0, 0], [0, 0, 0], [0, 0, 0, 0], [0, 1]]
        expected = _summary_index(self.documents, rendered)
        indexed = _layout_sources(docs, paths, rows, rendered)
        self.assertEqual(indexed, expected)
        self.assertIs(indexed[0][2], self.instance)
        self.assertEqual(indexed[1]["3:1"], "Hidden")
        for bad in ([], paths[:-1], [[True], *paths[1:]], [[-1], *paths[1:]],
                    [[1], *paths[1:]], [*paths[:-1], [0, 3]], [*paths[:-1], [0, 0]]):
            self.assertIsNone(_layout_sources(docs, bad, rows, rendered))
        reply = {"layout_nodes_json": json.dumps(rows), "inventory_json": json.dumps(inventory),
                 "source_paths_json": json.dumps(paths)}
        inputs = dict(file_key="FILE", start_node_id="1:1", source_url=None, node_documents=self.documents,
                      flow_edges=[], image_paths={}, named_styles={}, style_node_details={}, variables={},
                      file_styles={}, warnings=[])
        def probe(operation, payload, source):
            if operation == "figma-layout-nodes":
                self.assertIs(payload["sourcePaths"], True)
                return reply
            return None
        with patch.object(layout, "_probe", side_effect=probe), patch(
                "figma_summary._summary_index", wraps=_summary_index) as fallback:
            result = build_summary(**inputs)
            fallback.assert_not_called()
            self.assertEqual(result["components"][0]["componentId"], "10:1")
            for invalid in ("{", "[]", json.dumps([[False], *paths[1:]])):
                reply["source_paths_json"] = invalid
                fallback.reset_mock()
                recovered = build_summary(**inputs)
                fallback.assert_called_once()
                self.assertEqual(recovered["components"], result["components"])

    def test_snapshot_metrics_use_visible_nodes_once_and_reject_bad_counts(self):
        import figma_layout_analysis as layout
        from figma_visibility_analysis import _build_inventory_reference

        self.section["itemSpacing"] = 0.002
        self.frame["rectangleCornerRadii"] = [4, 4, 6, 6]
        self.instance.update(visible=False, itemSpacing=12)
        rows = layout._summarize_layout_nodes_reference(list(self.documents.values()))
        inventory = _build_inventory_reference(rows)
        expected = layout._summarize_layout_metrics_reference([self.section, self.frame])
        self.assertEqual(expected["itemSpacing"], [{"value": "0.0", "count": 1}])
        reply = {"layout_nodes_json": json.dumps(rows), "inventory_json": json.dumps(inventory),
                 "source_paths_json": "[[0],[0,0],[0,0,0],[0,0,0,0]]",
                 "metrics_json": json.dumps(expected)}
        inputs = dict(file_key="FILE", start_node_id="1:1", source_url=None, node_documents=self.documents,
                      flow_edges=[], image_paths={}, named_styles={}, style_node_details={}, variables={},
                      file_styles={}, warnings=[])
        with patch.object(layout, "_probe", return_value=reply) as probe, patch.object(
                layout.LayoutAnalysis, "summarize_layout_metrics", wraps=layout._summarize_layout_metrics_reference
        ) as fallback:
            self.assertEqual(build_summary(**inputs)["layoutMetrics"], expected)
            self.assertTrue(probe.call_args_list[0].args[1]["includeMetrics"])
            fallback.assert_not_called()
            for invalid in ("{", "[]", json.dumps({"unknown": []}),
                            json.dumps({"itemSpacing": [{"value": "0", "count": True}]}),
                            json.dumps({"itemSpacing": [{"value": "0", "count": 3}]}),
                            json.dumps({"cornerRadius": [{"value": "4", "count": 1}] * 2})):
                fallback.reset_mock()
                reply["metrics_json"] = invalid
                self.assertEqual(build_summary(**inputs)["layoutMetrics"], expected)
                fallback.assert_called_once_with([self.section, self.frame])

    def test_anonymous_layout_rows_and_encoded_child_ids(self):
        import figma_layout_analysis as layout
        from figma_summary import _layout_sources
        from figma_visibility_analysis import _build_inventory_reference

        child = {"id": "I1-2%3B3-4", "itemSpacing": 4, "name": "Child"}
        docs = [{"children": [child], "itemSpacing": 99}]
        rows = layout._summarize_layout_nodes_reference(docs)
        inventory = _build_inventory_reference(rows)
        metrics = layout._summarize_layout_metrics_reference([child])
        paths = [[0], [0, 0]]
        reply = {"layout_nodes_json": json.dumps(rows), "inventory_json": json.dumps(inventory),
                 "source_paths_json": json.dumps(paths), "identified_metrics_json": json.dumps(metrics)}
        with patch.object(layout, "_probe", return_value=reply) as probe:
            self.assertEqual(layout.LayoutAnalysis.layout_snapshot(docs), (rows, inventory, paths, metrics))
            probe.assert_called_once()
            reply["metrics_json"] = reply.pop("identified_metrics_json")
            self.assertIsNone(layout.LayoutAnalysis.layout_snapshot(docs)[3])
        rendered = set(inventory["renderedNodeIds"])
        self.assertEqual(_layout_sources(docs, paths, rows, rendered), ([child], {"I1:2;3:4": "Child"}))
        child["id"] = "1-3"
        self.assertIsNone(_layout_sources(docs, paths, rows, rendered))

    def test_combined_layout_inventory_and_invalid_receipts(self) -> None:
        from copy import deepcopy
        import figma_layout_analysis as layout
        from figma_visibility_analysis import _build_inventory_reference

        self.section["visible"] = False
        docs = [self.frame, self.section, {"id": "9:9", "type": "FRAME"}]
        rows = layout._summarize_layout_nodes_reference(docs)
        inventory = _build_inventory_reference(rows)
        reply = {"layout_nodes_json": json.dumps(rows), "inventory_json": json.dumps(inventory)}
        projected = deepcopy(docs)
        del projected[0]["children"][0]["children"][0]["characters"]
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), patch.object(
                layout, "_probe", return_value=reply) as probe:
            self.assertEqual((rows, inventory), layout.LayoutAnalysis.layout_inventory(docs))
            probe.assert_called_once_with("figma-layout-nodes", {"documents": projected}, layout.__file__)
            self.assertEqual(self.instance["children"][0]["characters"], "Hello")
        for invalid in (None, {"layout_nodes_json": "[]"}, dict(reply, inventory_json="{"),
                        dict(reply, inventory_json=json.dumps(dict(inventory, excludedNodes=[])))):
            with patch.object(layout, "_probe", side_effect=[invalid, None]), patch(
                    "figma_visibility_analysis._probe", return_value=None):
                self.assertEqual((rows, inventory), layout.LayoutAnalysis.layout_inventory(docs))

    def test_direct_analyzers_count_overlapping_nodes_once(self) -> None:
        layout_nodes = summarize_layout_nodes(list(self.documents.values()))
        self.assertEqual([node["id"] for node in layout_nodes].count("2:1"), 1)
        self.assertEqual([node["id"] for node in layout_nodes].count("2:2"), 1)

        components = summarize_components(self.documents, component_index=None)
        self.assertEqual(components[0]["usageCount"], 1)
        blueprints = summarize_component_blueprints(self.documents, components)
        self.assertEqual(blueprints[0]["usageCount"], 1)

    def test_summary_deduplicates_layout_components_and_blueprints(self) -> None:
        self.frame["absoluteBoundingBox"] = {"width": 2.675, "height": 7.9998}
        summary = build_summary(
            file_key="FILE",
            start_node_id="1:1",
            source_url=None,
            node_documents=self.documents,
            flow_edges=[],
            image_paths={"2:1": "frames/screen.png"},
            named_styles={},
            style_node_details={},
            variables={},
            file_styles={},
            warnings=[],
        )
        layout_ids = [node["id"] for node in summary["layoutNodes"]]
        self.assertEqual([
            {"id": "1:1", "name": "Flow", "type": "SECTION",
             "width": None, "height": None, "imagePath": None},
            {"id": "2:1", "name": "Screen", "type": "FRAME",
             "width": 2.67, "height": 8, "imagePath": "frames/screen.png"},
        ], summary["screens"])
        self.assertEqual(len(layout_ids), len(set(layout_ids)))
        self.assertEqual(summary["components"][0]["usageCount"], 1)
        self.assertEqual(summary["componentBlueprints"][0]["usageCount"], 1)

    def test_hidden_ancestor_wins_when_overlapping_child_root_arrives_first(self) -> None:
        self.section["visible"] = False
        documents = {"2:1": self.frame, "1:1": self.section}

        layout_nodes = summarize_layout_nodes(list(documents.values()))
        by_id = {node["id"]: node for node in layout_nodes}

        self.assertFalse(by_id["2:1"]["effectiveVisible"])
        self.assertEqual(by_id["2:1"]["visibilityReasons"], ["ancestor:1:1.visible=false"])
        self.assertFalse(by_id["2:2"]["effectiveVisible"])
        self.assertEqual(by_id["2:2"]["visibilityReasons"], ["ancestor:1:1.visible=false"])

    def test_bundle_summary_uses_projection_receipts_in_the_artifact(self) -> None:
        self.section["children"].append({"id": "3:1", "type": "FRAME", "visible": False})
        self.instance["children"].append({"id": "2:4", "type": "VECTOR", "name": "Icon"})
        self.instance["transitionNodeID"] = "2:1"
        inputs = dict(
            file_key="FILE", start_node_id="1:1", source_url=None, node_documents=self.documents,
            flow_edges=[{"fromNodeId": "2-2", "toNodeId": "2:1"},
                        {"fromNodeId": "3:1", "toNodeId": "2:1"}],
            image_paths={"2:1": "frames/screen.png"}, named_styles={}, style_node_details={},
            variables={}, file_styles={"5:1": {"name": "Brand", "styleType": "FILL"}},
            warnings=[],
        )
        seen = []

        def receipt(operation, request, source):
            self.assertEqual(operation, "figma-bundle-projection")
            kind, payload = request
            seen.append(kind)
            if kind == "summary-index":
                self.assertEqual(payload[0], ["1:1", "2:1", "2:2", "2:3", "2:4", "3:1", "2:1", "2:2", "2:3", "2:4"])
                self.assertNotIn("3:1", payload[1])
                return [[i, key, key in payload[1]] for i, key in enumerate(payload[0][:6])]
            if kind == "screen-rows":
                return [
                    {"id": "1:1", "name": "Flow", "type": "SECTION",
                     "width": None, "height": None, "imagePath": None},
                    {"id": "2:1", "name": "Screen", "type": "FRAME",
                     "width": 375, "height": 812, "imagePath": "frames/screen.png"},
                ]
            if kind == "prototype-links":
                self.assertEqual(len(payload[0]), 1)
                self.assertEqual(payload[2]["2:1"], "Screen")
                self.assertIn("2:2", payload[3])
                self.assertNotIn("children", payload[0][0])
                return [reference["flowInteractions"],
                        [{"fromNodeId": "2-2", "toNodeId": "2:1", "toName": "Screen"}]]
            if kind == "component-labels":
                return [["10:1", "Card"]]
            if kind == "referenced-style-order":
                return [0]
            self.fail(f"unexpected projection: {kind}")

        with patch("figma_native_probe.request", return_value=None), patch("figma_native_probe.extraction_rows", return_value=None):
            reference = build_summary(**inputs)
        with patch("figma_native_probe.request", return_value=None), patch("figma_native_probe.extraction_rows", side_effect=receipt):
            projected = build_summary(**inputs)
        del reference["meta"]["generatedAt"], projected["meta"]["generatedAt"]
        self.assertEqual(projected, reference)
        self.assertEqual(seen, [
            "screen-rows", "summary-index", "prototype-links",
            "component-labels", "referenced-style-order",
        ])

    def test_flow_links_recover_invalid_sections_independently(self):
        from figma_summary import _flow_links

        from figma_interaction_analysis import _summarize_flow_interactions_reference
        nodes = [{"id": "1:1", "transitionNodeID": "2-1"}]
        interactions = _summarize_flow_interactions_reference(nodes)
        edges = [{"fromNodeId": "1-1", "toNodeId": "2:1"}, {"fromNodeId": "3:1"}]
        args = nodes, edges, {"2:1": "Screen"}, {"1:1"}
        expected = ([dict(interactions[0], toName="Screen")], [dict(edges[0], toName="Screen")])
        for invalid in (None, [], [None, None], [[{"toName": "Screen"}], None], [[], [{"toName": False}]]):
            with patch("figma_summary.bundle_projection", return_value=invalid) as probe:
                self.assertEqual(_flow_links(*args), expected)
                probe.assert_called_once()
        with patch("figma_summary.bundle_projection") as unused:
            self.assertEqual(_flow_links([{"id": "1:1"}], [], {}, set()), ([], []))
            unused.assert_not_called()
        with patch("figma_summary.bundle_projection", return_value=[expected[0], None]), \
                patch("figma_summary.summarize_flow_interactions", side_effect=AssertionError("duplicate extraction")):
            linked, visible = _flow_links(*args)
            self.assertIs(linked, expected[0])
            self.assertEqual(visible, expected[1])

    def test_catalog_projection_keeps_non_instance_overlap_and_order(self):
        import figma_component_analysis as catalog

        child = {"id": "1:2", "type": "INSTANCE", "name": "Card", "componentId": "3:4",
                 "componentProperties": {"Size": {"type": "VARIANT", "value": "S"}}}
        docs = {"A": {"id": "1-1", "characters": "한" * 200000, "children": [None, child]},
                "B": dict(child, id="1:1", componentId="3:5")}
        with patch.dict("os.environ", MORU_LAUNCHER_BACKEND="auto"):
            projected = catalog._catalog_documents(docs)
            cycle = {"children": []}
            cycle["children"].append(cycle)
            nested = {"A": cycle}
            self.assertIsNone(catalog._catalog_documents(nested))
            self.assertIsNone(catalog._catalog_documents({"A": {"children": [{}] * 32000}}))
            self.assertIsNone(catalog._catalog_documents({"A": {"children": True}}))
        self.assertLess(len(json.dumps(projected)), 512)
        expected = catalog._summarize_components(docs, None)
        self.assertEqual([row["componentId"] for row in expected], ["3:4"])
        self.assertEqual(projected, {"A": ["1-1", child], "B": [docs["B"]]})
        restored = {screen: {"children": [{"id": v} if type(v) is str else v for v in rows]}
                    for screen, rows in projected.items()}
        self.assertEqual(catalog._summarize_components(restored, None), expected)
        self.assertEqual(catalog._summarize_components(restored, None, set()), [])

    def test_deep_wide_component_usage_shares_one_screen_ordered_packet(self):
        import figma_component_analysis as catalog
        from figma_native_probe import _summary_text

        first = {"id": "3-1", "type": "INSTANCE", "name": "Button", "componentId": "9-1",
                 "componentProperties": {"Size": {"type": "VARIANT", "value": "S"}}}
        nested = first
        for _ in range(64):
            nested = {"type": "FRAME", "children": [nested]}
        docs = {"Z": {"children": [{"id": f"1-{i}"} for i in range(11000)] + [nested]},
                "A": {"children": [dict(first, id="1:8", componentId="8:1"),
                                   dict(first, id="3:1"), dict(first, id="3:2")]}}
        included = {"1:8", "3:1", "3:2"}
        meta = {"components": {"9:1": {"name": "Primary", "componentSetId": "4-2"}},
                "componentSets": {"4:2": {"name": "Buttons"}}}
        self.assertIsNone(_summary_text(docs))
        expected = catalog._summarize_components(docs, meta, included)
        self.assertEqual(expected[0]["usedInScreens"], ["Z", "A"])
        self.assertEqual(expected[0]["instanceNodeIds"], ["3:1", "3:2"])
        receipt = {"rows_json": json.dumps(expected), "labels_json": '["Buttons"]', "observations": 11004}

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-component-catalog")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertNotIn("documents", packet)
            self.assertEqual(list(packet["screenRows"]), ["Z", "A"])
            self.assertEqual(packet["screenRows"]["Z"][-1], first)
            self.assertEqual(packet["screenRows"]["Z"][8], "1-8")
            output = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, output, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            with patch.object(catalog, "_summarize_components", side_effect=AssertionError("unexpected retry")):
                self.assertEqual(catalog.ComponentAnalysis.catalog(docs, meta, included),
                                 (expected, {"9:1": "Buttons"}))
            run.assert_called_once()
            for invalid in (None, False, 11003):
                receipt.update(observations=invalid, rows_json="[]")
                self.assertEqual(catalog.ComponentAnalysis.catalog(docs, meta, included), (expected, None))

    def test_catalog_labels_keep_set_priority_and_isolate_invalid_receipts(self):
        import figma_component_analysis as catalog

        rows = [{"componentId": "10:1", "name": "Card", "componentSetName": "Cards"},
                {"componentId": "10:2", "name": "화면"}, {"componentId": "10:3"}]
        names = ["Cards", "화면", ""]
        reply = {"rows_json": json.dumps(rows), "labels_json": json.dumps(names)}
        with patch.object(catalog, "_probe", return_value=reply) as probe:
            self.assertEqual(catalog.ComponentAnalysis.catalog({}, None, None),
                             (rows, {"10:1": "Cards", "10:2": "화면", "10:3": ""}))
            self.assertIs(probe.call_args.args[1]["includeLabels"], True)
            self.assertEqual(catalog.ComponentAnalysis.summarize_components({}, None), rows)
            self.assertNotIn("includeLabels", probe.call_args.args[1])
            for invalid in ("{", None, "[]", json.dumps(names[::-1]), json.dumps(["Cards", False, ""])):
                reply["labels_json"] = invalid
                self.assertEqual(catalog.ComponentAnalysis.catalog({}, None, None), (rows, None))

    def test_offline_summary_routes_blueprints_and_referenced_styles_through_transport(self) -> None:
        seen = set()
        receipts = {
            "figma-component-blueprints": ("rows_json", [{"componentId": "10:1", "name": "Native Card"}]),
            "figma-referenced-styles": (
                "catalogs_json", {"colorStyles": [{"name": "Native Brand"}], "textStyles": [], "effectStyles": []},
            ),
        }

        def run(command, **kwargs):
            operation = command[-1]
            if operation not in receipts:
                return subprocess.CompletedProcess(command, 125, b"", b"")
            self.assertEqual(command[-2], "--completion-probe")
            self.assertNotIn("FIGMA_TOKEN", kwargs["env"])
            payload = json.loads(kwargs["input"])
            self.assertEqual(json.loads(payload["text"])["documents"], self.documents)
            seen.add(operation)
            key, result = receipts[operation]
            body = json.dumps({"schema_version": 1, "result": {key: json.dumps(result)}}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "", "FIGMA_TOKEN": "fixture"}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=run):
            summary = build_summary(
                file_key="FILE", start_node_id="1:1", source_url=None, node_documents=self.documents,
                flow_edges=[], image_paths={}, named_styles={}, style_node_details={}, variables={},
                file_styles={"5:1": {"name": "Brand", "styleType": "FILL"}}, warnings=[],
            )
        self.assertEqual(seen, set(receipts))
        self.assertEqual(summary["componentBlueprints"][0]["name"], "Native Card")
        self.assertEqual(summary["referencedStyles"]["colorStyles"][0]["name"], "Native Brand")


class EffectCandidateTests(unittest.TestCase):
    def test_standalone_paint_sections_use_only_required_inputs_and_decline_bad_rows(self):
        import figma_color_analysis as color
        from figma_analyze import summarize_colors, summarize_gradients, summarize_effects

        red = {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}
        gradient = {"type": "GRADIENT_LINEAR", "gradientStops": []}
        nodes = [{"name": "첫", "fills": [red, gradient], "effects": [self.SHADOW], "children": [{}]},
                 {"name": "unrelated", "characters": "unused"}]
        variables = {"variables": [{"id": "x", "name": "brand", "valuesByMode": {"key": "unused"}}]}
        for kind, call, expected in (
            ("solid-colors", lambda: summarize_colors(nodes, variables), color._summarize_colors(nodes, variables)),
            ("gradients", lambda: summarize_gradients(nodes), color._summarize_gradients(nodes)),
            ("effects", lambda: summarize_effects(nodes), color._summarize_effects(nodes)),
        ):
            with patch.object(color, "bundle_projection", return_value=expected) as probe:
                self.assertIs(call(), expected)
                probe.assert_called_once()
                operation, data, _ = probe.call_args.args
                self.assertEqual(operation, kind)
                projected = data["nodes"] if kind == "solid-colors" else data
                self.assertEqual(len(projected), 1)
                self.assertNotIn("children", projected[0])
                self.assertNotIn("valuesByMode", json.dumps(data))
                self.assertEqual("effects" in projected[0], kind == "effects")
                for invalid in (None, [False], [{}], [dict(expected[0], count=True)]):
                    probe.return_value = invalid
                    self.assertEqual(call(), expected)

    def test_candidate_iterables_skip_nonobjects_but_keep_binding_indices(self):
        import figma_color_analysis as color

        red = {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}
        for raw in ("ignored", {"ignored": red}, False, 0):
            nodes = [{"fills": raw, "strokes": raw, "background": raw, "effects": raw},
                     {"fills": [None, red], "boundVariables": {"fills": ["wrong", "right"]}}]
            self.assertEqual(color._summarize_colors(nodes, {})[0]["boundVariableIds"], ["right"])
            self.assertEqual(color._summarize_gradients(nodes), [])
            self.assertEqual(color._summarize_effects(nodes), [])
        for bad in (True, 1):
            with self.assertRaises(TypeError):
                color._summarize_colors([{"fills": bad}], {})
            with self.assertRaises(TypeError):
                color._summarize_gradients([{"background": bad}])
            with self.assertRaises(TypeError):
                color._summarize_effects([{"effects": bad}])

    SHADOW = {"type": "DROP_SHADOW", "color": {"r": 0, "g": 0, "b": 0, "a": 0.25},
              "offset": {"x": 0.0004, "y": 2.675}, "radius": 4.0, "spread": True}
    NODES = [{"name": "카드", "effects": [SHADOW, {**SHADOW, "visible": False}, "skip",
                                         {"type": "LAYER_BLUR", "radius": 8.123}]},
             {"name": "카드", "effects": [{**SHADOW, "radius": 4}, {"type": "INNER_SHADOW", "color": {"r": 1}}]},
             {"effects": [{"type": "BACKGROUND_BLUR"}, {"type": None}, {}]},
             {"name": "빈", "effects": {}}, {"name": "", "effects": [{"type": "LAYER_BLUR", "radius": 8.123}]}]

    def test_reference_fallback_preserves_order_rounding_defaults_and_sources(self) -> None:
        import figma_color_analysis as color

        with patch.object(color, "_probe", return_value=None), patch.object(
                color, "_summarize_effects", side_effect=AssertionError("eager Python effects")):
            colors, gradients, deferred = color.ColorAnalysis.summarize_paint_effect_candidates(self.NODES, {})
        self.assertEqual(([], [], None), (colors, gradients, deferred))
        effects = color.ColorAnalysis.summarize_effects(self.NODES)
        self.assertEqual([
            {"type": "DROP_SHADOW", "color": "#00000040", "offsetX": 0, "offsetY": 2.67, "radius": 4,
             "spread": None, "count": 2, "sources": ["카드"]},
            {"type": "LAYER_BLUR", "radius": 8.12, "count": 2, "sources": ["카드"]},
            {"type": "INNER_SHADOW", "color": None, "offsetX": None, "offsetY": None, "radius": None,
             "spread": None, "count": 1, "sources": ["카드"]},
            {"type": "BACKGROUND_BLUR", "radius": None, "count": 1, "sources": []},
            {"type": None, "count": 1, "sources": []},
            {"type": "", "count": 1, "sources": []},
        ], effects)
        for effect in ({"type": "DROP_SHADOW", "offset": None}, {"type": ["DROP_SHADOW"]}):
            with self.subTest(effect=effect), self.assertRaises((AttributeError, TypeError)):
                color.ColorAnalysis.summarize_effects([{"name": "n", "effects": [effect]}])

    def test_summary_keeps_python_exception_order_for_deferred_effects(self) -> None:
        import figma_color_analysis as color

        frame = {"id": "1:1", "name": "F", "type": "FRAME", "effects": [{"type": "DROP_SHADOW", "offset": None}],
                 "absoluteBoundingBox": {"x": 0, "y": 0, "width": 10, "height": 10}}
        arguments = dict(file_key="FILE", start_node_id="1:1", source_url=None, node_documents={"1:1": frame},
                         flow_edges=[], image_paths={}, named_styles={}, style_node_details={}, variables={},
                         file_styles={}, warnings=[])
        declined = {"colors_json": "[]", "gradients_json": "[]", "effects_json": None}
        with patch.object(color, "_probe", return_value=declined), patch.object(
                color.ColorAnalysis, "summarize_text_styles", side_effect=RuntimeError("text styles first")), \
                self.assertRaisesRegex(RuntimeError, "text styles first"):
            build_summary(**arguments)
        with patch.object(color, "_probe", return_value=declined), self.assertRaises(AttributeError):
            build_summary(**arguments)

    def test_native_receipt_carries_effects_for_the_summary_bundle(self) -> None:
        import figma_color_analysis as color

        receipt = {"colors_json": "[]", "gradients_json": "[]", "effects_json": '[{"type": "", "count": 1, "sources": []}]'}
        with patch.object(color, "_probe", return_value=receipt) as probe, patch.object(
                color, "_summarize_effects", side_effect=AssertionError("Python effects")):
            bundled = color.ColorAnalysis.summarize_paint_effect_candidates(self.NODES, {})
        self.assertEqual(([], [], [{"type": "", "count": 1, "sources": []}]), bundled)
        probe.assert_called_once()
        self.assertTrue(all("effects" in node for node in probe.call_args.args[1]["nodes"]))
        native_red = '[{"hex": "#FF0000", "count": 1, "sources": ["n (fills)"]}]'
        for receipt in ({"colors_json": native_red, "gradients_json": "[]"},
                        {"colors_json": native_red, "gradients_json": "[]", "effects_json": None}):
            with self.subTest(receipt=receipt), patch.object(color, "_probe", return_value=receipt) as probe, \
                    patch.object(color, "_summarize_colors", side_effect=AssertionError("Python colors")), \
                    patch.object(color, "_summarize_effects", side_effect=AssertionError("eager Python effects")):
                bundled = color.ColorAnalysis.summarize_paint_effect_candidates(self.NODES, {})
            self.assertEqual(([{"hex": "#FF0000", "count": 1, "sources": ["n (fills)"]}], [], None), bundled)
            probe.assert_called_once()
        for receipt in ({"colors_json": "[]", "gradients_json": "[]", "effects_json": 1},
                        {"colors_json": "[]", "gradients_json": "[]", "effects_json": "[]", "extra": "[]"},
                        {"colors_json": "[]", "effects_json": "[]"}):
            with self.subTest(receipt=receipt), patch.object(color, "_probe", return_value=receipt):
                self.assertIsNone(color._native_paint_candidates(self.NODES, {}))


if __name__ == "__main__":
    unittest.main()
