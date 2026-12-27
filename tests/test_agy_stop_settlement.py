"""AGY Stop must observe cancellation and re-read the transcript at release."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agy_hook_adapter as adapter
import agy_hook_state as state


class StopSettlement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "synthetic.jsonl"
        self.payload = {"transcriptPath": str(self.path)}
        self.log = dict(type="GENERIC", status="DONE", content="sample " * 4096)
        self.active = dict(type="GENERIC", status="RUNNING",
                           content="Tool is running as a background task with task id: sample/task-1")

    def write(self, *steps):
        self.path.write_text("".join(json.dumps(dict(step, step_index=i)) + "\n"
                                     for i, step in enumerate(steps)))

    def test_idle_output_needs_no_settlement_search(self):
        self.write(self.log, dict(type="SYSTEM_MESSAGE", content="ordinary"), self.log)
        with patch.object(state, "_BG_TASK_KILLED_RE") as killed, \
                patch.object(state, "_settle_system_messages") as settle:
            self.assertFalse(state.has_inflight_background_task(self.payload))
            killed.finditer.assert_not_called()
            settle.assert_not_called()

    def test_active_tasks_still_require_exact_settlement(self):
        cancel = 'Task "sample/task-1" canceled.'
        done = 'Task id "sample/task-1" finished with result: ok'
        for kind, text, pending in (
                ("GENERIC", "log\n" + cancel, False),
                ("GENERIC", cancel.replace("canceled", "cancelled"), False),
                ("GENERIC", "quoted " + cancel, True),
                ("GENERIC", cancel.replace("task-1", "task-2"), True),
                ("GENERIC", "<SYSTEM_MESSAGE>" + done, False),
                ("SYSTEM_MESSAGE", done, False)):
            with self.subTest(kind=kind, text=text):
                self.write(self.log, self.active, self.log, dict(type=kind, content=text))
                self.assertEqual(pending, state.has_inflight_background_task(self.payload))

    def test_release_observes_task_started_during_the_gate(self):
        self.write(self.log)
        with patch.object(adapter, "_final_stop", side_effect=lambda _: self.write(self.active) or {}), \
                patch.object(adapter, "release_process_session") as release:
            self.assertEqual({}, adapter.stop(self.payload))
            release.assert_not_called()
