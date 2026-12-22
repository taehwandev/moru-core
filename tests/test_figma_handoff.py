from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

import json
import tempfile
import unittest
import urllib.parse
from types import SimpleNamespace

from figma_api import _retry_delay_seconds
from figma_flow_fetch import FigmaFlowFetcher, _chunk_node_ids
from figma_render import FigmaRenderer
from figma_analyze import (
    summarize_colors,
    summarize_flow_interactions,
    summarize_gradients,
    summarize_layout_nodes,
    summarize_layout_metrics,
    summarize_text_styles,
    summarize_text_runs,
)
from figma_parse import build_referenced_styles, parse_variables
from figma_report import _format_gradient, build_manifest, build_summary, render_markdown
from figma_util import paint_to_hex, parse_gradient_paint, resolve_figma_target, round_number


class FigmaHandoffRegressionTests(unittest.TestCase):
    def test_exclusion_groups_charge_every_hidden_node_and_preserve_local_order(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md

        reasons = [[], [""], ["private-why"], ["", ""]]
        hidden = [dict(id=f"private-{i}", name="숨김\0{}", type="FRAME", reasons=[])
                  for i in range(28000)]
        for i in range(1, 4):
            hidden[i]["reasons"] = reasons[i]
            hidden[-i]["reasons"] = reasons[i]
        visible = ["local"] * 3992
        inventory = dict(renderedNodeIds=visible, excludedNodes=hidden)
        summary = dict(meta=dict(fileKey="k", startNodeId="a", generatedAt="t"),
                       screens=[], flowEdges=[], layoutMetrics={}, assetCandidates=[], colors=[], textStyles=[],
                       warnings=[], implementationInventory=inventory)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = render_markdown(summary)
        templates = [dict(id="\0", name="\0", type="\0", reasons=values)
                     for values in ([], [""], ["\0"], ["\0", "\0"])]
        sample = dict(summary, implementationInventory=dict(inventory, excludedNodes=templates))
        lines = md._markdown_overview_reference(sample)
        start = lines.index("## Implementation Visibility Gate") + 3
        lines[start] = lines[start].replace("the 4 nodes", "the 28000 nodes")
        first = lines.index("## Do Not Implement — Excluded Nodes") + 2
        self.assertGreater(len(json.dumps([lines[first]] * len(hidden))), 1024 * 1024)
        receipt = dict(layout_rows=[], markdown_overview=lines, markdown_layout=md._markdown_layout_reference(summary))

        def reply(command, **kwargs):
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private-", text)
            self.assertNotIn("local", text)
            packet = json.loads(text)
            self.assertEqual(packet["exclusions"], [3992, [0, -1, 1, 2], [27994, 2, 2, 2]])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_format_excluded_node", side_effect=AssertionError("Python inventory")):
            self.assertTrue(render_markdown(summary) == expected)
            self.assertTrue(md._render_sections(summary) == expected)
            self.assertEqual(run.call_count, 2)
        for stale in (lines[:first] + lines[first + 1:], lines[:start] + ["wrong total"] + lines[start+1:],
                      lines[:first + 2] + [lines[first]] + lines[first + 3:]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=dict(receipt, markdown_overview=stale)):
                self.assertTrue(md._render_sections(summary) == expected)

    def test_exclusion_group_budget_rejects_the_first_excess_reason(self):
        from unittest.mock import patch
        import figma_markdown as md

        inventory = dict(excludedNodes=[dict(id="hidden", reasons=["one"])] * 16000, renderedNodeIds=[])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            data = dict(implementationInventory=inventory, layoutMetrics={})
            self.assertEqual(md._dense_sections(data), {})
            self.assertEqual(send.call_args.args[1]["exclusions"], [0, [1], [16000]])
            inventory["excludedNodes"][-1] = dict(reasons=["one", "extra"])
            self.assertEqual(md._dense_sections(data), {})
            inventory["excludedNodes"][-1] = dict(reasons=[False])
            self.assertEqual(md._dense_sections(data), {})
            send.assert_called_once()

    def test_candidate_report_bounds_visible_rows_without_layout_pressure(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        def rows(n, **fields):
            return [dict(fields, id=str(i), name=str(i), count=i, usageCount=i) for i in range(n)]

        sources = ["첫", "B", "C", "private-source"]
        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"), screens=[], flowEdges=[],
                       layoutMetrics={"z": rows(8500, value=-0.0), "a": rows(2, value=1.5), "empty": []},
                       colors=rows(2000, hex="#012", sources=sources, boundVariableIds=["id", "private-var"]),
                       gradients=rows(300, type="LINEAR", sources=sources),
                       textStyles=rows(21, samples=sources), textRuns=rows(125, nodeId="hi", text="하\n🙂"),
                       effects=rows(200, type="LAYER_BLUR", sources=sources),
                       assetInventory=rows(4700, type="VECTOR", nameUnclear=True),
                       assetCandidates=rows(8500, nearestComponentName="구성"), warnings=["last"])
        summary["assetCandidates"][50] = None
        self.assertIsNone(_summary_text({"summary": summary, "markdown_only": True}))
        candidates, layout = md._markdown_candidates_reference, md._markdown_layout_reference
        expected = md._render_sections(summary, layout=layout(summary))
        receipt = dict(layout_rows=[], display_rows=[20, 20, 20, 60, 20, 60, 50, 10, 2, 0],
                       markdown_candidates=candidates(summary), markdown_layout=layout(summary))

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private-", text)
            packet = json.loads(text)
            self.assertEqual(packet["display_totals"], [2000, 300, 21, 125, 200, 4700, 8500, 8500, 2, 0])
            view = packet["markdown_view"]
            self.assertEqual(len(view["assetCandidates"]), 50)
            self.assertEqual(list(map(len, view["layoutMetrics"].values())), [10, 2, 0])
            self.assertEqual(candidates(view), receipt["markdown_candidates"])
            self.assertEqual(layout(view), receipt["markdown_layout"])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_markdown_candidates_reference", side_effect=AssertionError("Python candidates")), \
             patch.object(md, "_markdown_layout_reference", side_effect=AssertionError("Python layout")):
            self.assertEqual(render_markdown(summary), expected)
            self.assertEqual(md._render_sections(summary), expected)
            self.assertEqual(run.call_count, 2)
        for change in (dict(display_rows=receipt["display_rows"][:-1] + [False]),
                       dict(display_rows=receipt["display_rows"][:-1]),
                       dict(markdown_candidates=receipt["markdown_candidates"][:-1]),
                       dict(markdown_layout=[line.replace("- `49` ", "- `50` ") for line in receipt["markdown_layout"]]),
                       dict(markdown_layout=[line.replace("- z:", "- a:") for line in receipt["markdown_layout"]])):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=dict(receipt, **change)):
                self.assertEqual(md._render_sections(summary), expected)

    def test_candidate_report_declines_overflow_and_preserves_bad_visible_rows(self):
        from unittest.mock import patch
        import figma_markdown as md

        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"), screens=[], flowEdges=[],
                       colors=[], textStyles=[], layoutMetrics={"a": [dict(value=2, count=10)] * 31951},
                       assetCandidates=[dict(id="ok")] * 50, warnings=[])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            self.assertEqual(md._dense_sections(summary), {})
            send.assert_not_called()
            summary["layoutMetrics"]["a"].pop()
            summary["assetCandidates"][49] = {}
            with self.assertRaises(KeyError):
                md._render_sections(summary)
            self.assertEqual(send.call_args.args[1]["display_totals"][-1], 31950)

    def test_screen_report_keeps_paths_local_and_distinguishes_signed_dimensions(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        widths = [12, 12.0, 0.0, -0.0, None]
        screens = [dict(id=str(i), name="화면\0{}", type="FRAME", width=widths[i % 5], height=40,
                        imagePath="private/{}\n\0" + str(i) if i % 3 else None, ignored="omitted")
                   for i in range(12000)]
        summary = dict(meta=dict(fileKey="k", startNodeId="1", generatedAt="t"), screens=screens,
                       flowEdges=[], layoutMetrics={}, colors=[], textStyles=[], assetCandidates=[], warnings=[])
        self.assertIsNone(_summary_text({"summary": summary, "markdown_only": True}))
        parts = {"markdown_" + k: getattr(md, "_markdown_" + k + "_reference")(summary)
                 for k in ("overview", "tokens", "candidates", "layout")}
        expected = "\n".join(line for part in parts.values() for line in part) + "\n"
        reference = md._markdown_overview_reference
        slots = [dict(row, imagePath="\0" if row["imagePath"] else None) for row in screens]
        lines = reference(dict(summary, screens=slots))
        receipt = dict(parts, layout_rows=[], markdown_overview=lines)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private/", text)
            self.assertNotIn("omitted", text)
            data = json.loads(text)
            labels, order = data["screen_groups"]
            view = data["markdown_view"]
            table = view["screens"]
            self.assertEqual(len(table), 10)
            self.assertEqual(len(labels), len(order))
            self.assertEqual(len(order), 12000)
            restored = []
            for label, slot in zip(labels, order):
                key, name = label.split("\0", 1)
                restored.append(dict(table[slot], id=key, name=name))
            self.assertTrue(reference(dict(view, screens=restored)) == lines)
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_markdown_overview_reference", side_effect=AssertionError("Python screens")):
            self.assertTrue(render_markdown(summary) == expected)
            self.assertTrue(md._render_sections(summary) == expected)
            self.assertEqual(run.call_count, 2)
        start = lines.index("## Screens") + 2
        for stale in (lines[:start] + lines[start + 1:], [s.replace("-0.0x", "0.0x") for s in lines],
                      [s.replace("image: `\0`", "image: `bad`") for s in lines],
                      [s.replace("- `10`", "- `20`") for s in lines]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=dict(receipt, markdown_overview=stale)), \
                 patch.object(md, "_markdown_overview_reference", wraps=reference) as fallback:
                self.assertTrue(md._render_sections(summary) == expected)
                fallback.assert_called_once()

    def test_screen_report_keeps_unrepresentable_ids_and_missing_fields_local(self):
        from unittest.mock import patch
        import figma_markdown as md

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            for bad in ({"id":"a\0b"}, {"id":"ok","imagePath":True}, {"id":"ok","width":[]}, {}):
                screens = [dict(id=str(i), type="FRAME", width=2, height=1) for i in range(3500)] + [bad]
                self.assertEqual(md._dense_sections(dict(screens=screens, layoutMetrics={})), {})
            send.assert_not_called()

    def test_token_report_shares_rendering_without_merging_labels_or_remote_markers(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        summary = dict(meta=dict(fileKey="k", startNodeId="1", generatedAt="t"), screens=[],
                       flowEdges=[], layoutMetrics={}, colors=[], textStyles=[], assetCandidates=[], warnings=[])
        fields = ("colorStyles", "textStyles", "effectStyles")
        for key in ("designTokens", "referencedStyles"):
            groups = summary[key] = {field: [] for field in fields}
            for i in range(800):
                rows = [dict(hexValues=[] if i % 2 else ["#000000"], hex="#ABCDEF"),
                        dict(fontFamily="한글", fontWeight=400, fontSize=15, lineHeightPercent=110,
                             letterSpacing=0 if i % 2 else None),
                        dict(effects=[dict(type="DROP_SHADOW", offsetX=1, offsetY=2, radius=i % 2)])]
                for field, row in zip(fields, rows):
                    groups[field].append(dict(row, name=f"{field}/{i}", styleId=f"omitted-{i}",
                                              description="한\n{}" if i % 3 else "", remote=i % 3 == 1))
        self.assertIsNone(_summary_text({"summary": summary, "markdown_only": True}))
        parts = {"markdown_" + k: getattr(md, "_markdown_" + k + "_reference")(summary)
                 for k in ("overview", "tokens", "candidates", "layout")}
        receipt = dict(parts, layout_rows=[])
        expected = "\n".join(line for part in parts.values() for line in part) + "\n"
        self.assertIn("colorStyles/1` (color details unavailable)", expected)
        self.assertIn("colorStyles/1` `#ABCDEF` [remote]", expected)
        self.assertIn("textStyles/1` 한글 400 15px lh=110(PERCENT) ls=0()", expected)
        reference = md._markdown_tokens_reference

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("omitted-", text)
            data = json.loads(text)
            view = data["markdown_view"]
            self.assertEqual(len(data["style_groups"]), 6)
            for i, (order, names, suffixes) in enumerate(data["style_groups"]):
                group = view["referencedStyles" if i >= 3 else "designTokens"]
                field = fields[i % 3]
                samples = group[field]
                self.assertEqual(len(samples), 2)
                self.assertEqual(order, [0, 1] * 400)
                suffix = "remote" if i >= 3 else "description"
                group[field] = [dict(samples[slot], name=name, **{suffix: extra})
                                for slot, name, extra in zip(order, names, suffixes)]
            self.assertEqual(reference(view), parts["markdown_tokens"])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_markdown_tokens_reference", side_effect=AssertionError("Python tokens")):
            self.assertTrue(render_markdown(summary) == expected)
            self.assertTrue(md._render_sections(summary) == expected)
            self.assertEqual(run.call_count, 2)
        self.assertIn("styleId", summary["designTokens"]["textStyles"][0])
        lines = parts["markdown_tokens"]
        for stale in (lines[:-1], [line.replace("colorStyles/2", "colorStyles/1") for line in lines],
                      [line.replace(" [remote]", "") for line in lines], [line.replace(" — 한", "") for line in lines],
                      [line.replace("effectStyles/5` DROP", "effectStyles/5` INSET") for line in lines]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=dict(receipt, markdown_tokens=stale)), \
                 patch.object(md, "_markdown_tokens_reference", wraps=reference) as fallback:
                self.assertTrue(md._render_sections(summary) == expected)
                fallback.assert_called_once()

    def test_style_projection_preserves_invalid_descriptions_and_distinct_samples(self):
        from unittest.mock import patch
        import figma_markdown as md

        styles = [dict(name="A", fontFamily="sans", fontSize=i) for i in range(2000)]
        summary = dict(designTokens=dict(textStyles=styles), layoutMetrics={})
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            self.assertEqual(md._dense_sections(summary), {})
            styles[-1] = dict(styles[0], description=True)
            self.assertEqual(md._dense_sections(summary), {})
            with self.assertRaises(TypeError):
                md._markdown_tokens_reference(summary)
            send.assert_not_called()

    def test_large_prototype_replays_edges_and_limits_interaction_details(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        names = ("도착", "", "again\n{}")
        edges = [dict(fromNodeId=str(i), fromName="A", toNodeId=str(j + 100),
                      toName=names[j % 3], ignored="private") for i in range(80) for j in range(100)]
        edges[-1] = dict(edges[0], toName="other")
        actions = [dict(fromNodeId=str(i), actionType="NODE", toNodeId="2",
                        transition=dict(type="DISSOLVE", durationSeconds=0),
                        destinationSource="transitionNodeID", ignored="private") for i in range(120)]
        summary = dict(meta=dict(fileKey="k", startNodeId="1", generatedAt="t"), screens=[],
                       flowEdges=edges, flowInteractions=actions + [None] * 11880,
                       layoutMetrics={}, colors=[], textStyles=[], assetCandidates=[], warnings=[])
        self.assertIsNone(_summary_text({"summary": summary, "markdown_only": True}))
        parts = {"markdown_" + k: getattr(md, "_markdown_" + k + "_reference")(summary)
                 for k in ("overview", "tokens", "candidates", "layout")}
        expected = "\n".join(line for part in parts.values() for line in part) + "\n"
        receipt = dict(parts, layout_rows=[])
        self.assertIn("11880 more", expected)
        self.assertEqual(expected.count("DISSOLVE, 0s"), 120)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            data = json.loads(text)
            total, order = data["prototype"]
            self.assertEqual(total, 12000)
            self.assertEqual(len(order), 16000)
            self.assertEqual(order[:4], [0, 1, 0, 2])
            self.assertEqual(order[-2:], [0, 180])
            view = data["markdown_view"]
            self.assertEqual(len(view["flowEdges"]), 362)
            self.assertEqual(view["flowEdges"][-2:], ["100", "other"])
            self.assertEqual([(view["flowEdges"][2 * i], view["flowEdges"][2 * i + 1]) for i in order],
                             [pair for e in edges for pair in ((e["fromNodeId"], e["fromName"]),
                                                               (e["toNodeId"], e["toName"]))])
            self.assertEqual(len(view["flowInteractions"]), 120)
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        reference = md._markdown_overview_reference
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_markdown_overview_reference", side_effect=AssertionError("Python flow")):
            self.assertTrue(render_markdown(summary) == expected)
            self.assertTrue(md._render_sections(summary) == expected)
            self.assertEqual(run.call_count, 2)
        lines = parts["markdown_overview"]
        start = lines.index("## Prototype Flow Edges") + 2
        swapped = list(lines)
        swapped[start + 4] = swapped[start + 5]
        for bad in (swapped, lines[:start] + lines[start + 1:], lines[:-1], lines[:-2] + lines[-1:],
                    lines[:-1] + ["- ... and 1 more"]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=dict(receipt, markdown_overview=bad)), \
                 patch.object(md, "_markdown_overview_reference", wraps=reference) as fallback:
                self.assertTrue(md._render_sections(summary) == expected)
                fallback.assert_called_once()

    def test_invalid_prototype_keeps_reference_errors_and_budget(self):
        from unittest.mock import patch
        import figma_markdown as md
        summary = dict(meta=dict(fileKey="k", startNodeId="1", generatedAt="t"), screens=[],
                       flowEdges=[dict(fromNodeId="a", toNodeId="b", toName=3)],
                       flowInteractions=[dict(fromNodeId="a")] * 121, layoutMetrics={})
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            self.assertEqual(md._dense_sections(summary), {})
            with self.assertRaises(TypeError):
                md._markdown_overview_reference(summary)
            summary["flowEdges"][0]["toName"] = ""
            summary["flowInteractions"] = [{}] * 121
            self.assertEqual(md._dense_sections(summary), {})
            with self.assertRaises(KeyError):
                md._markdown_overview_reference(summary)
            summary["flowInteractions"] = [dict(fromNodeId="a")] * 32000
            self.assertEqual(md._dense_sections(summary), {})
            send.assert_not_called()

    def test_component_report_projects_screen_counts_and_nested_blueprint_windows(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        components = [dict(componentId=str(i), componentSetName="세트", name="button",
                           usageCount=i + 1, variantProperties={"state": "on"},
                           usedInScreens=["private"] * (i + 1), instanceNodeIds=["private"])
                      for i in range(60)] + [None] + [dict(componentId="private", usageCount=1)] * 9939
        children = [dict(type="TEXT", depth=2, name=str(i), text="한", assetDedupKey="0123456789abcdef",
                         w=1, h=2, componentId="child", unused="private") for i in range(24)] + [None] * 476
        blueprints = [dict(componentId=str(i), name="box", usageCount=2, structure=children,
                           size={"w": 3, "h": 4}) for i in range(8)] + [None] + [
                               dict(componentId="private", structure=[], usageCount=1)] * 10991
        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"), components=components,
                       componentBlueprints=blueprints, screens=[], flowEdges=[], colors=[], textStyles=[],
                       layoutNodes=[], layoutMetrics={}, assetCandidates=[], warnings=[])
        self.assertIsNone(_summary_text(summary))
        counts = list(range(1, 61))
        parts = {"markdown_" + k: getattr(md, "_markdown_" + k + "_reference")(summary)
                 for k in ("overview", "tokens", "candidates", "layout")}
        expected = "\n".join(line for part in parts.values() for line in part) + "\n"
        self.assertIn("x60 (60 screens)", expected)
        self.assertEqual(expected.count("[asset 0123456789abcd]"), 192)
        receipt = dict(parts, layout_rows=[], component_rows=[60] + [24] * 8)
        reference = md._markdown_candidates_reference

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet["worklist"], [10000, 11000, counts, [500] * 8])
            self.assertNotIn("private", str(packet))
            view = packet["markdown_view"]
            self.assertEqual(len(view["components"]), 60)
            self.assertEqual([len(r["structure"]) for r in view["componentBlueprints"]], [24] * 8)
            for row, count in zip(view["components"], counts):
                self.assertNotIn("usedInScreens", row)
                row["usedInScreens"] = [None] * count
            self.assertEqual(reference(view), parts["markdown_candidates"])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_markdown_candidates_reference", side_effect=AssertionError("Python worklist")):
            self.assertEqual(render_markdown(summary), expected)
            self.assertEqual(md._render_sections(summary), expected)
            self.assertEqual(run.call_count, 2)
        lines = parts["markdown_candidates"]
        for bad in (dict(receipt, component_rows=[60, True]), dict(receipt, component_rows=[60] + [23] * 8),
                    dict(receipt, markdown_candidates=[s.replace("60 screens", "5 screens") for s in lines]),
                    dict(receipt, markdown_candidates=lines[:70] + lines[71:]), None):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=bad), \
                 patch.object(md, "_markdown_candidates_reference", wraps=reference) as fallback:
                self.assertEqual(md._render_sections(summary), expected)
                fallback.assert_called_once()

    def test_component_report_declines_bad_visible_shapes_and_cumulative_overflow(self):
        from unittest.mock import patch
        import figma_markdown as md
        component = dict(componentId="x", usageCount=2, usedInScreens=[None] * 32000)
        summary = dict(components=[component] * 61, colors=[], textStyles=[], layoutMetrics={})
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            self.assertEqual(md._dense_sections(summary), {})
            component["usedInScreens"] = None
            self.assertEqual(md._dense_sections(summary), {})
            with self.assertRaises(TypeError):
                md._markdown_candidates_reference(summary)
            send.assert_not_called()

    def test_projected_bundle_combines_manifest_and_validation_without_truncating_documents(self):
        import subprocess
        from unittest.mock import patch
        import figma_bundle_output as output
        import figma_manifest as manifest
        from figma_native_probe import _summary_text

        args = SimpleNamespace(format="png", scale=1, max_flow_depth=1, no_images=True, include_image_fills=False)
        tokens = dict(colorStyles=[{}], textStyles=[{}] * 2, effectStyles=[],
                      variables=dict(variables=[dict(name="keep-me", value=[1, 2, 3])] * 6000))
        summary = dict(meta=dict(fileKey="x", startNodeId="a", generatedAt="t"),
                       designTokens=tokens, referencedStyles=dict(effectStyles=[{}] * 5),
                       screens=[{}], flowEdges=[], colors=[{"hex": "bad"}], textStyles=[],
                       assetCandidates=[], warnings=[], layoutNodes=[], layoutMetrics={})
        for dense in (False, True):
            if dense:
                summary["componentBlueprints"] = [dict(componentId=str(i), structure=[]) for i in range(11000)]
            self.assertIsNone(_summary_text(summary))
            problems = output.validate_summary(summary)
            expected = manifest._build_manifest_reference(summary, args)
            self.assertIn("screens[0].id missing", problems)

            def reply(command, **kwargs):
                packet = json.loads(json.loads(kwargs["input"])["text"])
                self.assertEqual(set(packet), {"arguments", "style_lengths", "bundle_view"})
                self.assertEqual(packet["style_lengths"], [1, 2, 0, 6000, 0, 0, 5])
                self.assertNotIn("keep-me", str(packet))
                view = packet["bundle_view"]
                if dense:
                    self.assertIn("componentBlueprints", view[2])
                    view = view[0]
                self.assertNotIn("designTokens", view)
                result = {"manifest": expected}
                if command[-1] == "figma-bundle-prepare":
                    result["problems"] = problems
                else:
                    self.assertEqual(command[-1], "figma-bundle-manifest")
                body = json.dumps({"schema_version": 1, "result": result}).encode()
                return subprocess.CompletedProcess(command, 0, body, b"")

            with tempfile.TemporaryDirectory() as directory, \
                 patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                 patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
                 patch.object(output, "validate_summary", side_effect=AssertionError("Python validation")), \
                 patch.object(output, "_render_sections", return_value="report"), \
                 patch.object(manifest, "_build_manifest_reference", side_effect=AssertionError("Python manifest")):
                root = Path(directory)
                bundle = output.FigmaBundleOutput(root)
                bundle.create_directories()
                self.assertEqual(bundle.persist(summary, ["note"], args), problems)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(json.loads((root / "summary/design-summary.json").read_text()), summary)
                self.assertEqual(summary["warnings"], ["note"] + ["schema: " + text for text in problems])
                self.assertEqual(json.loads((root / "manifest.json").read_text()), expected)
                self.assertEqual(build_manifest(summary, args), expected)
                self.assertEqual(run.call_count, 2)

    def test_bundle_projection_rejects_bad_columns_or_unbound_receipts(self):
        import subprocess
        from unittest.mock import patch
        import figma_manifest as manifest

        args = SimpleNamespace(format="svg", scale=1, max_flow_depth=2, no_images=False, include_image_fills=False)
        tokens = dict(colorStyles=[{"name": "x" * 1048576}], textStyles=[], effectStyles=[], variables={})
        summary = dict(designTokens=tokens, screens=[], flowEdges=[], colors=[], textStyles=[], assetCandidates=[])
        expected = manifest._build_manifest_reference(summary, args)
        stale = dict(expected, summary=dict(expected["summary"], namedColorStyleCount=0))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            for receipt in [dict(manifest=stale), dict(manifest=expected, problems=[], markdown_tokens=[])]:
                body = json.dumps({"schema_version": 1, "result": receipt}).encode()
                run.return_value = subprocess.CompletedProcess([], 0, body, b"")
                self.assertIsNone(manifest._probe_manifest(summary, args, prepare="problems" in receipt))
            self.assertEqual(run.call_count, 2)
            run.reset_mock()
            for styles in (None, {"effectStyles": None}):
                with self.assertRaises((AttributeError, TypeError)):
                    build_manifest(dict(summary, referencedStyles=styles), args)
            tokens["variables"] = {"variables": [None] * 32000}
            self.assertEqual(build_manifest(summary, args)["summary"]["variableCount"], 32000)
            run.assert_not_called()

    def test_variable_preview_preserves_first_modes_and_total_without_layout_pressure(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        groups = [dict(id="c", name="earlier", modes=["hidden"]), dict(id="c", name="색상")]
        variables = [dict(name=f"token-{i}", collectionId="c", resolvedType="COLOR",
                          valuesByMode={"z": {"alias": "b", "aliasName": "색상/파랑", "resolvedHex": "#0000FF"},
                                        "a": "hidden"}) for i in range(6000)]
        variables[1]["valuesByMode"] = {"z": False}
        variables[2]["valuesByMode"] = {}
        variables[60] = None  # The reference only reads the first sixty.
        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"),
                       screens=[], flowEdges=[], layoutMetrics={}, colors=[], textStyles=[],
                       layoutNodes=[], assetCandidates=[], warnings=[], designTokens={
                           "variables": dict(collections=groups, variables=variables)})
        self.assertIsNone(_summary_text(summary))
        sections = {"markdown_" + k: getattr(md, "_markdown_" + k + "_reference")(summary)
                    for k in ("overview", "tokens", "candidates", "layout")}
        expected = "\n".join(line for part in sections.values() for line in part) + "\n"
        self.assertIn("색상/token-0", expected)
        self.assertIn("-> 색상/파랑 = #0000FF", expected)
        self.assertIn("5940 more", expected)
        receipt = dict(sections, layout_rows=[], variable_total=6000)
        token_reference = md._markdown_tokens_reference

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            data = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(data["variable_total"], 6000)
            self.assertEqual(data["visibility"], "")
            self.assertNotIn("hidden", str(data))
            self.assertNotIn("token-60", str(data))
            view = data["markdown_view"]
            rows = view["designTokens"]["variables"]["variables"]
            self.assertEqual(len(rows), 60)
            self.assertEqual(list(rows[0]["valuesByMode"]), ["z"])
            self.assertEqual(rows[1]["valuesByMode"], {"z": False})
            rows.extend([None] * (data["variable_total"] - 60))
            self.assertEqual(token_reference(view), sections["markdown_tokens"])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            for check in (md.render_markdown, md._render_sections):
                with patch.object(md, "_markdown_layout_reference", side_effect=AssertionError("Python report")), \
                     patch.object(md, "_markdown_tokens_reference", side_effect=AssertionError("Python variable")):
                    self.assertEqual(check(summary), expected)
            self.assertEqual(run.call_count, 2)
        stale = [line.replace("5940 more", "12 more") for line in sections["markdown_tokens"]]
        reordered = [line.replace("token-0", "token-1") for line in sections["markdown_tokens"]]
        for bad in (dict(receipt, variable_total=True), dict(receipt, variable_total=5999),
                    dict(receipt, markdown_tokens=reordered),
                    dict(receipt, markdown_tokens=stale), dict(receipt, markdown_tokens=stale[:20])):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=bad):
                self.assertEqual(md._render_sections(summary), expected)
        variables[59]["valuesByMode"] = ["invalid"]
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), self.assertRaises(AttributeError):
            md._render_sections(summary)

    def test_exclusion_inventory_binds_all_reasons_without_sending_hidden_text(self):
        import subprocess
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        reasons = [[], [""], ["", ""], ["hidden\0{}"], ["private", "\n상위"]]
        excluded = [dict(id=f"hidden-{i}", type="FRAME", name="private\n{}", reasons=reasons[i % 5])
                    for i in range(8000)]
        excluded[-1]["id"] = excluded[0]["id"]
        inventory = dict(renderedNodeIds=[str(i) for i in range(8000)], excludedNodes=excluded)
        self.assertIsNone(_summary_text(inventory))
        nodes = [dict(id=str(i), type="FRAME", name="shown", effectiveVisible=i < 8000) for i in range(16000)]
        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"),
                       screens=[], flowEdges=[], layoutMetrics={}, colors=[], textStyles=[],
                       layoutNodes=nodes, assetCandidates=[], warnings=[], implementationInventory=inventory)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = render_markdown(summary)
        slots = [dict(id="\0", type="\0", name="\0",
                      reasons=["\0"] * len(row["reasons"]) if row["reasons"] != [""] else [""])
                 for row in excluded]
        view = dict(summary, implementationInventory=dict(inventory, excludedNodes=slots))
        receipt = {"layout_rows": list(range(120))}
        for key in ("overview", "tokens", "candidates", "layout"):
            receipt["markdown_" + key] = getattr(md, "_markdown_" + key + "_reference")(view)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            self.assertNotIn("hidden-", text)
            packet = json.loads(text)
            self.assertNotIn("implementationInventory", packet["markdown_view"])
            self.assertEqual(packet["exclusions"], [8000, [0, -1, 2, 1, 2] * 1600])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            self.assertLess(len(body), 1024 * 1024)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(md, "_format_excluded_node", side_effect=AssertionError("Python inventory")):
            self.assertTrue(render_markdown(summary) == expected)
            self.assertTrue(md._render_sections(summary) == expected)
            self.assertEqual(run.call_count, 2)
        lines = receipt["markdown_overview"]
        start = lines.index("## Do Not Implement — Excluded Nodes") + 2
        wrong = list(lines)
        wrong[start + 1] = wrong[start + 2]
        for stale in (wrong, lines[:start] + lines[start + 1:],
                      [line.replace("only the 8000", "only the 8") for line in lines]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=dict(receipt, markdown_overview=stale)):
                self.assertTrue(md._render_sections(summary) == expected)

    def test_over_budget_or_non_string_exclusions_stay_local(self):
        from unittest.mock import patch
        import figma_markdown as md

        nodes = [dict(id="1", type="FRAME", name="shown")] * 5000
        base = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"),
                    screens=[], flowEdges=[], layoutMetrics={}, colors=[], textStyles=[],
                    layoutNodes=nodes, assetCandidates=[], warnings=[])
        for last in ([False], [None], ["x"] * 24000):
            summary = dict(base, implementationInventory={"excludedNodes": [{}] * 8000 + [{"reasons": last}]})
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}), \
                 patch("figma_summary_validate._probe", return_value=None) as send:
                self.assertEqual(md._dense_sections(summary), {})
                self.assertNotIn("exclusions", send.call_args.args[1])

    def test_dense_markdown_binds_visible_samples_and_rejects_stale_sections(self):
        import subprocess
        from contextlib import ExitStack
        from unittest.mock import patch
        import figma_markdown as md
        from figma_native_probe import _summary_text

        nodes = [dict(id=str(i), type="FRAME", name=f"layer {i}", effectiveVisible=i % 3 != 0,
                      layoutMode="HORIZONTAL", layoutGrow=1, absoluteBoundingBox={"x": i},
                      renderedPaints={"fills": [{"hex": "#000000"}]}) for i in range(10000)]
        nodes[0]["effectiveVisible"] = 0  # Only the literal False is hidden.
        visible = [i for i, row in enumerate(nodes) if row["effectiveVisible"] is not False]
        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"),
                       screens=[], flowEdges=[], layoutMetrics={"gap": [{"value": i, "count": 1} for i in range(12000)]},
                       colors=[], textStyles=[], layoutNodes=nodes,
                       assetCandidates=[], warnings=["last"], implementationInventory=dict(
                           renderedNodeIds=list(map(str, visible)), excludedNodes=[dict(id="3", reasons=["hidden"])]))
        self.assertIsNone(_summary_text({"summary": summary, "markdown_only": True}))
        names = ("overview", "tokens", "candidates", "layout")
        refs = [f"_markdown_{name}_reference" for name in names]
        parts = [getattr(md, ref)(summary) for ref in refs]
        expected = "\n".join(line for part in parts for line in part) + "\n"
        receipt = dict(zip(("markdown_" + name for name in names), parts), layout_rows=visible[:120])

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-prepare")
            data = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(set(data), {"markdown_view", "visibility", "samples"})
            self.assertEqual(data["visibility"], "".join("0" if n["effectiveVisible"] is False else "1" for n in nodes))
            self.assertEqual(list(data["samples"]), list(map(str, visible[:120])))
            self.assertNotIn("layoutNodes", data["markdown_view"])
            self.assertEqual(len(data["markdown_view"]["layoutMetrics"]["gap"]), 10)
            self.assertNotIn("absoluteBoundingBox", data["samples"]["0"])
            view = dict(data["markdown_view"], layoutNodes=list(data["samples"].values()))
            self.assertEqual(md_layout(view), parts[-1])
            body = json.dumps({"schema_version": 1, "result": receipt}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        md_layout = md._markdown_layout_reference
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            with ExitStack() as stack:
                for ref in refs:
                    stack.enter_context(patch.object(md, ref, side_effect=AssertionError(ref)))
                self.assertEqual(render_markdown(summary), expected)
                self.assertEqual(md._render_sections(summary), expected)
                self.assertEqual(run.call_count, 2)
            for bad in (visible[:119], [False, *visible[1:120]], visible[1:121]):
                receipt["layout_rows"] = bad
                with patch.object(md, refs[-1], wraps=md_layout) as fallback:
                    self.assertEqual(render_markdown(summary), expected)
                    fallback.assert_called_once_with(summary)
            receipt["layout_rows"] = visible[:120]
            receipt["markdown_layout"] = [line.replace("`0` layer 0", "`3` hidden") for line in parts[-1]]
            self.assertEqual(render_markdown(summary), expected)

    def test_dense_markdown_keeps_hidden_tail_out_and_preserves_invalid_tail_errors(self):
        from unittest.mock import patch
        import figma_markdown as md

        hidden = dict(id="not displayed", effectiveVisible=False)
        summary = dict(meta=dict(fileKey="file", startNodeId="1", generatedAt="now"), screens=[], flowEdges=[],
                       layoutMetrics={}, colors=[], textStyles=[], assetCandidates=[], warnings=[],
                       layoutNodes=[hidden] * 32000)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch("figma_summary_validate._probe", return_value=None) as send:
            self.assertNotIn("not displayed", md._render_sections(summary))
            self.assertEqual(send.call_args.args[1]["samples"], {})
            summary["layoutNodes"].append(hidden)
            send.reset_mock()
            self.assertNotIn("not displayed", md._render_sections(summary))
            summary["layoutNodes"] = [hidden] * 31999 + [None]
            with self.assertRaises(AttributeError):
                md._render_sections(summary)
            send.assert_not_called()

    def test_mixed_numeric_override_ranges(self):
        from figma_layout_analysis import _summarize_text_runs_reference

        wide = 2 ** 53
        node = {"id": "1:1", "type": "TEXT", "characters": "한🙂ABCDEF",
                "characterStyleOverrides": [wide + 1, float(wide), wide, -0.0, False, 0, True, 1],
                "styleOverrideTable": {str(wide + 1): {}, str(float(wide)): {}, "True": {}}}
        rows = _summarize_text_runs_reference([node])
        self.assertEqual([(row["overrideId"], row["text"]) for row in rows],
                         [(str(wide + 1), "한"), (str(float(wide)), "🙂A"), ("True", "EF")])

    def test_channel_conversion_and_variable_defaults(self):
        from figma_variable_parse import _parse_variables_reference

        color = {"r": "　０.５　", "g": "0.2_5", "b": "invalid", "a": {}}
        self.assertEqual(paint_to_hex({"color": color, "opacity": "٠.٥"}), "#80400080")
        variable = {"id": "v", "resolvedType": "COLOR", "valuesByMode": {"m": color}}
        parsed = _parse_variables_reference({"meta": {"variables": {"v": variable}}})
        self.assertEqual(parsed["variables"][0]["valuesByMode"]["m"]["hex"], "#804000")
        self.assertIsNone(paint_to_hex({"color": {**color, "b": "NaN"}}))
        with self.assertRaises(OverflowError):
            paint_to_hex({"color": {**color, "b": "inf"}})

    def test_resolve_url_and_alpha_composition(self) -> None:
        file_key, node_id = resolve_figma_target(
            "https://www.figma.com/design/FILE123/Name?node-id=10-20&m=dev",
            None,
            None,
        )

        self.assertEqual(file_key, "FILE123")
        self.assertEqual(node_id, "10:20")
        _, complex_node_id = resolve_figma_target(
            "https://www.figma.com/design/FILE123/Name?node-id=I422-10795%3B422-10793",
            None,
            None,
        )
        self.assertEqual(complex_node_id, "I422:10795;422:10793")
        self.assertEqual(
            paint_to_hex({
                "type": "SOLID",
                "opacity": 0.5,
                "color": {"r": 1, "g": 0, "b": 0, "a": 0.5},
            }),
            "#FF000040",
        )
        self.assertIsNone(round_number(True))

    def test_gradient_paint_and_summary_preserve_stops_and_handles(self) -> None:
        paint = {
            "type": "GRADIENT_LINEAR",
            "opacity": 0.5,
            "gradientHandlePositions": [{"x": 0, "y": 0}, {"x": 1, "y": 1}],
            "gradientStops": [
                {"position": 0, "color": {"r": 1, "g": 0, "b": 0, "a": 0.5}},
                {"position": 1, "color": {"r": 0, "g": 0, "b": 1, "a": 1}},
            ],
        }

        gradient = parse_gradient_paint(paint)
        self.assertIsNotNone(gradient)
        self.assertEqual(gradient["stops"][0]["hex"], "#FF000040")
        self.assertEqual(gradient["stops"][1]["hex"], "#0000FF80")
        self.assertEqual(gradient["angleDegrees"], 135)

        summary = summarize_gradients([{"name": "Box", "fills": [paint]}])
        self.assertEqual(summary[0]["count"], 1)
        self.assertEqual(summary[0]["sources"], ["Box (fills)"])
        self.assertIn("angle=135deg", _format_gradient(summary[0]))

    def test_text_and_layout_fields_include_implementation_critical_values(self) -> None:
        text_summary = summarize_text_styles([
            {
                "type": "TEXT",
                "name": "Title",
                "characters": "Hello",
                "style": {
                    "fontFamily": "Pretendard",
                    "fontPostScriptName": "Pretendard-Bold",
                    "fontWeight": 700,
                    "fontSize": 20,
                    "lineHeightPercentFontSize": 140,
                    "lineHeightUnit": "FONT_SIZE_%",
                    "letterSpacing": -0.4,
                    "letterSpacingUnit": "PERCENT",
                    "paragraphSpacing": 8,
                    "textDecoration": "UNDERLINE",
                    "textAlignHorizontal": "CENTER",
                },
            }
        ])

        self.assertEqual(text_summary[0]["letterSpacingUnit"], "PERCENT")
        self.assertEqual(text_summary[0]["lineHeightPercentFontSize"], 140)
        self.assertEqual(text_summary[0]["textDecoration"], "UNDERLINE")

        layout_summary = summarize_layout_metrics([
            {
                "layoutMode": "HORIZONTAL",
                "layoutWrap": "WRAP",
                "counterAxisSpacing": 12,
                "primaryAxisSizingMode": "AUTO",
                "counterAxisSizingMode": "FIXED",
                "layoutPositioning": "ABSOLUTE",
                "minWidth": 100,
                "maxHeight": 240,
            }
        ])

        self.assertEqual(layout_summary["counterAxisSpacing"][0]["value"], "12")
        self.assertEqual(layout_summary["primaryAxisSizingMode"][0]["value"], "AUTO")
        self.assertEqual(layout_summary["layoutPositioning"][0]["value"], "ABSOLUTE")

        layout_nodes = summarize_layout_nodes([
            {
                "id": "1:1",
                "name": "Root",
                "type": "FRAME",
                "layoutMode": "VERTICAL",
                "children": [
                    {
                        "id": "1:2",
                        "name": "Child",
                        "type": "FRAME",
                        "layoutAlign": "STRETCH",
                        "layoutGrow": 1,
                        "constraints": {"horizontal": "SCALE", "vertical": "MIN"},
                    }
                ],
            }
        ])
        self.assertEqual(layout_nodes[1]["parentId"], "1:1")
        self.assertEqual(layout_nodes[1]["layoutAlign"], "STRETCH")
        self.assertEqual(layout_nodes[1]["constraints"]["horizontal"], "SCALE")

        text_runs = summarize_text_runs([
            {
                "id": "1:3",
                "name": "Mixed",
                "type": "TEXT",
                "characters": "abcd",
                "style": {"fontFamily": "Pretendard", "fontSize": 14},
                "characterStyleOverrides": [0, 1, 1, 0],
                "styleOverrideTable": {"1": {"fontWeight": 700}},
            }
        ])
        self.assertEqual(text_runs[0]["range"], {"start": 1, "end": 3})
        self.assertEqual(text_runs[0]["text"], "bc")
        self.assertEqual(text_runs[0]["resolvedStyle"]["fontWeight"], 700)

    def test_summary_reports_variable_names_and_gradients(self) -> None:
        node = {
            "id": "1:2",
            "name": "Screen",
            "type": "FRAME",
            "absoluteBoundingBox": {"width": 100, "height": 200},
            "children": [
                {
                    "id": "1:3",
                    "name": "CTA",
                    "type": "RECTANGLE",
                    "fills": [
                        {
                            "type": "SOLID",
                            "color": {"r": 0, "g": 1, "b": 0, "a": 1},
                        },
                        {
                            "type": "GRADIENT_LINEAR",
                            "gradientStops": [
                                {"position": 0, "color": {"r": 0, "g": 1, "b": 0, "a": 1}},
                                {"position": 1, "color": {"r": 0, "g": 0, "b": 0, "a": 0}},
                            ],
                        },
                    ],
                    "boundVariables": {
                        "fills": [{"type": "VARIABLE_ALIAS", "id": "var-green"}],
                    },
                }
            ],
        }
        variables = {
            "meta": {
                "variableCollections": {
                    "collection": {
                        "id": "colors",
                        "name": "Colors",
                        "modes": [],
                        "defaultModeId": "",
                    }
                },
                "variables": {
                    "var-green": {
                        "id": "var-green",
                        "name": "Primary",
                        "resolvedType": "COLOR",
                        "variableCollectionId": "colors",
                        "valuesByMode": {},
                    }
                },
            }
        }

        summary = build_summary(
            file_key="FILE123",
            start_node_id="1:2",
            source_url=None,
            node_documents={"1:2": node},
            flow_edges=[],
            image_paths={},
            named_styles={},
            style_node_details={},
            variables=variables,
            file_styles={},
            warnings=[],
        )

        self.assertEqual(summary["colors"][0]["boundVariableNames"], ["Colors/Primary"])
        self.assertEqual(summary["gradients"][0]["type"], "GRADIENT_LINEAR")
        from unittest.mock import patch
        from figma_markdown import _render_sections

        reference = _render_sections(summary)
        receipt = {"markdown_overview": ["# Figma Handoff", "section marker"], "markdown_layout": [42]}
        with patch("figma_summary_validate._probe", return_value=receipt) as probe:
            partial = render_markdown(summary)
            self.assertIn("section marker", partial)
            self.assertIn("## Layout Metric Candidates", partial)
            probe.assert_called_once()
            self.assertTrue(probe.call_args.args[1]["markdown_only"])
            self.assertNotIn("section marker", render_markdown(summary, overview=["manual"]))
            probe.assert_called_once()
        for malformed in (None, {"markdown_layout": ["wrong"]}, {**receipt, "unexpected": []}):
            with patch("figma_summary_validate._probe", return_value=malformed):
                self.assertEqual(render_markdown(summary), reference)
        markdown = render_markdown(summary)
        self.assertIn("## Gradient Candidates", markdown)
        self.assertIn("Colors/Primary", markdown)

    def test_variable_shared_paths_respect_requested_modes_cycles_and_missing_targets(self):
        def alias(key):
            return {"type": "VARIABLE_ALIAS", "id": key}

        rows = {str(i): {"id": str(i), "valuesByMode": {"a": alias(str(i + 1)), "b": alias("paint")}}
                for i in range(370)}
        rows["370"] = {"id": "370", "valuesByMode": {"a": alias("paint")}}
        rows["paint"] = {"id": "paint", "resolvedType": "COLOR",
                         "valuesByMode": {"a": {"r": 1, "g": 0, "b": 0}, "b": {"r": 0, "g": 0, "b": 1}}}
        rows["loop"] = {"id": "loop", "valuesByMode": {"a": alias("loop"), "b": alias("missing")}}
        result = parse_variables({"meta": {"variables": rows}})["variables"]
        for item in result[:370]:
            self.assertEqual(item["valuesByMode"]["a"]["resolvedHex"], "#FF0000")
            self.assertEqual(item["valuesByMode"]["b"]["resolvedHex"], "#0000FF")
        for mode in result[-1]["valuesByMode"].values():
            self.assertNotIn("resolvedHex", mode)

    def test_variable_aliases_and_bound_variable_variants_are_resolved(self) -> None:
        variables = {
            "meta": {
                "variableCollections": {
                    "colors": {
                        "id": "colors",
                        "name": "Colors",
                        "modes": [{"modeId": "mode", "name": "Default"}],
                        "defaultModeId": "mode",
                    }
                },
                "variables": {
                    "var-primitive": {
                        "id": "var-primitive",
                        "name": "Primitive/Blue",
                        "resolvedType": "COLOR",
                        "variableCollectionId": "colors",
                        "valuesByMode": {"mode": {"r": 0, "g": 0, "b": 1, "a": 1}},
                    },
                    "var-semantic": {
                        "id": "var-semantic",
                        "name": "Semantic/Primary",
                        "resolvedType": "COLOR",
                        "variableCollectionId": "colors",
                        "valuesByMode": {
                            "mode": {"type": "VARIABLE_ALIAS", "id": "var-primitive"}
                        },
                    },
                },
            }
        }
        parsed = parse_variables(variables)
        semantic_value = parsed["variables"][1]["valuesByMode"]["mode"]
        self.assertEqual(semantic_value["aliasName"], "Colors/Primitive/Blue")
        self.assertEqual(semantic_value["resolvedHex"], "#0000FF")

        colors = summarize_colors(
            [
                {
                    "name": "Box",
                    "fills": [
                        {
                            "type": "SOLID",
                            "color": {"r": 0, "g": 0, "b": 1, "a": 1},
                            "boundVariables": {"color": {"id": "var-semantic"}},
                        }
                    ],
                },
                {
                    "name": "Bg",
                    "backgroundColor": {"r": 0, "g": 0, "b": 1, "a": 1},
                    "boundVariableIds": {"backgroundColor": "var-primitive"},
                },
            ],
            parsed,
        )
        self.assertEqual(colors[0]["boundVariableNames"], ["Colors/Semantic/Primary", "Colors/Primitive/Blue"])

    def test_referenced_color_styles_preserve_field_specific_paint_stacks(self) -> None:
        referenced = build_referenced_styles(
            {
                "fill-style": {"key": "fill-key", "name": "Fill", "styleType": "FILL"},
                "stroke-style": {"key": "stroke-key", "name": "Stroke", "styleType": "FILL"},
            },
            {
                "1:1": {
                    "id": "1:1",
                    "name": "Box",
                    "type": "RECTANGLE",
                    "styles": {"fill": "fill-style", "stroke": "stroke-style"},
                    "fills": [
                        {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0, "a": 1}},
                        {
                            "type": "GRADIENT_LINEAR",
                            "gradientStops": [
                                {"position": 0, "color": {"r": 1, "g": 0, "b": 0, "a": 1}},
                                {"position": 1, "color": {"r": 0, "g": 0, "b": 0, "a": 1}},
                            ],
                        },
                    ],
                    "strokes": [
                        {"type": "SOLID", "color": {"r": 0, "g": 1, "b": 0, "a": 1}},
                    ],
                }
            },
        )
        by_name = {style["name"]: style for style in referenced["colorStyles"]}
        self.assertEqual(by_name["Fill"]["hexValues"], ["#FF0000"])
        self.assertEqual(by_name["Fill"]["gradientValues"][0]["type"], "GRADIENT_LINEAR")
        self.assertEqual(by_name["Stroke"]["hexValues"], ["#00FF00"])

    def test_manifest_sequence_lengths_and_missing_fields(self):
        from figma_manifest import _build_manifest_reference

        summary = {
            "screens": "홈🖼", "flowEdges": {"a": 1}, "colors": [], "textStyles": [], "assetCandidates": [],
            "designTokens": {"colorStyles": [], "textStyles": [], "effectStyles": [], "variables": {}},
        }
        args = SimpleNamespace(format="png", scale=2.0, max_flow_depth=1, no_images=False, include_image_fills=False)
        expected = _build_manifest_reference(summary, args)
        self.assertEqual(build_manifest(summary, args), expected)
        counts = expected["summary"]
        self.assertEqual((counts["screenCount"], counts["flowEdgeCount"], counts["textRunCount"]), (2, 1, 0))
        for invalid in (None, True, 1):
            with self.assertRaises(TypeError):
                build_manifest(dict(summary, textRuns=invalid), args)
        del summary["screens"]
        with self.assertRaises(KeyError):
            build_manifest(summary, args)

    def test_interaction_details_use_legacy_transition_destination_fallback(self) -> None:
        node = {
            "id": "1:2",
            "name": "Button",
            "type": "FRAME",
            "transitionNodeID": "2:1",
            "transitionDuration": 300,
            "transitionEasing": "EASE_OUT",
            "interactions": [
                {
                    "trigger": {"type": "ON_CLICK"},
                    "actions": [
                        {
                            "type": "NODE",
                            "destinationId": None,
                            "navigation": "NAVIGATE",
                            "transition": {
                                "type": "SMART_ANIMATE",
                                "duration": 0.3,
                                "easing": {"type": "EASE_OUT"},
                            },
                        }
                    ],
                }
            ],
        }

        interactions = summarize_flow_interactions([node])
        self.assertEqual(interactions[0]["toNodeId"], "2:1")
        self.assertEqual(interactions[0]["destinationSource"], "transitionNodeID")
        self.assertEqual(interactions[0]["triggerType"], "ON_CLICK")
        self.assertEqual(interactions[0]["navigation"], "NAVIGATE")
        self.assertEqual(interactions[0]["transition"]["type"], "SMART_ANIMATE")
        self.assertEqual(interactions[0]["transition"]["durationSeconds"], 0.3)
        self.assertEqual(interactions[0]["rawAction"]["type"], "NODE")

        summary = build_summary(
            file_key="FILE123",
            start_node_id="1:1",
            source_url=None,
            node_documents={
                "1:1": {
                    "id": "1:1",
                    "name": "Start",
                    "type": "FRAME",
                    "children": [
                        node,
                        {"id": "2:1", "name": "Next", "type": "FRAME", "children": []},
                    ],
                }
            },
            flow_edges=[{"fromNodeId": "1:2", "fromName": "Button", "toNodeId": "2:1"}],
            image_paths={},
            named_styles={},
            style_node_details={},
            variables={},
            file_styles={},
            warnings=[],
        )
        markdown = render_markdown(summary)
        self.assertEqual(summary["flowInteractions"][0]["toName"], "Next")
        self.assertIn("## Prototype Interaction Details", markdown)
        self.assertIn("SMART_ANIMATE", markdown)

        manifest = build_manifest(
            summary,
            SimpleNamespace(
                format="png",
                scale=2.0,
                max_flow_depth=0,
                no_images=True,
                include_image_fills=False,
            ),
        )
        self.assertEqual(manifest["tool"], "figma-handoff.py")
        self.assertEqual(manifest["schemaVersion"], 4)
        self.assertEqual(manifest["summary"]["flowInteractionCount"], 1)
        self.assertEqual(manifest["summary"]["componentCount"], 0)

    def test_flow_node_fetch_batches_large_pending_sets(self) -> None:
        calls: list[list[str]] = []

        class FakeApi:
            def get_json(self, url: str) -> dict:
                ids = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["ids"][0].split(",")
                calls.append(ids)
                nodes = {}
                for node_id in ids:
                    children = []
                    if node_id == "1:1":
                        children = [
                            {"id": "1:2", "name": "Button", "type": "FRAME", "transitionNodeID": "2:1"},
                            {"id": "1:3", "name": "Button", "type": "FRAME", "transitionNodeID": "2:2"},
                            {"id": "1:4", "name": "Button", "type": "FRAME", "transitionNodeID": "2:3"},
                            {"id": "1:5", "name": "Complex", "type": "FRAME", "transitionNodeID": "I2:4;3:5"},
                        ]
                    nodes[node_id] = {
                        "document": {"id": node_id, "name": node_id, "type": "FRAME", "children": children},
                        "styles": {},
                    }
                return {"nodes": nodes}

        warnings: list[str] = []
        _, documents, edges, _, _ = FigmaFlowFetcher(FakeApi()).fetch(
            "FILE123", "1:1", 1, warnings
        )

        self.assertEqual(warnings, [])
        self.assertEqual(calls, [["1:1"], ["2:1", "2:2", "2:3", "I2:4;3:5"]])
        self.assertIn("1:1", documents)
        self.assertIn("I2:4;3:5", documents)
        self.assertEqual(len(edges), 4)

    def test_zero_depth_keeps_transition_without_fetching_destination(self) -> None:
        calls: list[str] = []

        class FakeApi:
            def get_json(self, url: str) -> dict:
                calls.append(url)
                return {
                    "nodes": {
                        "1:1": {
                            "document": {
                                "id": "1:1", "name": "Requested frame", "type": "FRAME",
                                "children": [{"id": "1:2", "type": "FRAME", "transitionNodeID": "2:1"}],
                            },
                        },
                    },
                }

        _, documents, edges, _, _ = FigmaFlowFetcher(FakeApi()).fetch("FILE123", "1:1", 0, [])

        self.assertEqual(len(calls), 1)
        self.assertEqual(set(documents), {"1:1"})
        self.assertEqual(edges[0]["toNodeId"], "2:1")

    def test_fetch_collects_file_level_component_maps(self) -> None:
        class FakeApi:
            def get_json(self, url: str) -> dict:
                return {
                    "nodes": {
                        "1:1": {
                            "document": {
                                "id": "1:1",
                                "name": "Screen",
                                "type": "FRAME",
                                "children": [
                                    {"id": "1:2", "name": "Card", "type": "INSTANCE", "componentId": "10:100"},
                                ],
                            },
                            "styles": {},
                            "components": {"10:100": {"name": "Card/가로형", "componentSetId": "10:1"}},
                            "componentSets": {"10:1": {"name": "Card"}},
                        }
                    }
                }

        warnings: list[str] = []
        _, _, _, _, component_index = FigmaFlowFetcher(FakeApi()).fetch(
            "FILE123", "1:1", 0, warnings
        )

        self.assertEqual(warnings, [])
        self.assertEqual(component_index["components"]["10:100"]["name"], "Card/가로형")
        self.assertEqual(component_index["componentSets"]["10:1"]["name"], "Card")

    def test_render_nodes_writes_image_response_and_downloads_images(self) -> None:
        class FakeApi:
            def get_json(inner_self, url: str) -> dict:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                self.assertEqual(query["ids"], ["1:1"])
                self.assertEqual(query["format"], ["png"])
                return {"images": {"1:1": "https://example.com/frame.png"}}

            def download(inner_self, url: str, output_path: Path, expected_format: str) -> None:
                self.assertEqual(url, "https://example.com/frame.png")
                self.assertEqual(expected_format, "png")
                output_path.write_bytes(b"image")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "frames").mkdir()
            (base / "raw").mkdir()
            warnings: list[str] = []
            result = FigmaRenderer(FakeApi()).render_nodes(
                "FILE123",
                ["1:1"],
                {"1:1": {"name": "Frame"}},
                base / "frames",
                base / "raw",
                "png",
                2.0,
                warnings,
            )
            self.assertTrue((base / "raw" / "image-response.json").exists())
            image_metadata = json.loads((base / "raw" / "image-response.json").read_text(encoding="utf-8"))
            self.assertEqual(image_metadata["1:1"], {"rendered": True})
            self.assertNotIn("https://", json.dumps(image_metadata))
            self.assertTrue((base / "frames" / "frame__1-1.png").exists())

        self.assertEqual(warnings, [])
        self.assertTrue(result["1:1"].endswith("frame__1-1.png"))

    def test_layout_nodes_surface_visual_fidelity_fields(self) -> None:
        layout_nodes = summarize_layout_nodes([
            {
                "id": "1:1",
                "name": "Root",
                "type": "FRAME",
                "layoutMode": "VERTICAL",
                "children": [
                    {
                        "id": "1:2",
                        "name": "Overlay",
                        "type": "RECTANGLE",
                        "opacity": 0.35,
                        "blendMode": "MULTIPLY",
                        "isMask": True,
                        "maskType": "ALPHA",
                        "rotation": -90,
                        "size": {"x": 8.4, "y": 14.4},
                        "strokeWeight": 0.99,
                        "strokeAlign": "INSIDE",
                        "individualStrokeWeights": {"top": 1, "bottom": 0.5, "left": 0, "right": 0},
                        "absoluteBoundingBox": {"x": 0, "y": 0, "width": 14.4, "height": 8.4},
                        "absoluteRenderBounds": {"x": -2, "y": -2, "width": 18.4, "height": 12.4},
                    }
                ],
            }
        ])
        overlay = layout_nodes[1]
        self.assertEqual(overlay["opacity"], 0.35)
        self.assertEqual(overlay["blendMode"], "MULTIPLY")
        self.assertEqual(overlay["isMask"], True)
        self.assertEqual(overlay["maskType"], "ALPHA")
        self.assertEqual(overlay["rotation"], -90)
        self.assertEqual(overlay["size"], {"x": 8.4, "y": 14.4})
        self.assertEqual(overlay["strokeWeight"], 0.99)
        self.assertEqual(overlay["strokeAlign"], "INSIDE")
        self.assertEqual(overlay["individualStrokeWeights"]["top"], 1)
        self.assertEqual(overlay["absoluteRenderBounds"]["width"], 18.4)

    def test_text_style_surfaces_vertical_align_and_truncation(self) -> None:
        text_summary = summarize_text_styles([
            {
                "type": "TEXT",
                "name": "Body",
                "characters": "Hi",
                "style": {
                    "fontFamily": "Pretendard",
                    "fontSize": 14,
                    "italic": True,
                    "textAlignVertical": "CENTER",
                    "textAutoResize": "HEIGHT",
                    "textTruncation": "ENDING",
                    "maxLines": 2,
                },
            }
        ])
        style = text_summary[0]
        self.assertEqual(style["italic"], True)
        self.assertEqual(style["textAlignVertical"], "CENTER")
        self.assertEqual(style["textAutoResize"], "HEIGHT")
        self.assertEqual(style["textTruncation"], "ENDING")
        self.assertEqual(style["maxLines"], 2)

    def test_render_asset_nodes_splits_vector_svg_and_image_png(self) -> None:
        formats_by_id: dict[str, str] = {}

        class FakeApi:
            def get_json(inner_self, url: str) -> dict:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                image_format = query["format"][0]
                if image_format == "png":
                    self.assertEqual(query["scale"], ["3.0"])
                else:
                    self.assertNotIn("scale", query)
                images = {}
                for node_id in query["ids"][0].split(","):
                    formats_by_id[node_id] = image_format
                    images[node_id] = f"https://example.com/{node_id}.{image_format}"
                return {"images": images}

            def download(inner_self, url: str, output_path: Path, expected_format: str) -> None:
                output_path.write_text("data", encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "assets").mkdir()
            (base / "raw").mkdir()
            warnings: list[str] = []
            result = FigmaRenderer(FakeApi()).render_assets(
                "FILE123",
                [
                    {"id": "1:2", "name": "ic_player", "type": "VECTOR"},
                    {"id": "1:2", "name": "dup-ignored", "type": "VECTOR"},
                    {"id": "1:3", "name": "avatar", "type": "RECTANGLE", "imageRefs": ["ref1"]},
                ],
                base / "assets",
                base / "raw",
                warnings,
                3.0,
            )
            self.assertTrue((base / "assets" / "ic_player__1-2.svg").exists())
            self.assertTrue((base / "assets" / "avatar__1-3.png").exists())

        self.assertEqual(warnings, [])
        self.assertEqual(formats_by_id["1:2"], "svg")
        self.assertEqual(formats_by_id["1:3"], "png")
        self.assertTrue(result["1:2"].endswith("ic_player__1-2.svg"))
        self.assertTrue(result["1:3"].endswith("avatar__1-3.png"))

    def test_render_asset_nodes_falls_back_to_renderable_ancestor(self) -> None:
        class FakeApi:
            def get_json(self, url: str) -> dict:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                images = {
                    node_id: None if node_id == "1:9" else f"https://example.com/{node_id}.svg"
                    for node_id in query["ids"][0].split(",")
                }
                return {"images": images}

            def download(self, url: str, output_path: Path, expected_format: str) -> None:
                output_path.write_text("<svg/>", encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "assets").mkdir()
            (base / "raw").mkdir()
            warnings: list[str] = []
            result = FigmaRenderer(FakeApi()).render_assets(
                "FILE123",
                [
                    {
                        "id": "1:9",
                        "name": "IconLeaf",
                        "type": "VECTOR",
                        "renderFallbackIds": [{"id": "1:8", "name": "IconBox"}],
                    }
                ],
                base / "assets",
                base / "raw",
                warnings,
                3.0,
            )
            self.assertTrue((base / "assets" / "iconbox__1-8.svg").exists())

        self.assertEqual(warnings, [])
        self.assertTrue(result["1:9"].endswith("iconbox__1-8.svg"))

    def test_chunk_node_ids_respects_query_length_and_retry_after_is_robust(self) -> None:
        chunks = _chunk_node_ids(
            ["I1:" + "x" * 40, "I2:" + "y" * 40, "I3:" + "z" * 40],
            max_batch_size=100,
            max_query_chars=70,
        )

        self.assertEqual(len(chunks), 3)
        self.assertEqual(_retry_delay_seconds("2", 0), 2.0)
        self.assertEqual(_retry_delay_seconds("not-a-date", 1), 3.0)


if __name__ == "__main__":
    unittest.main()
