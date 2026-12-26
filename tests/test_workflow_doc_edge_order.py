"""General graph ordering must preserve first discovery under caps and ties."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_doc_graph as graph


class EdgeOrderTests(unittest.TestCase):
    edges = [
        dict(weight=-1, relation="a", target="low"),
        dict(weight=2, relation="b", target="other"),
        dict(weight=2, relation="a", target="é"),
        dict(weight=2, relation="a", target="z", reason="first"),
        dict(weight=2, relation="a", target="z", reason="second"),
    ]
    order = [3, 4, 2, 1, 0]

    def test_isolated_transport_and_stable_order(self):
        output = json.dumps({"schema_version": 1, "result": {"order": self.order}}).encode()
        with patch.dict(os.environ, {"AMBIENT_CANARY": "test"}, clear=True), patch.object(
            graph.NativeProbe, "available", return_value=True
        ), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, b"")) as run, patch.object(
            graph, "sorted", create=True, side_effect=AssertionError("unexpected fallback")
        ):
            result = graph._ordered_edges(self.edges)
        self.assertEqual(result, [self.edges[i] for i in self.order])
        self.assertNotIn("AMBIENT_CANARY", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.args[0][-2:], ["--completion-probe", "workflow-doc-edge-order"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]),
                         {"edges": [[e["weight"], e["relation"], e["target"]] for e in self.edges]})

    def test_decline_and_wrong_order_cannot_change_truncated_matches(self):
        for reply in (None, {}, {"order": self.order}, {"order": [4, 3, 2, 1, 0]},
                      {"order": [0, 1, 2, 3, 4]}, {"order": [3, 3, 2, 1, 0]}):
            with self.subTest(reply=reply), patch.object(graph, "build_doc_graph", return_value={
                "seed": self.edges
            }), patch.object(graph, "_seed_docs", return_value=["seed"]), patch.object(
                graph.NativeProbe, "request", return_value=reply
            ):
                matches = graph.expand_doc_matches(Path("."), ["seed"], max_docs=2, relation_prefixes=("a",))
                self.assertEqual([m["path"] for m in matches], ["z", "é"])
                self.assertEqual(matches[0]["reason"], "first")

    def test_rejects_malformed_or_incomplete_permutations(self):
        for reply in ([], {"order": self.order, "extra": True}, {"order": None},
                      *({"order": self.order[:-1] + tail} for tail in ([], [False], [0.0], [-1], [5], [0, 1]))):
            with self.subTest(reply=reply), patch.object(graph.NativeProbe, "request", return_value=reply), patch.object(
                graph, "sorted", create=True, wraps=sorted
            ) as fallback:
                self.assertEqual(graph._ordered_edges(self.edges), [self.edges[i] for i in self.order])
                fallback.assert_called_once()

    def test_absence_and_unsupported_batches(self):
        with patch.object(graph.NativeProbe, "available", return_value=False), patch("subprocess.run") as run:
            self.assertEqual(graph._ordered_edges(self.edges), [self.edges[i] for i in self.order])
            run.assert_not_called()
        with patch.object(graph.NativeProbe, "request") as probe:
            for edges in ([], self.edges[:1], self.edges[3:], self.edges * 410,
                          [self.edges[0], dict(self.edges[1], weight=1 << 64)]):
                self.assertEqual(graph._ordered_edges(edges), sorted(edges, key=graph._edge_sort_key))
            probe.assert_not_called()
