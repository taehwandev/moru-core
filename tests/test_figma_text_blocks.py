"""Exercise paired and standalone offline text projections at the transport boundary."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_color_analysis as color
import figma_layout_analysis as layout
import figma_native_probe as bridge
from figma_summary import _summary_text_rows


class RepeatedTextTests(unittest.TestCase):
    def test_weighted_samples_keep_duplicate_prefixes_counts_and_sparse_run_identity(self):
        long = "🙂" * 81
        first = dict(type="TEXT", style={"fontSize": 14}, styleOverrideTable={"1": {}})
        short = dict(type="TEXT", style={"fontSize": 14}, characters="a\nb")
        other = dict(type="TEXT", style={"fontSize": 21}, characters="other" * 32)
        nodes = [dict(first, characters=long, id="2-3", characterStyleOverrides=[1]),
                 dict(first, characters=long), dict(first, characters=long[:80])]
        nodes += [short] * 7997 + [other] * 8000
        styles = color._summarize_text_styles_reference(nodes)
        runs = layout._summarize_text_runs_reference(nodes)
        self.assertEqual([(r["fontSize"], r["count"]) for r in styles], [(14, 8003), (21, 8000)])
        # Separate the transport limit from the expanded style budget.
        self.assertGreater(sum(len(n["characters"]) for n in nodes), 1024 * 1024)
        self.assertLess(sum(r["count"] * len(json.dumps({k: v for k, v in r.items()
                                                        if k not in ("count", "samples")}))
                            for r in styles), 8 * 1024 * 1024)
        self.assertEqual(styles[0]["samples"], [long[:80]] * 4 + ["a b"])
        self.assertEqual(runs[0]["nodeId"], "2:3")

        def reply(command, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet["weights"], [2, 1, 7997, 8000])
            self.assertEqual(packet["samples"], [long, long[:80], "a\nb", other["characters"]])
            self.assertEqual(packet["order"], [0, 0, 1, 2])
            result = {"rows_json": json.dumps(styles)}
            if "runNodes" in packet:
                self.assertEqual(packet["runNodes"], nodes[:1])
                result["runs_json"] = json.dumps(runs)
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            with patch.object(color, "_summarize_text_styles_reference", side_effect=AssertionError("fallback")), \
                 patch.object(layout, "_summarize_text_runs_reference", side_effect=AssertionError("fallback")):
                self.assertEqual(_summary_text_rows(nodes), (styles, runs))
                run.assert_called_once()
                self.assertEqual(color.ColorAnalysis.summarize_text_styles(nodes), styles)
                self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 0, b'{"schema_version":1,"result":{"rows_json":"[0]"}}', b"")
            self.assertEqual(color.ColorAnalysis.summarize_text_styles(nodes), styles)
            self.assertEqual(run.call_count, 3)

    def test_cross_node_blocks_share_boundaries_without_sharing_fonts_or_text(self):
        ids = [0] * 126 + [1] * 4 + [0] * 126 + [2]
        nodes = [dict(type="TEXT", id=f"2-{i}", characters="x" * 126 + "한🙂글!" + "y" * 126 + str(i % 10),
                      characterStyleOverrides=ids, style={"fontSize": i + 10},
                      styleOverrideTable={"1": {"fontWeight": 600}, "2": {"fontWeight": 700}})
                 for i in range(130)]
        expected = layout._summarize_text_runs_reference(nodes)
        styles = color._summarize_text_styles_reference(nodes)
        self.assertEqual(len(expected), 260)
        self.assertEqual(expected[-2]["text"], "한🙂글!")
        self.assertEqual(expected[-2]["resolvedStyle"]["fontSize"], 139)
        self.assertIsNone(bridge._blocked_text(nodes))
        self.assertIsNone(bridge._run_templates(nodes))

        def reply(command, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["text"])
            blocks = []
            for i, node in enumerate(packet["blockedNodes"]):
                row = node["characterStyleOverrides"]
                self.assertEqual(len(row["shared"]), 3 if not i else 0)
                blocks.extend(row["shared"])
                self.assertEqual(row["order"], [0, 1, 2])
                node["characterStyleOverrides"] = [key for slot in row["order"] for key in blocks[slot]]
            self.assertEqual(packet["blockedNodes"], nodes)
            result = {"rows_json": json.dumps(expected)}
            if command[-1] == "figma-text-styles":
                result = {"rows_json": json.dumps(styles), "runs_json": json.dumps(expected)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(_summary_text_rows(nodes), (styles, expected))
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 125, b"", b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
            self.assertEqual(run.call_count, 3)
        self.assertIs(nodes[-1]["characterStyleOverrides"], ids)
        nodes[-1] = dict(nodes[-1], characterStyleOverrides=ids[:-1])
        shared = json.loads(bridge._blocked_text(nodes, shared=True))
        self.assertEqual(shared["blockedNodes"][-1]["characterStyleOverrides"],
                         {"shared": [], "order": [0, 1], "count": 256})
        for bad in ([True] * 257, [-1] * 257):
            nodes[-1] = dict(nodes[-1], characterStyleOverrides=bad)
            self.assertIsNone(bridge._blocked_text(nodes, shared=True))

    def test_uneven_templates_keep_empty_and_out_of_text_ranges(self):
        ids = [1] * 60 + [2, 2, 1, 1]
        nodes = [dict(type="TEXT", characters=text, characterStyleOverrides=ids,
                      style={}, styleOverrideTable={"1": {}, "2": {}})
                 for text in ("", "한🙂", "x" * 65)] * 180
        expected = layout._summarize_text_runs_reference(nodes)
        styles = color._summarize_text_styles_reference(nodes)
        self.assertEqual([(r["range"]["end"], r["text"]) for r in expected[:2]],
                         [(60, "한🙂"), (62, "")])
        self.assertEqual(len(expected), 900)

        def reply(cmd, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["text"])
            paired = cmd[-1] == "figma-text-styles"
            tag, patterns, order, labels = packet["runNodes"] if paired else packet
            self.assertEqual(tag, "uneven-run-templates")
            self.assertEqual([dict(patterns[i], **label) for i, label in zip(order, labels)], nodes)
            result = {"rows_json": json.dumps(expected)}
            if paired:
                result = {"rows_json": json.dumps(styles), "runs_json": json.dumps(expected)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(cmd, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(_summary_text_rows(nodes), (styles, expected))
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 125, b"", b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
            self.assertEqual(run.call_count, 3)

    def test_shared_run_ranges_keep_each_node_id_name_and_unicode_slice(self):
        plain = [0] * 64
        accent = [0, 1, 1] + [0] * 61
        nodes = [{"type": "TEXT", "id": f"2-{i}", "name": f"N{i}", "style": {"fontSize": 12},
                  "styleOverrideTable": {"1": {"fontWeight": 700}},
                  "characters": f"{i % 10}🙂가" + "x" * 61,
                  "characterStyleOverrides": accent if i % 2 else plain} for i in range(480)]
        styles = color._summarize_text_styles_reference(nodes)
        expected = layout._summarize_text_runs_reference(nodes)
        self.assertEqual(len(expected), 240)
        self.assertEqual((expected[-1]["nodeId"], expected[-1]["nodeName"], expected[-1]["text"]),
                         ("2:479", "N479", "🙂가"))

        def reply(command, **kwargs):
            wire = json.loads(json.loads(kwargs["input"])["text"])
            paired = command[-1] == "figma-text-styles"
            tag, templates, order, labels = wire["runNodes"] if paired else wire
            self.assertEqual(tag, "run-templates")
            self.assertEqual(order, [0, 1] * 240)
            self.assertEqual(len(templates), 2)
            restored = [dict(templates[slot], **label) for slot, label in zip(order, labels)]
            self.assertEqual(restored, nodes)
            result = {"rows_json": json.dumps(expected)}
            if paired:
                result = {"rows_json": json.dumps(styles), "runs_json": json.dumps(expected)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_text_runs_reference", side_effect=AssertionError):
            self.assertEqual(_summary_text_rows(nodes), (styles, expected))
            run.assert_called_once()
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
            self.assertEqual(run.call_count, 2)
        self.assertIs(nodes[1]["characterStyleOverrides"], accent)

    def test_shared_run_decline_and_ambiguous_ids_keep_the_original_ranges(self):
        node = {"type": "TEXT", "characters": "α" * 64, "characterStyleOverrides": [1] * 64,
                "styleOverrideTable": {"1": {"fontWeight": 600}}}
        nodes = [node] * 500
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), \
             patch("subprocess.run", return_value=subprocess.CompletedProcess([], 125, b"", b"")) as run:
            for key in (1, True, -1, 2**32, 1.0, "1", {}):
                nodes[0] = dict(node, characterStyleOverrides=[key] * 64)
                self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes),
                                 layout._summarize_text_runs_reference(nodes))
            run.assert_called_once()

    def test_shared_styles_preserve_sample_prefixes_ties_and_sparse_runs(self):
        long = "🙂" * 81
        first = {"type": "TEXT", "style": {"fontSize": 15},
                 "styleOverrideTable": {"2": {"fontSize": 18}, "1": {}, "3": None}}
        nodes = [dict(first, characters=long, id="1-1", characterStyleOverrides=[2]),
                 dict(first, name="a\nb")]
        nodes += [dict(first, characters=str(i)) for i in range(2000)]
        nodes += [{"type": "TEXT", "style": {"fontSize": 20}}] * len(nodes)
        expected = color._summarize_text_styles_reference(nodes)
        runs = layout._summarize_text_runs_reference(nodes)
        self.assertEqual([(r["fontSize"], r["count"]) for r in expected],
                         [(15, 4004), (18, 2002), (20, 2002)])
        self.assertEqual(expected[0]["samples"], [long[:80], long[:80], "a b", "0", "1"])
        self.assertEqual(runs[0]["text"], "🙂")

        def reply(command, **kwargs):
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(command[-1], "figma-text-styles")
            templates = packet["styleTemplates"]
            self.assertEqual(len(templates), 2)
            self.assertEqual(list(templates[0]["styleOverrideTable"]), ["2", "1", "3"])
            self.assertEqual(packet["order"], [0] * 2002 + [1] * 2002)
            self.assertEqual(packet["samples"], [n.get("characters", n.get("name", "")) for n in nodes])
            result = {"rows_json": json.dumps(expected)}
            if "runNodes" in packet:
                self.assertEqual(packet["runNodes"], nodes[:1])
                result["runs_json"] = json.dumps(runs)
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(color, "_summarize_text_styles_reference", side_effect=AssertionError), \
             patch.object(layout, "_summarize_text_runs_reference", side_effect=AssertionError):
            self.assertEqual(_summary_text_rows(nodes), (expected, runs))
            run.assert_called_once()
            self.assertEqual(color.ColorAnalysis.summarize_text_styles(nodes), expected)
            self.assertEqual(run.call_count, 2)

    def test_style_decline_or_unrepresentable_sample_preserves_python(self):
        nodes = [{"type": "TEXT", "style": {"fontFamily": "A", "fontSize": 14},
                  "characters": "abc"}] * 3000
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), \
             patch("subprocess.run", return_value=subprocess.CompletedProcess([], 125, b"", b"")) as run:
            for sample in ("abc", None, "a" * 1048576):
                nodes[0] = dict(nodes[1], characters=sample)
                self.assertEqual(color.ColorAnalysis.summarize_text_styles(nodes),
                                 color._summarize_text_styles_reference(nodes))
            run.assert_called_once()


class TextBlockTests(unittest.TestCase):
    def test_irregular_overrides_share_one_palette_and_preserve_unicode_ranges(self):
        # Each 128-character block has a distinct pair of accent positions.
        accent = 2**32 - 1
        ids = [accent if j in (i // 64, 64 + i % 64) else 0
               for i in range(270) for j in range(128)]
        text = ("한🙂x" * (len(ids) // 3))[:-2]
        node = dict(type="TEXT", id="7-1", characters=text, characterStyleOverrides=ids,
                    style={"fontSize": 12}, styleOverrideTable={str(accent): {"fontWeight": 800}})
        nodes = [node, dict(type="TEXT", characters="x", style={"fontSize": 10})]
        expected = layout._summarize_text_runs_reference(nodes)
        styles = color._summarize_text_styles_reference(nodes)
        self.assertEqual(expected[0]["text"], "한")
        self.assertEqual(expected[1]["text"], "🙂")
        self.assertIsNone(bridge._blocked_text(nodes))

        def reply(command, **kwargs):
            packed = json.loads(json.loads(kwargs["input"])["text"])["blockedNodes"]
            row = packed[0]["characterStyleOverrides"]
            self.assertEqual(row["palette"], [accent, 0])
            self.assertEqual(row["count"], len(ids))
            packed[0]["characterStyleOverrides"] = [row["palette"][ord(code) - 33] for code in row["indices"]]
            self.assertEqual(packed, nodes)
            result = {"rows_json": json.dumps(expected)}
            if command[-1] == "figma-text-styles":
                result = {"rows_json": json.dumps(styles), "runs_json": json.dumps(expected)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            with patch.object(layout, "_summarize_text_runs_reference", side_effect=AssertionError("fallback")):
                self.assertEqual(_summary_text_rows(nodes), (styles, expected))
                run.assert_called_once()
                self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
                self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 125, b"", b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(nodes), expected)
            self.assertEqual(run.call_count, 3)
        self.assertIs(node["characterStyleOverrides"], ids)

    def test_palette_declines_mixed_ids_excess_keys_and_wire_overflow(self):
        node = dict(type="TEXT", characters="한", styleOverrideTable={"1": {}})
        for ids in ([True], [-1], [1.0], [2**32], ["1"], {}, list(range(95)), [1] * (1024 * 1024 + 1)):
            self.assertIsNone(bridge._indexed_text([dict(node, characterStyleOverrides=ids)]))
        node.update(characterStyleOverrides=list(range(94)))
        self.assertIsNotNone(bridge._indexed_text([node]))
        node["characters"] = "🙂" * 100000
        self.assertIsNone(bridge._indexed_text([node]))

    def setUp(self):
        text = "a" * 125 + "한🙂" * 16500 + "end"
        ids = [0] * 125 + [1] * 33000 + [2] * 3
        self.nodes = [{"id": "3-4", "type": "TEXT", "style": {"fontSize": 12},
                       "characters": text, "characterStyleOverrides": ids,
                       "styleOverrideTable": {"1": {"fontWeight": 600}, "2": {"fontWeight": 900}}},
                      {"id": "5-6", "type": "TEXT", "characters": "ab", "style": {},
                       "characterStyleOverrides": [1, 0], "styleOverrideTable": {"1": {}}}]
        self.styles = color._summarize_text_styles_reference(self.nodes)
        self.runs = layout._summarize_text_runs_reference(self.nodes)

    def test_both_callers_share_a_lossless_wire_shape_and_keep_source_arrays(self):
        self.assertIsNone(bridge._summary_text(self.nodes))
        self.assertEqual([row["text"] for row in self.runs], ["한🙂" * 16500, "end", "a"])
        self.assertEqual(self.runs[0]["range"], {"start": 125, "end": 33125})
        original = self.nodes[0]["characterStyleOverrides"]

        def reply(cmd, **kwargs):
            packed = json.loads(json.loads(kwargs["input"])["text"])
            nodes = packed["blockedNodes"]
            ids = nodes[0]["characterStyleOverrides"]
            self.assertLess(len(ids["blocks"]), 6)
            nodes[0]["characterStyleOverrides"] = [
                key for index in ids["order"] for key in ids["blocks"][index]]
            self.assertEqual(nodes, self.nodes)
            if cmd[-1] == "figma-text-styles":
                result = {"rows_json": json.dumps(self.styles), "runs_json": json.dumps(self.runs)}
            else:
                self.assertEqual(cmd[-1], "figma-text-runs")
                result = {"rows_json": json.dumps(self.runs)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(cmd, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_text_runs_reference", side_effect=AssertionError), \
             patch.object(color, "_summarize_text_styles_reference", side_effect=AssertionError):
            self.assertEqual(_summary_text_rows(self.nodes), (self.styles, self.runs))
            run.assert_called_once()
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(self.nodes), self.runs)
            self.assertEqual(run.call_count, 2)
        self.assertIs(original, self.nodes[0]["characterStyleOverrides"])

    def test_declined_and_corrupt_receipts_keep_reference_slices(self):
        for code, body in ((125, b""), (0, b'{"schema_version":1,"result":{"rows_json":"["}}')):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
                 patch.object(Path, "is_file", return_value=True), \
                 patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, body, b"")) as run:
                self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(self.nodes), self.runs)
                run.assert_called_once()

    def test_ambiguous_shapes_and_oversized_escaped_text_stay_local(self):
        for key in (True, -1, 1.0, 2**32, "1", {}):
            self.nodes[0]["characterStyleOverrides"][1] = key
            self.assertIsNone(bridge._blocked_text(self.nodes))
        self.nodes[0]["characterStyleOverrides"][1] = 0
        self.nodes[0]["characters"] = "short"
        packet = json.loads(bridge._blocked_text(self.nodes))
        row = packet["blockedNodes"][0]["characterStyleOverrides"]
        self.assertEqual(row["count"], 33128)
        self.assertEqual([key for slot in row["order"] for key in row["blocks"][slot]],
                         self.nodes[0]["characterStyleOverrides"])
        self.nodes[0].update(characters="x" * 33000, characterStyleOverrides=list(range(33000)))
        self.assertIsNone(bridge._blocked_text(self.nodes))
        self.nodes[0].update(characters="🙂" * 100000, characterStyleOverrides=[1] * 100000)
        self.assertIsNone(bridge._blocked_text(self.nodes))
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}), \
             patch.object(bridge, "_blocked_text", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_text_runs(self.nodes),
                             layout._summarize_text_runs_reference(self.nodes))
