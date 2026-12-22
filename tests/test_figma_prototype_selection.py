"""Large offline summaries retain prototype order, labels and edge metadata."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_summary as summary
import figma_interaction_analysis as analysis
from figma_native_probe import _summary_text
from figma_interaction_analysis import _summarize_flow_interactions_reference


class PrototypeSelectionTests(unittest.TestCase):
    def test_small_input_with_amplified_actions_and_labels_uses_one_receipt(self):
        trigger = {"type": "CLICK", "metadata": "x" * 1024}
        actions = [{"destinationId": "3-4", "tag": i} for i in range(3000)]
        nodes = [{"id": "1-2", "name": "Go", "interactions": [{"trigger": trigger, "actions": actions}]}]
        edges = [{"fromNodeId": "1-2", "toNodeId": "3:4"}] * 2048
        names = {"3:4": "z" * 768}
        args = nodes, edges, names, {"1:2"}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._flow_links(*args)
        self.assertTrue(all(len(json.dumps(rows)) > 1024 * 1024 for rows in expected))
        fields = {k: v for k, v in expected[0][0].items()
                  if k not in ("rawTrigger", "rawAction", "fromName", "toName")}
        refs = [[[0, 1, n + 1], 0] for n in range(len(actions))]

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            text = json.loads(kwargs["input"])["text"]
            self.assertEqual(json.loads(text), ["prototype-links", [nodes, edges, names, ["1:2"]]])
            rows = ["prototype-plan", json.dumps([[fields], refs]), "1" * len(edges)]
            result = {"result_json": json.dumps(rows)}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            self.assertLess(len(body), 1024 * 1024 - 64)
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(summary, "normalize_node_id", side_effect=AssertionError("edge replay")), \
             patch.object(summary, "summarize_flow_interactions", side_effect=AssertionError("action replay")):
            actual = summary._flow_links(*args)
        run.assert_called_once()
        self.assertTrue(actual == expected)
        self.assertEqual(list(actual[0][0]), list(expected[0][0]))
        self.assertIs(actual[0][-1]["rawAction"], actions[-1])
        self.assertIs(actual[0][-1]["rawTrigger"], trigger)
        self.assertIsNot(actual[0][0]["transition"], actual[0][1]["transition"])
        self.assertIs(actual[1][-1]["toName"], names["3:4"])

    def test_invalid_action_plan_keeps_valid_edge_mask_and_vice_versa(self):
        slots = [[0, 1, 1], [0, 1, 2], [0, 2, 0]]
        templates = [{k: v for k, v in row.items() if k not in ("rawTrigger", "rawAction", "fromName", "toName")}
                     for row in self.rows]
        refs = [[slot, i] for i, slot in enumerate(slots)]
        with patch.object(summary, "bundle_projection",
                          return_value=["prototype-plan", json.dumps([templates, refs]), "100"]), \
             patch.object(summary, "summarize_flow_interactions", side_effect=AssertionError("lost actions")):
            self.assertEqual(summary._flow_links(*self.args), self.expected)
        for bad in (None, "?", json.dumps([templates, refs[::-1]]), json.dumps([templates, refs[:-1]]),
                    json.dumps([templates, [[slots[0], False], *refs[1:]]])):
            with patch.object(summary, "bundle_projection", return_value=["prototype-plan", bad, "101"]), \
                 patch.object(summary, "normalize_node_id", side_effect=AssertionError("lost mask")), \
                 patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(summary._flow_links(*self.args), self.expected)
        self.nodes[0]["interactions"][0]["trigger"] = None
        with patch.object(summary, "bundle_projection",
                          return_value=["prototype-plan", json.dumps([templates, refs]), "101"]), \
             patch.object(summary, "normalize_node_id", side_effect=AssertionError("lost mask")), \
             patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            self.assertEqual(summary._flow_links(*self.args), self.expected)

    def test_dense_edges_keep_aliases_and_restore_actions_without_replaying_visibility(self):
        action = {"destinationId": "3-4", "private": "raw action"}
        nodes = [{"id": "1-2", "name": "Open", "interactions": [{"actions": [action]}]}]
        names = {"3:4": "홈", "3-4": "raw"}
        rendered = {"1:2", "٣:４"}
        sources = ["1-2", "1%3A2", "hidden", "٣-４", "1-2"]
        edges = [{"fromNodeId": sources[i % 5], "extra": [i, "private"],
                  **({} if i % 5 == 2 else {"toNodeId": "3-4" if i % 2 else "3:4"})} for i in range(32000)]
        args = nodes, edges, names, rendered
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._flow_links(*args)
        self.assertEqual(len(expected[1]), 25600)
        fields = {k: v for k, v in expected[0][0].items()
                  if k not in ("fromName", "toName", "rawTrigger", "rawAction")}
        rows = [[[0, 1, 1], fields]]
        mask = "11011" * 6400

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("private", text)
            kind, (indexed, ids, visible) = json.loads(text)
            self.assertEqual(kind, "prototype-selection")
            self.assertIn("indexed", indexed)
            self.assertEqual(set(visible), rendered)
            self.assertEqual(ids["sources"], sources[:4])
            self.assertTrue(ids["order"] == "00000001000200030000" * 6400)
            result = {"result_json": json.dumps(["prototype-indexed", rows, mask])}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(summary, "normalize_node_id", side_effect=AssertionError("edge replay")), \
             patch.object(summary, "summarize_flow_interactions", side_effect=AssertionError("action replay")):
            actual = summary._flow_links(*args)
        run.assert_called_once()
        self.assertTrue(actual == expected)
        self.assertIs(actual[0][0]["rawAction"], action)
        self.assertIs(actual[1][-1]["extra"], edges[-1]["extra"])
        inconsistent = mask[:-1] + "0"
        with patch.object(summary, "bundle_projection", return_value=["prototype-indexed", rows, inconsistent]), \
             patch.object(summary, "summarize_flow_interactions", side_effect=AssertionError("lost actions")):
            self.assertTrue(summary._flow_links(*args) == expected)

    def test_large_source_index_declines_non_strings_and_over_limit_edges(self):
        from figma_native_probe import _compact_bundle_text

        edges = [{"fromNodeId": "1-2"}] * 32000
        packet = ["prototype-links", [[], edges, {}, ["1:2"]]]
        self.assertIsNotNone(_compact_bundle_text(packet))
        edges.append(edges[0])
        self.assertIsNone(_compact_bundle_text(packet))
        edges.pop()
        edges[-1] = {"fromNodeId": 1}
        self.assertIsNone(_compact_bundle_text(packet))
        edges[:] = [{"fromNodeId": str(i)} for i in range(32000)]
        self.assertIsNone(_compact_bundle_text(packet))

    def test_standalone_repeated_actions_use_one_plan_and_keep_raw_objects(self):
        trigger = {"type": "CLICK", "condition": "x" * 1100000}
        actions = [{"destinationId": "3-4", "tag": n, "transition": {"duration": 125}}
                   for n in range(3400)]
        nodes = [{"id": "u"}, {"id": "1-2", "name": "Card", "interactions": [
            {"trigger": trigger, "actions": actions}, {}]}, {"id": "5-6", "transitionNodeID": "7-8"}]
        expected = _summarize_flow_interactions_reference(nodes)
        refs = [[[1, 1, i + 1], 0] for i in range(len(actions))] + [[[1, 2, 0], 1], [[2, 0, 0], 2]]

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-prototype-interactions")
            text = json.loads(kwargs["input"])["text"]
            self.assertNotIn("condition", text)
            self.assertNotIn("tag", text)
            projected = json.loads(text)["indexed"]
            values = _summarize_flow_interactions_reference(projected)
            self.assertEqual(len(values), len(refs))
            definitions = [{k: v for k, v in row.items() if k not in ("rawTrigger", "rawAction", "fromName")}
                           for row in (values[0], *values[-2:])]
            result = {"plan": json.dumps([definitions, refs])}
            body = json.dumps({"schema_version": 1, "result": result}).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(analysis, "_summarize_flow_interactions_reference", side_effect=AssertionError("fallback")):
            rows = analysis.summarize_flow_interactions(nodes)
        run.assert_called_once()
        self.assertEqual(rows, expected)
        self.assertEqual(list(rows[0]), list(expected[0]))
        self.assertIs(rows[1]["rawTrigger"], trigger)
        self.assertIs(rows[-3]["rawAction"], actions[-1])
        self.assertIsNot(rows[0]["transition"], rows[1]["transition"])

    def test_standalone_bad_plan_cannot_return_partial_or_reordered_results(self):
        nodes = [{"id": "1-1", "interactions": [{"actions": [{"type": "NODE"}]}]}]
        expected = _summarize_flow_interactions_reference(nodes)
        row = {k: v for k, v in expected[0].items() if k not in ("rawTrigger", "rawAction", "fromName")}
        for refs in ([], [[[0, 1, 1], True]], [[[0, 1, 1], -1]], [[[0, 1, 1], 1]],
                     [[[0, 1, 0], 0]], [[[0, 1, 1], 0]] * 2, [False]):
            with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}), \
                 patch.object(analysis, "_probe", return_value={"plan": json.dumps([[row], refs])}), \
                 patch.object(analysis, "_summarize_flow_interactions_reference",
                              wraps=_summarize_flow_interactions_reference) as fallback:
                self.assertEqual(analysis.summarize_flow_interactions(nodes), expected)
                fallback.assert_called_once_with(nodes)

    def test_compact_plan_cannot_amplify_large_transition_metadata(self):
        nodes = [{"id": "1-1", "interactions": [{"actions": [{}, {}]}]}]
        row = _summarize_flow_interactions_reference(nodes)[0]
        fields = {k: v for k, v in row.items() if k not in ("rawTrigger", "rawAction", "fromName")}
        fields["transition"]["easingType"] = "x" * 530000
        refs = [[[0, 1, 1], 0], [[0, 1, 2], 0]]
        self.assertIsNone(analysis._interaction_plan(json.dumps([[fields], refs]), nodes))

    def test_oversized_actions_restore_original_slots_and_decline_bad_indices(self):
        large = "offline-only" * 100000
        trigger = {"type": "ON_CLICK", "details": large}
        action = {"type": "NODE", "destinationID": "5-6", "extra": large,
                  "transition": {"duration": 250, "type": "DISSOLVE", "unrelated": large}}
        self.nodes[0].update(name="First", interactions=[
            {"trigger": trigger, "actions": [action, {}]}, {"actions": []}])
        self.nodes.append({"id": "7-1", "name": "Next", "transitionNodeID": "3-4"})
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = summary._flow_links(*self.args)
        slots = [[0, 1, 1], [0, 1, 2], [0, 2, 0], [1, 0, 0]]
        rows = [[slot, {k: v for k, v in item.items() if k not in ("rawTrigger", "rawAction", "fromName", "toName")}]
                for slot, item in zip(slots, expected[0])]

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            text = json.loads(kwargs["input"])["text"]
            self.assertLess(len(text), 700)
            kind, (packet, sources, rendered) = json.loads(text)
            self.assertEqual((kind, sources, rendered), ("prototype-selection", ["1-2", "4:4", "1-2"], ["1:2"]))
            self.assertEqual(packet["indexed"][0]["interactions"][0], {
                "trigger": {"type": "ON_CLICK"}, "actions": [
                    {"type": "NODE", "destinationID": "5-6", "transition": {"duration": 250, "type": "DISSOLVE"}}, {}]})
            measured = _summarize_flow_interactions_reference(packet["indexed"])
            self.assertEqual(len(measured), len(rows))
            for compact, (_, fields) in zip(measured, rows):
                self.assertEqual({key: compact[key] for key in fields}, fields)
            result = {"result_json": json.dumps(["prototype-indexed", rows, "101"])}
            return subprocess.CompletedProcess(command, 0, json.dumps({"schema_version": 1, "result": result}).encode(), b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run:
            actual = summary._flow_links(*self.args)
        run.assert_called_once()
        self.assertEqual(actual, expected)
        self.assertIs(actual[0][0]["rawAction"], action)
        self.assertIs(actual[0][1]["rawTrigger"], trigger)
        for bad in (rows[:-1], rows[::-1], [[[-1, 1, 1], rows[0][1]], *rows[1:]],
                    [[[False, 1, 1], rows[0][1]], *rows[1:]], [rows[0]] * 4):
            with patch.object(summary, "bundle_projection", return_value=["prototype-indexed", bad, "101"]), \
                 patch.object(summary, "normalize_node_id", side_effect=AssertionError("lost valid edge mask")), \
                 patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(summary._flow_links(*self.args), expected)

    def setUp(self):
        self.nodes = [{"id": "1-2", "transitionNodeID": "3-4", "interactions": [
            {"actions": [{"destinationID": "5-6"}, {}]}, {"trigger": {"type": "ON_CLICK"}},
        ]}]
        self.edges = [{"fromNodeId": "1-2", "toNodeId": "5:6", "extra": {"tag": "original"}},
                      {"fromNodeId": "4:4"},
                      {"fromNodeId": "1-2", "toNodeId": "3-4", "toName": "stale"}]
        self.names = {"3:4": "Home", "5:6": "버튼", "9:1": "irrelevant" * 110000}
        self.args = self.nodes, self.edges, self.names, {"1:2"}
        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
            self.expected = summary._flow_links(*self.args)
        self.rows = [dict(item, toName="") for item in _summarize_flow_interactions_reference(self.nodes)]

    def test_oversized_labels_use_one_probe_and_keep_raw_destinations(self):
        self.assertIsNone(_summary_text([self.nodes, self.edges, self.names, ["1:2"]]))

        def reply(command, **kwargs):
            self.assertEqual(command[-1], "figma-bundle-projection")
            kind, packet = json.loads(json.loads(kwargs["input"])["text"])
            self.assertEqual(kind, "prototype-selection")
            self.assertEqual(packet, [self.nodes, ["1-2", "4:4", "1-2"], ["1:2"]])
            rows = ["prototype-selection", self.rows, "101"]
            body = json.dumps({"schema_version": 1, "result": {"result_json": json.dumps(rows)}})
            return subprocess.CompletedProcess(command, 0, body.encode(), b"")

        with patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": ""}, clear=True), \
             patch.object(Path, "is_file", return_value=True), patch("subprocess.run", side_effect=reply) as run, \
             patch.object(summary, "normalize_node_id", side_effect=AssertionError("repeated edge filtering")), \
             patch.object(summary, "summarize_flow_interactions", side_effect=AssertionError("repeated extraction")):
            linked, visible = summary._flow_links(*self.args)
        run.assert_called_once()
        self.assertEqual((linked, visible), self.expected)
        self.assertEqual([row["toName"] for row in linked], ["버튼", "Home", "Home"])
        self.assertEqual([edge["toName"] for edge in visible], ["버튼", ""])
        self.assertIs(visible[0]["extra"], self.edges[0]["extra"])
        self.assertEqual(self.edges[2]["toName"], "stale")

    def test_invalid_selection_replays_only_affected_section(self):
        for mask in (None, 101, "01", "1001", "1x1"):
            with patch.object(summary, "bundle_projection", return_value=["prototype-selection", self.rows, mask]), \
                 patch.object(summary, "summarize_flow_interactions", side_effect=AssertionError("lost rows")):
                self.assertEqual(summary._flow_links(*self.args), self.expected)
        for rows in (None, [], [{}], [{"fromNodeId": "1:2", "toNodeId": "3:4", "toName": ""}],
                     [dict(self.rows[0], toNodeId=[])]):
            with patch.object(summary, "bundle_projection", return_value=["prototype-selection", rows, "101"]), \
                 patch.object(summary, "normalize_node_id", side_effect=AssertionError("lost selection")), \
                 patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(summary._flow_links(*self.args), self.expected)
