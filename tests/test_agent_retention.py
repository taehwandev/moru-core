from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_retention import _plan_prune, _plan_prune_reference, _preview_counts, prune_runtime_state
from agent_run_registry import register_run, transition_run
from native_pretool_support import environment, prepare
from support.native_probe_transport import NativeProbe, _process_environment


class RetentionPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Path("synthetic")
        old = "2000-01-01T00:00:00+00:00"
        recent = "2099-01-01T00:00:00+00:00"
        self.rows = [
            {"runs": [
                {"state": "completed", "run_id": "held", "updated_at": old, "owner": {"pid": 4}},
                {"state": "failed", "run_id": "expired", "queued_at": old},
                {"state": "failed", "run_id": "resumable", "updated_at": old},
            ]},
            {"tasks": [{"state": "failed", "queued_at": old}, {"state": "running"}]},
            {"events": [{"created_at": recent, "details": "private"}, {"created_at": recent}, None]},
        ]
        self.counts = {"runs": 1, "tasks": 1, "events": 2}

    def preview(self, reply, *, available=True):
        with patch("agent_retention.read_json_object", side_effect=self.rows) as read, \
             patch("agent_retention.project_state_lock", side_effect=AssertionError("locked")), \
             patch("agent_retention.state_lock", side_effect=AssertionError("locked")), \
             patch("agent_retention.atomic_write_json", side_effect=AssertionError("wrote")), \
             patch.object(NativeProbe, "available", return_value=available), \
             patch.object(NativeProbe, "request", return_value=reply) as request:
            result = prune_runtime_state(
                self.project, apply=False, max_records=1,
                assume_settled=["held", "expired"], protected_runs=["held"],
            )
        self.assertEqual(3, read.call_count)
        return result, request

    def test_one_counts_request_for_three_histories(self) -> None:
        with patch("agent_retention._plan_prune_reference", side_effect=AssertionError("fallback")):
            result, request = self.preview(self.counts)
        self.assertEqual(self.counts, result)
        request.assert_called_once()
        protocol, operation, payload = request.call_args.args
        self.assertEqual(("--completion-probe", "maintenance-retention-counts"), (protocol, operation))
        self.assertEqual(["expired", "held"], payload["settled"])
        self.assertEqual(["held"], payload["held"])
        self.assertEqual(1, payload["limit"])
        self.assertNotIn("failed", payload["run_terminal"])
        self.assertIn("failed", payload["terminal"])
        self.assertNotIn("owner", payload["runs"][0])
        self.assertNotIn("details", payload["events"][0])
        self.assertEqual(self.rows[1]["tasks"], payload["tasks"])
        self.assertIsNone(payload["events"][-1])
        self.assertIsNotNone(datetime.fromisoformat(payload["cutoff"]).tzinfo)
        with patch.dict(os.environ, {"PRIVATE_SENTINEL": "hidden"}, clear=True):
            self.assertNotIn("PRIVATE_SENTINEL", _process_environment(protocol, operation))

    def test_malformed_counts_fall_back_to_same_observations(self) -> None:
        for reply in (None, [], {"runs": 0}, dict(self.counts, extra=0),
                      dict(self.counts, runs=True), dict(self.counts, events=-1),
                      dict(self.counts, tasks=3), dict(self.counts, tasks=1.0)):
            with self.subTest(reply=reply):
                result, request = self.preview(reply)
                self.assertEqual(self.counts, result)
                request.assert_called_once()

    def test_no_probe_for_python_or_empty_histories(self) -> None:
        result, request = self.preview(None, available=False)
        self.assertEqual(self.counts, result)
        request.assert_not_called()
        self.rows = [{"runs": None}, {}, {"events": "invalid"}]
        result, request = self.preview(None)
        self.assertEqual({"runs": 0, "tasks": 0, "events": 0}, result)
        request.assert_not_called()

    def test_large_or_non_scalar_histories_stay_in_python(self) -> None:
        self.rows[2] = {"events": [{"created_at": {"nested": "invalid"}}]}
        result, request = self.preview(None)
        self.assertEqual(dict(self.counts, events=0), result)
        request.assert_not_called()
        self.rows[2] = {"events": [None] * 16_385}
        result, request = self.preview(None)
        self.assertEqual(dict(self.counts, events=16_385), result)
        request.assert_not_called()

    def test_apply_keeps_locked_per_file_planning(self) -> None:
        with patch("agent_retention.read_json_object", side_effect=self.rows), \
             patch("agent_retention.project_state_lock") as project_lock, \
             patch("agent_retention.state_lock") as file_lock, \
             patch("agent_retention.atomic_write_json") as write, \
             patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value={"keep": [0]}) as request:
            result = prune_runtime_state(self.project, apply=True, max_records=1)
        project_lock.assert_called_once()
        self.assertEqual(3, file_lock.call_count)
        self.assertEqual(3, write.call_count)
        self.assertEqual(["maintenance-retention"] * 3,
                         [call.args[1] for call in request.call_args_list])
        self.assertEqual({"runs": 2, "tasks": 1, "events": 2}, result)

    def test_apply_projects_large_records_and_writes_only_original_kept_rows(self) -> None:
        held = self.rows[0]["runs"][0]
        held["owner"]["notes"] = "x" * (1024 * 1024)
        task = self.rows[1]["tasks"][1]
        task["command"] = "private"
        event = self.rows[2]["events"][0]
        self.rows[2]["events"] = [event, None]
        replies = [{"unchanged": 3}, {"keep": [1]}, {"keep": [0]}]
        with patch("agent_retention.read_json_object", side_effect=self.rows), \
             patch("agent_retention.project_state_lock"), patch("agent_retention.state_lock"), \
             patch("agent_retention.atomic_write_json") as write, \
             patch("agent_retention._plan_prune_reference", side_effect=AssertionError("fallback")), \
             patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", side_effect=replies) as request:
            result = prune_runtime_state(self.project, apply=True, max_records=1, protected_runs=["held"])
        self.assertEqual({"runs": 0, "tasks": 1, "events": 1}, result)
        runs, tasks, events = [call.args[2] for call in request.call_args_list]
        self.assertTrue(all(payload["compact"] is True for payload in (runs, tasks, events)))
        self.assertLess(len(json.dumps(runs)), 1024)
        self.assertNotIn("owner", runs["records"][0])
        self.assertEqual(["held"], runs["held"])
        self.assertEqual({"state": "running"}, tasks["records"][1])
        self.assertEqual([{"created_at": event["created_at"]}, None], events["records"])
        self.assertEqual(2, write.call_count)
        self.assertIs(task, write.call_args_list[0].args[1]["tasks"][0])
        self.assertIs(event, write.call_args_list[1].args[1]["events"][0])
        self.assertEqual("private", event["details"])

    def test_apply_unchanged_requires_exact_integer_count_and_eligible_shape(self) -> None:
        cutoff = datetime.now(timezone.utc)
        old = {"created_at": "2000-01-01T00:00:00+00:00"}
        for records, reply in (
            ([old], {"unchanged": True}), ([old], {"unchanged": 1.0}), ([old], {"unchanged": 0}),
            ([old], {"unchanged": 2}), ([old], {"unchanged": 1, "keep": [0]}), ([old], None),
            ([old], ["unchanged"]), ([None], {"unchanged": 1}), ([old, old], {"unchanged": 2}),
        ):
            with self.subTest(reply=reply, records=records), \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply), \
                    patch("agent_retention._plan_prune_reference", wraps=_plan_prune_reference) as fallback:
                result = _plan_prune({"events": records}, "events", cutoff, 1, set(), frozenset(), frozenset())
                self.assertEqual((len(records), []), result)
                fallback.assert_called_once()

    def test_apply_unsupported_fields_and_oversized_rows_stay_in_python(self) -> None:
        for records in ([{"created_at": {"value": "not a timestamp"}}], [None] * 16_385):
            args = (datetime.now(timezone.utc) - timedelta(days=1), 1, set(), frozenset(), frozenset())
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request") as request:
                self.assertEqual(_plan_prune_reference(records, "events", *args),
                                 _plan_prune({"events": records}, "events", *args))
                request.assert_not_called()


class AgentRetentionTests(unittest.TestCase):
    def test_prunes_old_terminal_records_and_keeps_active_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            evidence = project / "preflight.json"
            run = register_run(project, evidence, {"command": "task"}, {})
            transition_run(project, evidence, "completed")
            registry = project / ".moru" / "run-registry.json"
            payload = json.loads(registry.read_text())
            payload["runs"][0]["updated_at"] = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
            registry.write_text(json.dumps(payload), encoding="utf-8")
            active = register_run(project, project / "new-preflight.json", {"command": "task"}, {})

            removed = prune_runtime_state(project, retention_seconds=60)
            remaining = json.loads(registry.read_text())["runs"]
            self.assertEqual(1, removed["runs"])
            self.assertEqual([active["run_id"]], [item["run_id"] for item in remaining])

    def test_max_records_never_discards_active_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            runs = [register_run(project, project / f"preflight-{index}.json", {"command": "task"}, {}) for index in range(3)]

            removed = prune_runtime_state(project, retention_seconds=60, max_records=1)
            registry = project / ".moru" / "run-registry.json"
            remaining = json.loads(registry.read_text())["runs"]
            self.assertEqual(0, removed["runs"])
            self.assertEqual({run["run_id"] for run in runs}, {item["run_id"] for item in remaining})


    def test_native_retention_plan_preserves_protected_records_and_append_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            cutoff = datetime.fromisoformat("2026-01-01T00:00:00.123456+00:00")
            before = "2026-01-01T01:00:00.123455+01:00"
            equal = "2026-01-01T01:00:00.123456+01:00"
            later = "2026-02-01T00:00:00"
            active = {"run_id": "active", "state": "running"}
            held = {"run_id": "held", "state": "completed", "updated_at": before}
            terminal = frozenset({"completed"})
            cases = {
                "runs": (
                    [active, held, {"run_id": "old", "state": "completed", "updated_at": before},
                     {"run_id": "newer-time", "state": "completed", "updated_at": later},
                     None, {"run_id": "virtually-settled", "state": "failed", "queued_at": equal}],
                    [0, 1, 5],
                ),
                "tasks": (
                    [{"state": "running"}, {"state": "completed", "queued_at": before},
                     {"state": "completed", "queued_at": equal}],
                    [0, 2],
                ),
                "events": (
                    [{"created_at": later}, {"created_at": before}, {"created_at": equal}],
                    [2],
                ),
            }
            for key, (records, indexes) in cases.items():
                with self.subTest(key=key):
                    args = ({key: records}, key, cutoff, 1, terminal,
                            frozenset({"held", "virtually-settled"}), frozenset({"held"}))
                    with patch.dict(os.environ, {**environment(base), "MORU_LAUNCHER_BACKEND": "python"},
                                    clear=True):
                        reference = _plan_prune(*args)
                    with patch.dict(os.environ, environment(base), clear=True), patch(
                        "agent_retention._plan_prune_reference",
                        side_effect=AssertionError("native retention declined"),
                    ):
                        native = _plan_prune(*args)
                    self.assertEqual((len(records) - len(indexes), [records[i] for i in indexes]), native)
                    self.assertEqual(reference, native)
                    for kept, index in zip(native[1], indexes):
                        self.assertIs(kept, records[index])
            histories = {key: rows for key, (rows, _) in cases.items()}
            expected = {key: len(rows) - len(kept) for key, (rows, kept) in cases.items()}
            with patch.dict(os.environ, environment(base), clear=True):
                preview = _preview_counts(
                    histories, cutoff, 1, frozenset({"held", "virtually-settled"}), frozenset({"held"}),
                )
                self.assertEqual(expected, preview)
                histories["events"][0]["created_at"] = "invalid"
                self.assertIsNone(_preview_counts(histories, cutoff, 1, frozenset(), frozenset()))

    def test_native_retention_defers_malformed_terminal_time_to_reference(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            event = {"created_at": "malformed"}
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=10)
            with patch.dict(os.environ, environment(base), clear=True), patch(
                "agent_retention._plan_prune_reference", wraps=_plan_prune_reference,
            ) as reference:
                result = _plan_prune({"events": [event]}, "events", cutoff, 1,
                                     frozenset(), frozenset(), frozenset())
            reference.assert_called_once()
            self.assertEqual((0, [event]), result)


if __name__ == "__main__":
    unittest.main()
