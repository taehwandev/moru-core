"""A run Moru Control closed out as replaced or resolved reads as ended."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_sub_run as sub  # noqa: E402
from agent_raw_agents_grant import _hq_run_still_active  # noqa: E402
from support import bg_worker  # noqa: E402


class SupersededRunTests(unittest.TestCase):
    def test_wait_ends_on_a_superseded_run_and_it_takes_a_followup(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp).resolve()
            folder = project / ".moru" / "hq" / "runs" / "hqrun-a"
            folder.mkdir(parents=True)
            (folder / "status.json").write_text(json.dumps(
                {"runId": "hqrun-a", "state": "superseded", "origin": "lead_sub", "sessionId": "s-1"}))
            requests = project / ".moru" / "hq" / "sub-requests"
            requests.mkdir()
            (requests / "subreq-a.processed.json").write_text(json.dumps(
                {"reqId": "subreq-a", "runId": "hqrun-a", "runtime": "claude", "isolation": "readonly"}))

            result = sub.wait_run(project, "hqrun-a", timeout=0)

            self.assertEqual(("superseded", None), (result["state"], result.get("timedOut")))
            again = sub.request_followup(project, "hqrun-a", "continue", wait_seconds=0)
            self.assertEqual("hqrun-a", again["previousRunId"])

    def test_superseded_run_cannot_keep_a_raw_agents_grant(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp).resolve()
            folder = project / ".moru" / "hq" / "runs" / "hqrun-a"
            folder.mkdir(parents=True)
            status = folder / "status.json"
            status.write_text(json.dumps({"state": "running"}))
            self.assertTrue(_hq_run_still_active(project, "hqrun-a", project, "core-run"))

            status.write_text(json.dumps({"state": "superseded"}))
            self.assertFalse(_hq_run_still_active(project, "hqrun-a", project, "core-run"))

    def test_background_wait_reports_supersession_without_polling(self):
        with patch.object(bg_worker, "status", return_value={"state": "superseded"}):
            with self.assertRaisesRegex(ValueError, "^Background worker superseded$"):
                bg_worker.wait("hqrun-a", timeout=1, clock=lambda: 0, sleep=self.fail)


if __name__ == "__main__":
    unittest.main()
