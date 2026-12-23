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
