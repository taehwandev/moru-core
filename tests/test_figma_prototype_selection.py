"""Large offline summaries retain prototype order, labels and edge metadata."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))
import figma_summary as summary
from figma_native_probe import _summary_text
from figma_interaction_analysis import _summarize_flow_interactions_reference


class PrototypeSelectionTests(unittest.TestCase):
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
