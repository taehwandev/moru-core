"""Exercise ordered source probes through the project-memory recall CLI."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import agent_project_memory as memory
from support.native_memory import NativeMemory
from support.native_probe_transport import NativeProbe


class RecallSourceBatchTests(unittest.TestCase):
    def setUp(self):
        self.a = {"path": "a", "blob": "a" * 40}
        self.b = {"path": "b", "blob": "b" * 64}
        self.groups = [[self.a], [self.b, self.a]]
        self.hashes = {"a": self.a["blob"], "b": ""}
        self.unchanged = {"source_status": "unchanged"}
        self.warning = {"source_status": "unavailable", "unverified_sources": ["b"],
                        "warning": "Source evidence unavailable — verify before use"}

    def run_cli(self, reply, *, admitted=True):
        rows = [[{"id": str(i), "source_files": files}, {"previously": "prior"}]
                for i, files in enumerate(self.groups)]
        self.calls = []
        self.reads = []

        def request(protocol, operation, payload):
            self.assertEqual("--memory-probe", protocol)
            if operation == "store-recall":
                return {"items": rows}
            self.assertEqual("source-status", operation)
            self.calls.append(payload)
            if "sizes" in payload:
                return reply(payload) if callable(reply) else reply
            return None

        def read(project, path):
            self.reads.append(path)
            return self.hashes[path]

        with patch.object(memory, "store_dir", return_value=Path("/unused")), \
             patch.object(NativeMemory, "_source_profile", return_value=admitted), \
             patch.object(NativeProbe, "request", side_effect=request), \
             patch.object(memory, "_source_blob", side_effect=read), redirect_stdout(StringIO()) as output:
            self.assertEqual(0, memory._main(["--project", ".", "recall"]))
            return json.loads(output.getvalue())

    def test_invalid_history_cannot_override_recalled_record_or_evidence(self):
        from types import SimpleNamespace
        args = SimpleNamespace(scope="task", request="", target_summary="", target_path=[])
        original = {"id": "original", "body": "current"}
        for extra in ({"id": "other"}, {"body": "old"}, {"source_files": []},
                      {"previously": "prior", "source_status": "unchanged"},
                      {"previously": None}, {"previously": "한" * 161}):
            with self.subTest(extra=extra), patch.object(memory, "scan_records", return_value=([original],)), \
                 patch.object(memory, "_recall", return_value=[original]) as fallback, \
                 patch("support.native_memory.store_profile", return_value={"items": [[original, extra]]}):
                self.assertEqual([original], memory._cli_recall(Path("."), args))
                fallback.assert_called_once()

    def test_one_transport_for_overlapping_records_and_shared_hash(self):
        expected = self.run_cli(None, admitted=False)
        self.assertEqual(["a", "b"], self.reads)
        self.assertEqual([], self.calls)
        self.assertEqual(expected, self.run_cli({"blobs": self.hashes, "result": [self.unchanged, self.warning]}))
        self.assertEqual([], self.reads)
        packet, = self.calls
        self.assertEqual([1, 2], packet["sizes"])
        self.assertEqual([self.a, self.b, self.a], packet["files"])
        self.assertEqual({}, packet["blobs"])
        self.assertNotIn("prior", str(packet))

    def test_plain_rows_keep_their_position_without_entering_source_packets(self):
        self.groups = [[], [self.a], [], [self.b, self.a]]
        expected = self.run_cli(None, admitted=False)
        result = self.run_cli({"blobs":self.hashes, "result":[self.unchanged, self.warning]})
        self.assertEqual(result, expected)
        self.assertEqual([None,"unchanged",None,"unavailable"], [row.get("source_status") for row in result])
        self.assertEqual([[1,2]], [packet["sizes"] for packet in self.calls])
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli({"blobs":self.hashes, "result":[self.warning]}))
        self.assertEqual(["a","b"], self.reads)
        self.groups = [[], [self.a], [], [self.a]]
        self.run_cli(None)
        self.assertFalse(any("sizes" in packet for packet in self.calls))

    def test_decline_and_malformed_replies_retain_reference_path(self):
        expected = self.run_cli(None, admitted=False)
        for bad in (None, {}, {"blobs": self.hashes, "result": [self.unchanged]},
                    {"blobs": {"b": "", "a": self.a["blob"]}, "result": None},
                    {"blobs": self.hashes, "result": [self.warning, self.unchanged]},
                    {"blobs": self.hashes, "result": None},
                    {"blobs": self.hashes, "result": self.unchanged},
                    {"blobs": {"a": "incorrect"}, "result": None}):
            with self.subTest(reply=bad):
                self.assertEqual(expected, self.run_cli(bad))
                self.assertEqual(["a", "b"], self.reads)
                self.assertEqual([1, 2], self.calls[0]["sizes"])

    def test_inconsistent_evidence_does_not_enter_cache(self):
        expected = self.run_cli(None, admitted=False)
        for status in (self.unchanged, dict(self.warning, unverified_sources=["a"]),
                       {"source_status": "changed", "unverified_sources": ["b"],
                        "warning": "Source evidence changed — verify before use"}):
            reply = {"blobs": self.hashes, "result": [self.unchanged, status]}
            self.assertEqual(expected, self.run_cli(reply))
            self.assertEqual(["a", "b"], self.reads)

    def test_partial_decline_reuses_prefix_and_decode_error_is_not_replayed(self):
        expected = self.run_cli(None, admitted=False)
        self.assertEqual(expected, self.run_cli({"blobs": {"a": self.a["blob"]}, "result": None}))
        self.assertEqual(["b"], self.reads)
        with self.assertRaisesRegex(SystemExit, "2"), patch("sys.stderr", new_callable=StringIO) as error:
            self.run_cli({"blobs": {"a": self.a["blob"]}, "decode_error": [255]})
        self.assertIn("utf-8", error.getvalue())
        self.assertEqual([], self.reads)
        self.assertEqual(1, len(self.calls))

    def test_cache_only_and_unsourced_rows_do_not_trigger_batch(self):
        self.groups = [[], [self.a], [self.a], []]
        output = self.run_cli(None)
        self.assertEqual(["a"], self.reads)
        self.assertEqual(1, len(self.calls))
        self.assertNotIn("sizes", self.calls[0])
        self.assertNotIn("source_status", output[0])
        self.assertEqual("unchanged", output[2]["source_status"])

    def test_repeated_source_between_fresh_rows_keeps_its_own_warning(self):
        self.groups = [[self.a], [dict(self.a, blob="c" * 40)], [self.b]]
        expected = self.run_cli(None, admitted=False)
        packet = {"blobs": self.hashes, "result": [
            self.unchanged, {"source_status": "changed", "unverified_sources": ["a"],
                             "warning": "Source evidence changed — verify before use"}, self.warning]}
        self.assertEqual(expected, self.run_cli(packet))
        self.assertEqual([[1, 1, 1]], [p["sizes"] for p in self.calls])
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli({"blobs": {"a": self.a["blob"]}, "result": None}))
        self.assertEqual(["b"], self.reads)

    def test_large_selection_batches_at_most_four_fresh_paths(self):
        self.hashes = {c: c * 40 for c in "abcdef"}
        self.groups = [[{"path": c, "blob": c * 40} for c in row]
                       for row in ("a", "b", "c", "d", "ea", "f")]
        expected = self.run_cli(None, admitted=False)

        def respond(payload):
            added = {f["path"]: f["blob"] for f in payload["files"] if f["path"] not in payload["blobs"]}
            return {"blobs": added, "result": [self.unchanged] * len(payload["sizes"])}

        self.assertEqual(expected, self.run_cli(respond))
        self.assertEqual([[1] * 4, [2, 1]], [p["sizes"] for p in self.calls])
        self.assertEqual({"a": self.hashes["a"]}, self.calls[1]["blobs"])
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli(None))
        self.assertEqual(1, sum("sizes" in p for p in self.calls))
        self.assertEqual(list("abcdef"), self.reads)

    def test_custom_status_owner_retains_control(self):
        with patch.object(memory, "_source_status", return_value={"flag": "custom"}) as custom:
            rows = self.run_cli(None)
        self.assertEqual(["custom", "custom"], [row["flag"] for row in rows])
        self.assertEqual(2, custom.call_count)
        self.assertEqual([], self.calls)
