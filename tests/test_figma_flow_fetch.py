from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

TOOL_DIR = Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"
sys.path.insert(0, str(TOOL_DIR))

import figma_flow_fetch as flow_fetch
from figma_flow_fetch import FigmaFlowFetcher


class FigmaFlowFetcherResilienceTests(unittest.TestCase):
    def test_one_failed_batch_does_not_discard_other_batches(self) -> None:
        class FakeApi:
            def get_json(self, url: str) -> dict:
                ids = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ids"][0].split(",")
                if ids == ["1:1"]:
                    return {
                        "nodes": {
                            "1:1": {
                                "document": {
                                    "id": "1:1",
                                    "name": "Flow",
                                    "type": "SECTION",
                                    "children": [
                                        {
                                            "id": f"1:{index + 10}",
                                            "type": "FRAME",
                                            "reactions": [{"action": {"destinationId": f"2:{index}"}}],
                                        }
                                        for index in range(1, 102)
                                    ],
                                }
                            }
                        }
                    }
                if len(ids) == 100:
                    raise RuntimeError("Figma API failed (503).")
                return {
                    "nodes": {
                        ids[0]: {
                            "document": {"id": ids[0], "name": "Recovered", "type": "FRAME"}
                        }
                    }
                }

        warnings: list[str] = []
        raw, documents, _, _, _ = FigmaFlowFetcher(FakeApi()).fetch(
            "FILE",
            "1:1",
            max_flow_depth=1,
            warnings=warnings,
        )

        self.assertIn("1:1", documents)
        self.assertIn("2:101", documents)
        self.assertEqual(len(raw), 2)
        self.assertEqual(len(warnings), 1)
        self.assertIn("batch 1", warnings[0])


class FigmaFlowDecisionTests(unittest.TestCase):
    def test_response_admission_preserves_raw_payload_and_merge_warnings(self) -> None:
        for response, payload, decision, warning in (
            ({"error": ["fixture"], "status": 200, "nodes": []},
             [True, "", False], "error", "batch 1: status=200"),
            ({"status": 503, "nodes": {}},
             [False, "5", True], "error", "batch 1: status=503"),
            ({"status": "404 unavailable", "nodes": []},
             [False, "4", False], "error", "batch 1: status=404 unavailable"),
            ({"status": 200, "nodes": []},
             [False, "2", False], "malformed", "malformed nodes object."),
            ({"nodes": {"1-1": None}}, [False, "", True, [None]], "merge", "Node 1:1 was not returned"),
            ({}, [False, "", True], "merge", None),
        ):
            for receipt in ({"result_json": json.dumps([decision])}, None, {"result_json": '["unknown"]'}):
                with self.subTest(decision=decision, response=response, receipt=receipt):
                    def probe(operation, value, _source):
                        if operation == "figma-flow-admission":
                            self.assertEqual(value, payload)
                            return receipt
                        return None

                    warnings = []
                    with patch("figma_native_probe.request", side_effect=probe) as request:
                        api = type("FakeApi", (), {"get_json": lambda self, url: response})()
                        raw, documents, _, _, _ = FigmaFlowFetcher(api).fetch("FILE", "1:1", 0, warnings)
                    request.assert_any_call("figma-flow-admission", payload, flow_fetch.__file__)
                    self.assertIs(raw[0], response)
                    self.assertEqual(documents, {})
                    self.assertEqual(len(warnings), int(warning is not None))
                    if warning:
                        self.assertIn(warning, warnings[0])

    def test_document_actions_keep_warning_order_and_original_documents(self):
        document = {}
        response = {"nodes": {"1-1": None, "2-1": {}, "3-1": {"document": document}}}
        api = type("FakeApi", (), {"get_json": lambda self, url: response})()
        for actions in (["missing", "no_document", "merge"], ["missing"], ["merge"] * 3, ["?"] * 3,
                        ["missing", "no_document", "missing"], ["no_document", "missing", "merge"]):
            warnings = []
            with patch.object(flow_fetch, "extraction_rows", return_value=["merge", actions]) as probe:
                _, documents, _, _, _ = FigmaFlowFetcher(api).fetch("FILE", "1:1", 0, warnings)
            self.assertEqual(probe.call_args_list[0].args[1], [False, "", True, [None, False, True]])
            self.assertIs(documents["3:1"], document)
            self.assertEqual(warnings, ["Node 1:1 was not returned by Figma.",
                                        "Node 2:1 has no document payload."])

    def test_frontier_filters_later_visited_nodes_and_keeps_first_discovery(self) -> None:
        graph = {
            "1:1": ["2:1", "2:2"],
            "2:1": ["3:2", "2:2", "3:1"],
            "2:2": ["3:1", "1:1", "3:2"],
            "3:1": ["4:1"],
            "3:2": [],
        }
        frontiers = [
            [["2:1", "2:2"], ["1:1"]],
            [["3:2", "2:2", "3:1", "3:1", "1:1", "3:2"], ["1:1", "2:1", "2:2"]],
        ]
        for receipt in ([0, 2], None, [0, 1], [0, 2, 3], [2, 0], [0, True], [0, 9]):
            with self.subTest(receipt=receipt):
                calls = []
                projected = []

                class FakeApi:
                    def get_json(self, url):
                        batch = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ids"][0].split(",")
                        calls.append(batch)
                        return {"nodes": {
                            node: {"document": {"id": node, "reactions": [
                                {"destinationId": target} for target in graph[node]
                            ]}}
                            for node in batch
                        }}

                def probe(operation, value, _source):
                    if operation != "figma-flow-frontier":
                        return None
                    projected.append(value)
                    rows = [0, 1] if len(projected) == 1 else receipt
                    return {"result_json": json.dumps(rows)} if rows is not None else None

                warnings = []
                with patch("figma_native_probe.request", side_effect=probe), patch.object(
                    flow_fetch, "_chunk_node_ids", side_effect=lambda ids: [[node] for node in ids]
                ):
                    _, documents, edges, _, _ = FigmaFlowFetcher(FakeApi()).fetch("FILE", "1:1", 2, warnings)
                self.assertEqual(projected, frontiers)
                self.assertEqual(calls, [["1:1"], ["2:1"], ["2:2"], ["3:2"], ["3:1"]])
                self.assertEqual(list(documents), ["1:1", "2:1", "2:2", "3:2", "3:1"])
                self.assertIn("4:1", [edge["toNodeId"] for edge in edges])
                self.assertEqual(warnings, [])


class FigmaFlowTreeProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = {
            "id": "1-1",
            "name": "홈 화면",
            "type": "FRAME",
            "transitionNodeID": "1:1",
            "reactions": [
                {
                    "actions": [
                        {"destinationId": "2-1"},
                        {"destinationId": "2:1"},
                        {"customDestinationNodeId": "I3-4;5-6"},
                        {"destinationId": "not-a-node"},
                    ]
                },
                {"action": {"nested": {"destinationNodeID": "2:2"}}},
            ],
            "children": [
                {
                    "id": "",
                    "name": "Unnamed Wrapper",
                    "transitionNodeID": "9:9",
                    "children": [
                        {
                            "id": "1:2",
                            "name": "CTA",
                            "reactions": [{"action": {"destinationId": "4-1"}}],
                        }
                    ],
                },
                "ignored-non-object",
                {
                    "id": "1:3",
                    "reactions": [{"action": {"destinationId": {"destinationId": "4:2"}}}],
                },
            ],
        }
        self.expected_edges = [
            {"fromNodeId": "1:1", "fromName": "홈 화면", "toNodeId": "2:1"},
            {"fromNodeId": "1:1", "fromName": "홈 화면", "toNodeId": "I3:4;5:6"},
            {"fromNodeId": "1:1", "fromName": "홈 화면", "toNodeId": "2:2"},
            {"fromNodeId": "1:2", "fromName": "CTA", "toNodeId": "4:1"},
            {"fromNodeId": "1:3", "fromName": "", "toNodeId": "4:2"},
        ]

    def test_python_reference_unicode_transition_ids_and_labels(self):
        from figma_summary import _flow_links

        root = {"id": "３-４", "name": "원본", "transitionNodeID": "I١-٢;５-6",
                "reactions": [{"destinationId": value} for value in ("I١:٢;５:6", "３:４", "²-3", "١-٢;")]}
        edges = flow_fetch._collect_flow_edges_python(root)
        self.assertEqual(edges, [{"fromNodeId": "３:４", "fromName": "원본", "toNodeId": "I١:٢;５:6"}])
        links, visible = _flow_links([root], edges, {"I١:٢;５:6": "화면"}, {"３:４"})
        self.assertEqual(links[0]["toName"], "화면")
        self.assertEqual(visible[0]["toName"], "화면")

    def test_python_reference_discovers_nested_transitions_and_preserves_order(self) -> None:
        with patch("figma_native_probe.request", return_value=None):
            edges = flow_fetch._collect_flow_edges(self.document)
        self.assertEqual(edges, self.expected_edges)

    def test_normal_fetcher_routes_tree_discovery_through_native_probe(self) -> None:
        native_edges = [{"fromNodeId": "1:1", "fromName": "Start", "toNodeId": "2:1"}]

        class FakeApi:
            def get_json(self, url: str) -> dict:
                ids = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ids"][0].split(",")
                if ids == ["1:1"]:
                    return {"nodes": {"1:1": {"document": self.document}}}
                return {
                    "nodes": {
                        "2:1": {"document": {"id": "2:1", "name": "Next", "type": "FRAME"}}
                    }
                }

            document = self.document

        tree_calls = []
        decision_calls = []

        def fake_launcher(args, *, input, env, **kwargs):
            operation = args[-1]
            if operation not in {"figma-flow-tree", "figma-flow-admission", "figma-flow-frontier"}:
                return subprocess.CompletedProcess(args, 125, b"", b"")
            self.assertEqual(args[-2], "--completion-probe")
            payload = json.loads(input)
            self.assertEqual(set(payload), {"text", "source_root", "python_profile"})
            self.assertEqual(payload["source_root"], str(TOOL_DIR.parents[1]))
            self.assertTrue(payload["python_profile"].startswith(sys.implementation.name + ":"))
            self.assertEqual(env["MORU_HOME"], payload["source_root"])
            self.assertNotIn("FIGMA_TOKEN", env)
            value = json.loads(payload["text"])
            if operation == "figma-flow-tree":
                tree_calls.append(value)
                edges = native_edges if value == self.document else []
                result = {"edges_json": json.dumps(edges)}
            else:
                decision_calls.append((operation, value))
                result = {"result_json": '["merge"]' if operation == "figma-flow-admission" else "[0]"}
            receipt = {"schema_version": 1, "result": result}
            return subprocess.CompletedProcess(args, 0, json.dumps(receipt).encode(), b"")

        warnings: list[str] = []
        # An inherited PYTHONPATH makes the isolated probe decline before launch.
        with patch.dict(os.environ, {"HOME": str(TOOL_DIR), "FIGMA_TOKEN": "fixture"}, clear=True), patch(
            "pathlib.Path.is_file", autospec=True,
            side_effect=lambda path: path.name == "moru-hook-native" or path.stat().st_size > 0,
        ), patch("subprocess.run", side_effect=fake_launcher), patch.object(
            flow_fetch,
            "_collect_flow_edges_python",
            side_effect=AssertionError("unexpected Python fallback"),
        ):
            _, documents, edges, _, _ = FigmaFlowFetcher(FakeApi()).fetch(
                "FILE",
                "1:1",
                max_flow_depth=1,
                warnings=warnings,
            )

        self.assertEqual(warnings, [])
        self.assertEqual(set(documents), {"1:1", "2:1"})
        self.assertEqual(edges, native_edges)
        self.assertEqual(tree_calls, [
            self.document, {"id": "2:1", "name": "Next", "type": "FRAME"},
        ])
        self.assertEqual(decision_calls, [
            ("figma-flow-admission", [False, "", True, [True]]),
            ("figma-flow-frontier", [["2:1"], ["1:1"]]),
            ("figma-flow-admission", [False, "", True, [True]]),
        ])

    def test_native_receipt_validation_and_python_fallbacks(self) -> None:
        for bad_receipt in (
            None,
            {"edges_json": "not-json"},
            {"edges_json": "{}"},
            {"edges_json": '[{"fromNodeId": "1:1", "toNodeId": "2:1"}]'},
            {"edges_json": '[{"fromNodeId": "1:1", "fromName": 123, "toNodeId": "2:1"}]'},
            {"edges_json": '[{"fromNodeId": "", "fromName": "A", "toNodeId": "2:1"}]'},
            {"edges_json": '[{"fromNodeId": "1:1", "fromName": "A", "toNodeId": "1:1"}]'},
            {"edges_json": json.dumps(self.expected_edges), "extra": 1},
        ):
            with self.subTest(bad_receipt=bad_receipt), patch(
                "figma_native_probe.request", return_value=bad_receipt
            ):
                edges = flow_fetch._collect_flow_edges(self.document)
                self.assertEqual(edges, self.expected_edges)

        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            edges = flow_fetch._collect_flow_edges(self.document)
        self.assertEqual(edges, self.expected_edges)


if __name__ == "__main__":
    unittest.main()
