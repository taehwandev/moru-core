#!/usr/bin/env python3
"""Focused Phase 2 tests for Unit #9 agent-os-watchdog Rust policy probes."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_ipc as ipc  # noqa: E402
import agent_run_owner as run_owner  # noqa: E402
import agent_scheduler as scheduler  # noqa: E402
from support.native_probe_transport import (  # noqa: E402
    NativeProbe,
    _ISOLATED_COMPLETION_OPERATIONS,
    _process_environment,
)


def _load_watchdog_cli():
    spec = importlib.util.spec_from_file_location("agent_os_watchdog_b84", SCRIPTS / "agent-os-watchdog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


watchdog_cli = _load_watchdog_cli()

PHASE2_OPS = (
    "watchdog-cli-health-policy",
    "watchdog-owner-policy",
    "watchdog-ipc-policy",
    "watchdog-scheduler-state-policy",
)


class WatchdogPhase2NativeTests(unittest.TestCase):
    def test_worker_routes_probe_once_without_identifiers(self):
        routes = {"heartbeat": ["worker.heartbeat", "running"], "result": ["worker.result", "completed"],
                  "failure": ["worker.failure", "failed"], "partial": ["worker.partial", "paused"]}
        with patch.object(ipc, "_verified_routes", {}), patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"routes": routes}) as probe, \
                patch.object(ipc, "emit_event") as emit:
            for action, fn in zip(routes, (ipc.emit_heartbeat, ipc.emit_worker_result,
                                           ipc.emit_worker_failure, ipc.emit_partial_result)):
                extra = {"result_id": "private"} if action in ("partial", "result") else {}
                fn(ROOT, run_id="run", task_id="task", worker_id="worker", attempt=2, **extra)
                event, state = routes[action]
                emit.assert_called_with(ROOT, event, state=state, run_id="run", task_id="task",
                                        worker_id="worker", attempt=2, **extra)
            probe.assert_called_once_with("--completion-probe", "watchdog-worker-routes", {"actions": list(routes)})

    def test_worker_routes_decline_and_forgery_never_cached(self):
        forged = dict(ipc._WORKER_ROUTES, partial=["worker.result", "completed"])
        with patch.object(ipc, "_verified_routes", {}), patch.object(NativeProbe, "available", return_value=True):
            for reply in (None, {}, {"routes": forged}, {"routes": ipc._WORKER_ROUTES, "extra": True}):
                with patch.object(NativeProbe, "request", return_value=reply):
                    self.assertEqual(("worker.partial", "paused"), ipc._worker_route("partial"))
                    self.assertFalse(ipc._verified_routes)
            with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as probe:
                self.assertEqual(("worker.failure", "failed"), ipc._worker_route("failure"))
                probe.assert_not_called()

    def test_operations_registered_isolated_and_strip_credentials(self) -> None:
        env = {
            "HOME": "/tmp/home",
            "MORU_STATE_HOME": "/tmp/state",
            "OPENROUTER_API_KEY": "sk-secret",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GH_TOKEN": "ghp_secret",
        }
        for op in (*PHASE2_OPS, "watchdog-worker-routes", "watchdog-requeue-target"):
            with self.subTest(op=op):
                self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
                with patch.dict(os.environ, env, clear=True):
                    isolated = _process_environment("--completion-probe", op)
                self.assertIsNotNone(isolated)
                self.assertNotIn("OPENROUTER_API_KEY", isolated)
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", isolated)
                self.assertNotIn("GH_TOKEN", isolated)
                self.assertEqual("/tmp/home", isolated["HOME"])

    def test_requeue_first_failure_exact_and_private(self):
        tasks = [{"task_id": "other", "state": "failed"}, {"task_id": "private", "state": "running"},
                 {"task_id": "private", "state": "failed", "attempt": 3, "partial_result_id": "secret"},
                 {"task_id": "private", "state": "failed", "attempt": 1}]
        with patch.object(scheduler.NativeProbe, "available", return_value=True):
            for reply in ({"index": 2}, None, OSError(), {"index": 3}, {"index": 2.0},
                          {"index": 1}, {"index": None}, {"index": 0, "extra": True}):
                with self.subTest(reply=reply), patch.object(scheduler.NativeProbe, "request", side_effect=[reply]) as req:
                    self.assertIs(scheduler._requeue_target(tasks, "private"), tasks[2])
                    req.assert_called_once_with("--completion-probe", "watchdog-requeue-target", {
                        "rows": [[False, "failed"], [True, "running"], [True, "failed"]],
                    })
            with patch.object(scheduler.NativeProbe, "request", return_value={"index": 0}):
                self.assertIsNone(scheduler._requeue_target(tasks, "absent"))
        with patch.object(scheduler.NativeProbe, "available", return_value=False), patch.object(
            scheduler.NativeProbe, "request"
        ) as req:
            self.assertIs(scheduler._requeue_target(tasks, "private"), tasks[2])
            req.assert_not_called()

    def test_watchdog_cli_and_health_escalation_reject_forged_replies(self) -> None:
        argv = ["--pro", "/tmp/proj", "--int=0.5", "--max-c", "2", "--stale-after-seconds", "120"]
        expected = {
            "status": "ok", "project": "/tmp/proj", "stale_after_seconds": 120,
            "retention_seconds": 30 * 24 * 60 * 60, "max_records": 100,
            "interval_seconds": 0.5, "max_cycles": 2, "exit_code": 0,
            "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, watchdog_cli._validate_watchdog_cli_args(argv, default_project="/cwd"))
            self.assertEqual("watchdog-cli-health-policy", probe.call_args.args[1])
            self.assertEqual("validate_cli", probe.call_args.args[2]["kind"])

        for bad_argv, kind in (
            (["--max", "5"], "ambiguous_option"),
            (["--interval-seconds", "nan"], "non_finite_float"),
            (["--interval-seconds", "-1"], "invalid_bounds"),
            (["--max-cycles", "0"], "invalid_bounds"),
            (["extra"], "unrecognized_arguments"),
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=expected),
            ):
                res = watchdog_cli._validate_watchdog_cli_args(bad_argv, default_project="/cwd")
                self.assertEqual("error", res["status"])
                self.assertEqual(kind, res["error_kind"])
                self.assertIs(2, res["exit_code"])

        degraded_cycles = [
            {"recovered_runs": 1, "recovered_tasks": 2, "requeued_tasks": 1, "settled_runs": 0,
             "pruned": {"runs": 3}, "pruned_run_evidence": {"removed": 2}},
        ]
        forged_healthy = {
            "health": "healthy", "escalation_needed": False, "recommended_action": "none",
            "cycles_completed": 1, "expected_cycles": 2, "total_recovered_runs": 0,
            "total_recovered_tasks": 0, "total_requeued_tasks": 0, "failed_requeues": 0,
            "total_settled_runs": 0, "total_pruned_runs": 0, "total_removed_evidence": 0,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_healthy) as probe,
        ):
            health = watchdog_cli._classify_watchdog_health(degraded_cycles, expected_cycles=2)
            self.assertEqual("degraded", health["health"])
            self.assertTrue(health["escalation_needed"])
            self.assertEqual("inspect_failed_tasks", health["recommended_action"])
            self.assertEqual(1, health["failed_requeues"])
            self.assertEqual("classify_health", probe.call_args.args[2]["kind"])

    def test_owner_policy_runtime_proc_stat_anchor_and_liveness_fail_closed(self) -> None:
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"runtime": "grok"}) as probe,
        ):
            self.assertEqual("grok", run_owner._classify_runtime_name_policy("grok-macos-aarch64"))
            self.assertEqual("watchdog-owner-policy", probe.call_args.args[1])
            self.assertEqual("runtime_name", probe.call_args.args[2]["kind"])

        stat = "44001 (python (worker)) S 44002 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 987654 0"
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "name": "evil", "ppid": 1, "start_token": ""}) as probe,
        ):
            parsed = run_owner._parse_proc_stat_policy(stat)
            self.assertTrue(parsed["valid"])
            self.assertEqual("python (worker)", parsed["name"])
            self.assertEqual(44002, parsed["ppid"])
            self.assertEqual("987654", parsed["start_token"])
            self.assertEqual("parse_proc_stat", probe.call_args.args[2]["kind"])

        # Forged liveness declaring a reused PID alive fails closed.
        forged_alive = {
            "recorded": True, "pid": 43001, "gone": False, "death_proven": False,
            "reason": "pid_alive_matched",
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_alive) as probe,
        ):
            verdict = run_owner._evaluate_owner_liveness_policy(
                {"pid": 43001, "start_token": "old"},
                is_posix=True, pid_exists=True, current_start_token="new",
            )
            self.assertTrue(verdict["gone"])
            self.assertTrue(verdict["death_proven"])
            self.assertEqual("pid_reused", verdict["reason"])
            self.assertEqual("evaluate_liveness", probe.call_args.args[2]["kind"])

        # select_anchor wired inside _owner_pid: forged anchor PID fails closed.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"anchor_pid": 99999, "reason": "launcher"}) as probe,
            patch.object(run_owner.os, "getsid", return_value=200),
            patch.object(run_owner, "_process_name", return_value="agy-real"),
        ):
            self.assertEqual(200, run_owner._owner_pid())
            self.assertEqual("select_anchor", probe.call_args.args[2]["kind"])

    def test_ipc_policy_validation_filtering_summary_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            # Forged valid=True cannot bypass invalid enum rejection.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"valid": True, "error": ""}) as probe,
            ):
                with self.assertRaisesRegex(ValueError, "event_type must be a safe enum"):
                    ipc.emit_event(project, "Invalid Event")
                self.assertEqual("watchdog-ipc-policy", probe.call_args.args[1])
                self.assertEqual("validate_event", probe.call_args.args[2]["kind"])

            ipc.emit_heartbeat(project, run_id="r1", task_id="t1", worker_id="w1")
            ipc.emit_worker_result(project, run_id="r1", task_id="t1", worker_id="w1", result_id="res1")

            # Forged empty indexes or mismatched counts fail closed.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"indexes": []}) as probe,
            ):
                events = ipc.read_events(project, event_type="worker.heartbeat")
                self.assertEqual(1, len(events))
                self.assertEqual("filter_events", probe.call_args.args[2]["kind"])

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"counts": {}, "total": 0}) as probe,
            ):
                summary = ipc.summarize_events(project)
                self.assertEqual({"worker.heartbeat": 1, "worker.result": 1}, summary)
                self.assertEqual("summarize_events", probe.call_args.args[2]["kind"])

            # Fallback when native unavailable skips NativeProbe.request.
            with (
                patch.object(NativeProbe, "available", return_value=False),
                patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")),
            ):
                self.assertEqual({"worker.heartbeat": 1, "worker.result": 1}, ipc.summarize_events(project))

    def test_scheduler_state_policy_enqueue_checkpoint_and_schema_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            # Forged enqueue mutating max_attempts fails closed.
            forged_enq = {
                "ok": True, "error": "",
                "record_fields": {
                    "run_id": "r1", "priority": 99, "independent_slices": 0,
                    "requested_workers": 1, "attempt": 1, "max_attempts": 99,
                    "state": "queued", "partial_result_id": None,
                },
                "keep_from_index": 0,
            }
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_enq) as probe,
            ):
                task = scheduler.enqueue_task(project, "r1", priority=2, max_retries=1)
                self.assertEqual(2, task["priority"])
                self.assertEqual(2, task["max_attempts"])
                self.assertIn(("--completion-probe", "watchdog-scheduler-state-policy", "plan_enqueue"),
                              [(p, op, data.get("kind")) for call in probe.call_args_list
                               for p, op, data in [call.args]])

            # Forged checkpoint targeting a queued (non-running) task fails closed.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"ok": True, "error": "", "target_index": 0}) as probe,
            ):
                self.assertIsNone(scheduler.checkpoint_task(project, task["task_id"], "res-1"))
                self.assertEqual("plan_checkpoint", probe.call_args.args[2]["kind"])

            # Corrupt schema version resets to empty despite forged valid=True.
            sched_path = scheduler.scheduler_path(project)
            sched_path.write_text(json.dumps({"schema_version": 99, "tasks": [{"task_id": "stale"}]}), encoding="utf-8")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"valid": True, "reset_empty": False}) as probe,
            ):
                normalized = scheduler._read_scheduler(sched_path)
                self.assertEqual({"schema_version": 1, "tasks": []}, normalized)
                self.assertEqual("normalize_state", probe.call_args.args[2]["kind"])

            with (
                patch.object(NativeProbe, "available", return_value=False),
                patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")),
            ):
                with self.assertRaisesRegex(ValueError, "run_id is required"):
                    scheduler.enqueue_task(project, "")


if __name__ == "__main__":
    unittest.main()
