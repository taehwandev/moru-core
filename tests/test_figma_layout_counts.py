"""Offline metric batches must reproduce ordered counts without sending node data."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_layout_analysis as layout
from figma_native_probe import _summary_text


class LayoutCountTests(unittest.TestCase):
    def test_frequency_groups_keep_large_distinct_counts_inside_the_real_response_limit(self):
        values = list(range(31499, -1, -1))
        nodes = [{"itemSpacing": i, "private": "hidden"} for i in [8, 9, 8, 9, 3, *values]]
        expected = layout._summarize_layout_metrics_reference(nodes)
        def encode(result):
            return json.dumps({"schema_version": 1, "result": result}, separators=(",", ":")).encode()
        legacy = encode({"observations": len(nodes), "metrics_json": json.dumps(expected, separators=(",", ":"))})
        self.assertGreater(len(legacy), 1024 * 1024)
        groups = [[3, ["8", "9"]], [2, ["3"]], [1, [str(i) for i in values if i not in (8, 9, 3)]]]
        compact = encode({"observations": len(nodes), "metric_groups": {"itemSpacing": groups}})
        self.assertLess(len(compact), 1024 * 1024)
        def reply(cmd, **kwargs):
            request = json.loads(kwargs["input"])["text"]
            self.assertIn("columns", json.loads(request))
            self.assertNotIn("hidden", request)
            return subprocess.CompletedProcess(cmd, 0, compact, b"")
        with (patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True),
              patch.object(Path, "is_file", return_value=True),
              patch("subprocess.run", side_effect=reply) as run,
              patch.object(layout, "_summarize_layout_metrics_reference", side_effect=AssertionError)):
            actual = layout.LayoutAnalysis.summarize_layout_metrics(nodes)
        run.assert_called_once()
        self.assertTrue(actual == expected)

    def test_metric_groups_check_totals_radii_precedence_and_decline_incomplete_data(self):
        groups = {"itemSpacing": [[2400, ["2.67", "4"]]], "layoutMode": [[2400, ["Z", "A"]]],
                  "cornerRadius": [[3600, ["1", "2"]]]}
        good = {"observations": len(self.rows), "metric_groups": groups}
        for result in (good, dict(good, observations=0), dict(good, metric_groups={}), dict(good, extra=True),
                       dict(good, metric_groups=dict(groups, unknown=[])), None):
            with (patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}),
                  patch.object(layout, "_probe", return_value=result),
                  patch.object(layout, "_summarize_layout_metrics_reference", return_value=self.expected) as local):
                self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(self.rows), self.expected)
                self.assertEqual(local.call_count, int(result is not good))
        for broken in ([[2400, ["Z"]]], [[2400, ["Z", "Z"]]], [[2400, ["Z"]], [2400, ["A"]]],
                       [[1, ["Z"]], [4799, ["A"]]], [[True, ["Z"]]], [[4800, [None]]], [[1]], []):
            result = dict(good, metric_groups=dict(groups, layoutMode=broken))
            with (patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}),
                  patch.object(layout, "_probe", return_value=result),
                  patch.object(layout, "_summarize_layout_metrics_reference", return_value=self.expected) as local):
                self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(self.rows), self.expected)
                local.assert_called_once()

    def setUp(self):
        self.rows = [
            {"itemSpacing": 2.675, "layoutMode": "Z", "rectangleCornerRadii": [1, 2, 1, True]},
            {"itemSpacing": 4, "layoutMode": "A", "cornerRadius": 2},
            {"itemSpacing": 4, "layoutMode": "A", "cornerRadius": 2},
            {"itemSpacing": 2.67, "layoutMode": "Z", "cornerRadius": 1},
        ] * 1200
        self.expected = layout._summarize_layout_metrics_reference(self.rows)

    def test_real_transport_keeps_first_occurrence_and_typed_radii(self):
        self.assertIsNone(_summary_text(self.rows))
        self.assertEqual(self.expected["itemSpacing"], [
            {"value": "2.67", "count": 2400}, {"value": "4", "count": 2400}])
        self.assertEqual(self.expected["cornerRadius"][0]["count"], 3600)
        nodes = [dict(row, characters="private", id=str(i)) for i, row in enumerate(self.rows)]

        def reply(cmd, **kwargs):
            self.assertEqual(cmd[-1], "figma-layout-metrics")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            data = json.loads(text)
            self.assertEqual(len(data["templates"]), 3)
            self.assertEqual(data["order"], [0, 1, 1, 2] * 1200)
            expanded = [data["templates"][index] for index in data["order"]]
            self.assertEqual(json.dumps(expanded, sort_keys=True), json.dumps(self.rows, sort_keys=True))
            result = {"metrics_json": json.dumps(self.expected), "observations": len(expanded)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(cmd, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_layout_metrics_reference", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(nodes), self.expected)
        run.assert_called_once()

    def test_templates_distinguish_equal_python_values_and_decline_bad_shapes(self):
        rows = [{"itemSpacing": v, "rectangleCornerRadii": [0, v, 1, 2]}
                for v in (True, 1, 1.0)] * 1400
        batch = layout._metric_batch(rows)
        self.assertEqual(batch["order"], [0, 1, 2] * 1400)
        self.assertEqual(len(batch["templates"]), 3)
        rows[-1]["rectangleCornerRadii"] = [1, [], 2, 3]
        self.assertIs(layout._metric_batch(rows), rows)
        unique = [{"itemSpacing": i} for i in range(12000)]
        self.assertEqual(layout._metric_batch(unique),
                         {"observations": 12000, "columns": {"itemSpacing": list(range(12000))}})
        small = self.rows[:2]
        self.assertIs(layout._metric_batch(small), small)

    def test_distinct_combinations_use_one_ordered_column_batch(self):
        rows = [{"paddingTop": i % 101, "maxWidth": i // 101, "layoutMode": "H" if i % 2 else "V",
                 "cornerRadius": 2.675} for i in range(5200)]
        rows[0]["rectangleCornerRadii"] = [1, 2.67, 1, True]
        del rows[-1]["cornerRadius"]
        expected = layout._summarize_layout_metrics_reference(rows)
        self.assertEqual(expected["layoutMode"][0], {"value": "V", "count": 2600})
        self.assertEqual(expected["cornerRadius"][0], {"value": "2.67", "count": 5199})
        self.assertIsNone(_summary_text(rows))
        nodes = [dict(row, name="private") for row in rows]

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-metrics")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            packet = json.loads(text)
            self.assertEqual(packet["observations"], 5200)
            columns = packet["columns"]
            self.assertTrue(all(len(column) == 5200 for column in columns.values()))
            self.assertIs(columns["rectangleCornerRadii"][0][-1], True)
            self.assertIsNone(columns["cornerRadius"][-1])
            decoded = [dict(zip(columns, values)) for values in zip(*columns.values())]
            self.assertEqual(layout._summarize_layout_metrics_reference(decoded), expected)
            result = {"metrics_json": json.dumps(expected), "observations": 5200}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(nodes), expected)
            run.assert_called_once()
        self.assertNotIn("cornerRadius", nodes[-1])

    def test_dense_combinations_count_typed_column_references_in_first_seen_order(self):
        rows = [{"paddingLeft": i % 127, "paddingTop": i // 127, "itemSpacing": (True, 1, 2.675, 2.67)[i % 4],
                 "layoutMode": "V" if i % 2 == 0 else "H", "cornerRadius": 9, "name": "private"}
                for i in range(8000)]
        for row in rows[::3]:
            row["rectangleCornerRadii"] = [2.675, True, 1, 2.67]
        del rows[1]["itemSpacing"]
        expected = layout._summarize_layout_metrics_reference(rows)
        self.assertEqual(expected["itemSpacing"], [{"value": "2.67", "count": 4000},
                                                   {"value": "1", "count": 1999}])
        self.assertEqual(expected["layoutMode"][0], {"value": "V", "count": 4000})
        self.assertEqual(expected["cornerRadius"][0], {"value": "2.67", "count": 5334})

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-metrics")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet["observations"], len(rows))
            self.assertNotIn("private", str(packet))
            decoded = [{} for _ in rows]
            for key, (values, order) in packet["dictionaries"].items():
                indices = [int(order[i:i+4], 16) for i in range(0, len(order), 4)]
                self.assertEqual(list(dict.fromkeys(indices)), list(range(len(values))))
                if key == "itemSpacing":
                    self.assertEqual(len(indices), len(rows) - 1)
                    self.assertIs(values[0], True)
                    self.assertIs(type(values[-1]), int)
                for node, index in zip(decoded, indices):
                    if key == "cornerRadius":
                        node[key], node["rectangleCornerRadii"] = values[index]
                    else:
                        node[key] = values[index]
            self.assertEqual(layout._summarize_layout_metrics_reference(decoded), expected)
            result = {"metrics_json": json.dumps(expected), "observations": len(rows)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_layout_metrics_reference",
                          wraps=layout._summarize_layout_metrics_reference) as local:
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows), expected)
            self.assertEqual(local.call_count, 1)  # Independent decoding in the transport fixture.
            run.assert_called_once()
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows), expected)
            self.assertEqual(local.call_count, 2)
            rows[-1]["rectangleCornerRadii"] = [1, 2, [], 4]
            self.assertIs(layout._metric_batch(rows), rows)
        self.assertEqual(rows[0]["rectangleCornerRadii"], [2.675, True, 1, 2.67])

    def test_wide_layout_packs_small_columns_only_and_declines_once_on_old_reader(self):
        rows = []
        for i in range(16000):
            row = {key: (i >> bit) & 1 for bit, key in enumerate(layout._NUMERIC_KEYS)}
            row.update({key: "AB"[(i >> (bit + 11)) & 1] for bit, key in enumerate(layout._ENUM_KEYS)})
            row.update(itemSpacing=i % 257, paddingLeft=i % 256, name="private")
            if i % 3 == 0:
                row["rectangleCornerRadii"] = [2, 4, 2, 4]
            rows.append(row)
        expected = layout._summarize_layout_metrics_reference(rows)

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-metrics")
            self.assertLess(len(kwargs["input"]), 1024 * 1024)
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet["observations"], len(rows))
            columns = packet["dictionaries"]
            self.assertEqual(set(columns), set(expected))
            for key, (values, order) in columns.items():
                self.assertEqual(order.startswith("!"), key != "itemSpacing")
                width = 2 if order.startswith("!") else 4
                packed = order.lstrip("!")
                self.assertEqual(len(packed), width * len(rows))
                actual = [values[int(packed[i:i + width], 16)] for i in range(0, len(packed), width)]
                original = [[r[key], r.get("rectangleCornerRadii")] for r in rows] if key == "cornerRadius" else [
                    r[key] for r in rows]
                self.assertEqual(actual, original)
            result = {"metrics_json": json.dumps(expected), "observations": len(rows)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with (patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True),
              patch.object(Path, "is_file", return_value=True),
              patch("subprocess.run", side_effect=reply) as run,
              patch.object(layout, "_summarize_layout_metrics_reference", return_value=expected) as local):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows), expected)
            run.assert_called_once()
            local.assert_not_called()
            run.reset_mock()
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows), expected)
            run.assert_called_once()
            local.assert_called_once_with(rows)

    def test_column_budget_and_mismatched_receipts_fall_back(self):
        rows = [{"itemSpacing": i, "layoutMode": "V"} for i in range(16000)]
        self.assertIs(layout._metric_batch(rows), rows)
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows),
                             layout._summarize_layout_metrics_reference(rows))
            run.assert_not_called()
        rows = rows[:7000]
        receipt = {"observations": 6999, "metrics_json": '{"layoutMode":[{"value":"V","count":1}]}'}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), \
             patch.object(layout, "_probe", return_value=receipt) as probe:
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows),
                             layout._summarize_layout_metrics_reference(rows))
            self.assertIn("columns", probe.call_args.args[1])
        rows[-1]["itemSpacing"] = []
        self.assertIs(layout._metric_batch(rows), rows)

    def test_sparse_samples_keep_independent_order_and_paired_radii(self):
        fields = ("itemSpacing", "paddingLeft", "paddingRight", "maxWidth", "maxHeight")
        rows = [{fields[i % 5]: i} for i in range(12000)]
        rows[0].update(cornerRadius=2.675, layoutMode="V")
        rows[3].update(rectangleCornerRadii=[2, 1, True, 1], layoutMode="H")
        rows[-1].update(cornerRadius=100, rectangleCornerRadii=[2, 2, 1, False])
        expected = layout._summarize_layout_metrics_reference(rows)
        self.assertEqual(expected["cornerRadius"], [{"value": "2", "count": 3},
                         {"value": "1", "count": 3}, {"value": "2.67", "count": 1}])
        self.assertIsNone(_summary_text(rows))

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-layout-metrics")
            packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(packet["observations"], len(rows))
            samples = packet["samples"]
            self.assertEqual(samples["cornerRadius"], [2.675, None, 100])
            self.assertEqual(samples["rectangleCornerRadii"], [None, [2, 1, True, 1], [2, 2, 1, False]])
            self.assertEqual(samples["layoutMode"], ["V", "H"])
            for i, key in enumerate(fields):
                self.assertEqual(samples[key], list(range(i, len(rows), 5)))
            result = {"metrics_json": json.dumps(expected), "observations": len(rows)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(layout, "_summarize_layout_metrics_reference", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows), expected)
            run.assert_called_once()
        self.assertNotIn("cornerRadius", rows[3])
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), \
             patch.object(layout, "_probe", return_value={"metrics_json": "{}", "observations": 3}):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(rows), expected)

    def test_sparse_samples_reject_bad_late_values_and_charge_corner_padding(self):
        rows = [{"itemSpacing": i} for i in range(15999)]
        rows[-1].update(rectangleCornerRadii=[1, 2, 3])
        self.assertIs(layout._metric_batch(rows), rows)
        rows = [{"cornerRadius": i} for i in range(15995)]
        rows.append({"rectangleCornerRadii": [1, 2, 3, 4]})
        self.assertIs(layout._metric_batch(rows), rows)

    def test_malformed_or_missing_counts_restore_the_whole_reference(self):
        receipt = {"observations": len(self.rows), "metrics_json": json.dumps(self.expected)}
        for invalid in (None, {"metrics": {}}, dict(receipt, observations=True),
                        dict(receipt, observations=len(self.rows) - 1),
                        dict(receipt, metrics_json="{"), dict(receipt, metrics_json="{}"),
                        dict(receipt, metrics_json='{"itemSpacing":[{"value":"4","count":4801}]}')):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), \
                 patch.object(layout, "_probe", return_value=invalid) as probe:
                self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(self.rows), self.expected)
                probe.assert_called_once()
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}), \
             patch.object(layout, "_metric_batch", side_effect=AssertionError):
            self.assertEqual(layout.LayoutAnalysis.summarize_layout_metrics(self.rows), self.expected)
