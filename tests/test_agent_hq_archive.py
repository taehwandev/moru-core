import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_hq_archive import HQArchive, _verified_closure
from unittest.mock import patch
import agent_sub_run
import agent_hq_archive


class HQArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.hq = Path(temp.name) / ".moru" / "hq"
        self.archive = HQArchive(self.hq, now=datetime(2026, 12, 19, tzinfo=timezone.utc))

    def write(self, path, value):
        file = self.hq / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(value))

    def run_record(self, run_id, state, **fields):
        self.write(f"runs/{run_id}/status.json", {
            "runId": run_id, "state": state, "finishedAt": "2026-12-01T00:00:00Z", **fields,
        })

    def test_large_chain_uses_only_verified_removals(self):
        eligible = {str(i) for i in range(128)} | {"x", "y"}
        links = [(str(i), str(i + 1)) for i in range(128)] + [("x", "y"), ("y", "x"), ("1", "1")]
        trace = list(reversed(range(128)))
        with patch("support.native_probe_transport.NativeProbe.request", return_value={"edges": trace}) as probe:
            self.assertEqual(_verified_closure(eligible, links), {"x", "y"})
            self.assertEqual(probe.call_args.args[1], "hq-archive-closure")
            self.assertTrue(all(type(v) is int for pair in probe.call_args.args[2]["links"] for v in pair))
        for bad in (None, {}, {"edges": trace[:-1]}, {"edges": [128]}, {"edges": [127, 127]},
                    {"edges": [-1]}, {"edges": [True]}, {"edges": trace + [128]}):
            with patch("support.native_probe_transport.NativeProbe.request", return_value=bad):
                self.assertIsNone(_verified_closure(eligible, links))
        self.assertEqual(len(eligible), 130)

    def test_sparse_graph_preserves_isolates_cycles_and_original_edge_positions(self):
        retained = {f"isolated-{i}" for i in range(16385)} | {"solo", "x", "y"}
        eligible = retained | {"a", "b", "c"}
        links = [("solo", "solo"), ("a", "b"), ("missing", "open"), ("b", "c"),
                 ("b", "b"), ("missing", "c"), ("x", "y"), ("y", "x")]
        links.extend([("missing", "open")] * 120)
        with patch("support.native_probe_transport.NativeProbe.request", return_value={"edges": [5, 3, 1]}) as probe:
            self.assertEqual(retained, _verified_closure(eligible, links))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertEqual(5, payload["count"])
            self.assertEqual(len(links), len(payload["links"]))
            self.assertEqual([5, 5], payload["links"][0])
            self.assertEqual([5, 5], payload["links"][2])
            self.assertTrue(all(type(v) is int for pair in payload["links"] for v in pair))
            for edges in ([5, 3], [2, 1, 0], [5, 4, 3, 1], [5, 3, 1, 6], [5, 3, True], [128]):
                with self.subTest(edges=edges):
                    probe.return_value = {"edges": edges}
                    self.assertIsNone(_verified_closure(eligible, links))
        self.assertEqual(retained | {"a", "b", "c"}, eligible)

    def test_sparse_projection_keeps_connected_and_original_link_limits(self):
        eligible = {str(i) for i in range(16385)}
        linked = [(str(i), "open") for i in range(16384)]
        at_limit = linked + [("open", "missing")] * 16384
        with patch("support.native_probe_transport.NativeProbe.request") as probe:
            for links in (linked[:127], linked + [("16384", "open")], at_limit + [("0", "0")]):
                self.assertIsNone(_verified_closure(eligible, links))
            self.assertEqual(eligible, _verified_closure(eligible, [("0", "1")] * 128))
            probe.assert_not_called()
            probe.return_value = {"edges": list(range(16384))}
            self.assertEqual({"16384"}, _verified_closure(eligible, at_limit))
            probe.assert_called_once()

    def test_sparse_chain_keeps_python_protection_on_decline_or_bad_witness(self):
        def done(key, **extra):
            return {"runId": key, "state": "done", "finishedAt": "2026-12-01T00:00:00Z", **extra}

        runs = {f"r{i}": done(f"r{i}", continuedBy=f"r{i + 1}") for i in range(128)}
        isolated = {f"solo-{i}" for i in range(16385)}
        runs.update({key: done(key) for key in isolated})
        for reply in (None, {"edges": [125]}, OSError("transport unavailable"), {"edges": list(range(125, -1, -1))}):
            with (self.subTest(reply=reply), patch("agent_hq_archive._records", return_value=(runs, {}, {}, {})),
                  patch("support.native_probe_transport.NativeProbe.request", side_effect=[reply]) as probe):
                closed, *_ = agent_hq_archive._closed_groups(self.archive)
                self.assertEqual(isolated, closed)
                probe.assert_called_once()
                self.assertEqual(126, probe.call_args.args[2]["count"])

    def test_preview_protects_full_chain_when_native_reply_is_incomplete(self):
        for i in range(128):
            self.run_record(f"r{i}", "done", continuedBy=f"r{i + 1}")
        self.run_record("independent", "done")
        runs, *rest = agent_hq_archive._records(self.archive)
        ordered = {f"r{i}": runs[f"r{i}"] for i in range(128)}
        ordered["independent"] = runs["independent"]
        with patch("agent_hq_archive._records", return_value=(ordered, *rest)), \
             patch("support.native_probe_transport.NativeProbe.request", return_value={"edges": []}) as probe:
            plan = self.archive.preview()
        probe.assert_called_once()
        self.assertEqual([entry["source"] for entry in plan], ["runs/independent"])

    def test_shallow_mixed_graph_skips_native_transport(self):
        for i in range(128):
            self.run_record(f"r{i}", "done", continuedBy="missing")
        with patch("support.native_probe_transport.NativeProbe.request") as probe:
            self.assertEqual(self.archive.preview(), [])
        probe.assert_not_called()

    def test_archive_and_restore_closed_request_with_run(self):
        self.write("lead-inbox/leadreq-a.json", {"id": "leadreq-a", "title": "Closed", "source": "direct"})
        self.write("lead-inbox/leadreq-a.done.json", {
            "id": "leadreq-a", "state": "done", "doneAt": "2026-12-01T00:00:00Z",
        })
        self.run_record("hqrun-a", "done", inboxId="leadreq-a", sessionClosed=True)
        self.write("sub-requests/subreq-a.processed.json", {
            "reqId": "subreq-a", "runId": "hqrun-a", "inboxId": "leadreq-a",
        })
        preview = self.archive.preview()
        self.assertEqual(4, len(preview))
        self.assertFalse((self.hq / "archive").exists())
        self.archive.apply(preview)
        self.assertFalse((self.hq / "runs/hqrun-a").exists())
        self.assertEqual("done", json.loads(self.archive.resolve("runs/hqrun-a/status.json").read_text())["state"])
        project = self.hq.parent.parent
        self.assertEqual("done", agent_sub_run.run_status(project, "hqrun-a")["state"])
        self.assertEqual("done", agent_sub_run.request_status(project, "subreq-a")["state"])
        self.archive.restore()
        self.assertTrue((self.hq / "runs/hqrun-a/status.json").exists())
        self.assertTrue((self.hq / "lead-inbox/leadreq-a.done.json").exists())

    def test_protect_open_request_and_active_continuation(self):
        self.write("lead-inbox/leadreq-a.json", {"id": "leadreq-a"})
        self.run_record("hqrun-a", "done", inboxId="leadreq-a", sessionClosed=True, continuedBy="hqrun-b")
        self.run_record("hqrun-b", "running", previousRunId="hqrun-a")
        self.assertEqual([], self.archive.preview())

    def test_retry_after_index_was_written_before_move(self):
        self.run_record("hqrun-a", "done")
        plan = self.archive.preview()
        self.archive._write_index(plan)
        self.archive.apply(plan)
        self.assertEqual(plan, self.archive._index())
        self.archive.restore()
        self.assertEqual(plan, self.archive.preview())

    def test_closed_request_with_unreported_leader_result_is_protected(self):
        self.write("lead-inbox/leadreq-a.json", {"id": "leadreq-a"})
        self.write("lead-inbox/.leadreq-a.hq.json", {"id": "leadreq-a"})
        self.write("lead-inbox/leadreq-a.done.json", {
            "id": "leadreq-a", "state": "done", "doneAt": "2026-12-01T00:00:00Z",
        })
        self.run_record("hqrun-a", "done", inboxId="leadreq-a", sessionClosed=True)
        self.assertEqual([], self.archive.preview())
