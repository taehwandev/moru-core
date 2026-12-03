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

        def fake_launcher(args, *, input, env, **kwargs):
            if args[-1] != "figma-flow-tree":
                return subprocess.CompletedProcess(args, 125, b"", b"")
            self.assertEqual(args[-2], "--completion-probe")
            payload = json.loads(input)
            self.assertEqual(set(payload), {"text", "source_root", "python_profile"})
            self.assertEqual(payload["source_root"], str(TOOL_DIR.parents[1]))
            self.assertTrue(payload["python_profile"].startswith(sys.implementation.name + ":"))
            self.assertEqual(env["MORU_HOME"], payload["source_root"])
            self.assertNotIn("FIGMA_TOKEN", env)
            document = json.loads(payload["text"])
            tree_calls.append(document)
            edges = native_edges if document == self.document else []
            receipt = {"schema_version": 1, "result": {"edges_json": json.dumps(edges)}}
            return subprocess.CompletedProcess(args, 0, json.dumps(receipt).encode(), b"")

        warnings: list[str] = []
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "", "FIGMA_TOKEN": "fixture"}), patch(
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
