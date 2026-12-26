"""Unit tests for Unit #9 agent-os-watchdog policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_os_maintenance as maintenance  # noqa: E402
import agent_scheduler as scheduler  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _load_watchdog_cli():
    spec = importlib.util.spec_from_file_location("agent_os_watchdog_b14", ROOT / "scripts" / "agent-os-watchdog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


watchdog_cli = _load_watchdog_cli()


class WatchdogPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_watchdog_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "watchdog-cycle-plan",
                "watchdog-cycle-summary",
                "watchdog-scheduler-policy",
                "watchdog-maintenance-roots",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_cycle_plan_and_envelope_dispatch_native_and_reject_forged_bounds(self) -> None:
        calls = []
        sample_cycle = {
            "recovered_runs": 1, "recovered_tasks": 1, "requeued_tasks": 1,
            "settled_runs": 0, "pruned": {"runs": 0}, "pruned_run_evidence": {"removed": 0},
        }

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if operation == "watchdog-cycle-plan":
                return {
                    "ok": True, "error": "",
                    "plan": {
                        "max_cycles": 2, "sleep_count": 1, "interval_seconds": 0.25,
                        "stale_after_seconds": 60, "retention_seconds": 120,
                        "max_records": 10, "thresholds_valid": True,
                    },
                }
            return {
                "cycles": payload["cycles"], "health": "recovered",
                "totals": {"recovered_runs": 2, "recovered_tasks": 2, "requeued_tasks": 2, "settled_runs": 0},
            }

        buf = io.StringIO()
        sleeps = []
        with (
            mock.patch.object(watchdog_cli.NativeProbe, "request", side_effect=fake_probe),
            mock.patch.object(watchdog_cli, "run_maintenance", return_value=sample_cycle),
            mock.patch.object(watchdog_cli.time, "sleep", side_effect=sleeps.append),
            redirect_stdout(buf),
        ):
            rc = watchdog_cli.main([
                "--project", str(self.root), "--stale-after-seconds", "60",
                "--retention-seconds", "120", "--max-records", "10",
                "--interval-seconds", "0.25", "--max-cycles", "2",
            ])
        self.assertEqual(0, rc)
        self.assertEqual([0.25], sleeps)
        self.assertEqual({"cycles": [sample_cycle, sample_cycle]}, json.loads(buf.getvalue()))
        self.assertEqual(
            [("--completion-probe", "watchdog-cycle-plan"), ("--completion-probe", "watchdog-cycle-summary")],
            [c[:2] for c in calls],
        )

        # Forged ok=True for max_cycles=0 or negative interval must fail closed.
        forged_ok = {
            "ok": True, "error": "",
            "plan": {"max_cycles": 0, "sleep_count": 0, "interval_seconds": -1.0,
                     "stale_after_seconds": 60, "retention_seconds": 60, "max_records": 10, "thresholds_valid": True},
        }
        with mock.patch.object(watchdog_cli.NativeProbe, "request", return_value=forged_ok):
            ok, err, plan = watchdog_cli._plan_watchdog_cycles(
                max_cycles=0, interval_seconds=-1.0, stale_after_seconds=60, retention_seconds=60, max_records=10,
            )
        self.assertFalse(ok)
        self.assertIn("max-cycles must be positive", err)
        self.assertIsNone(plan)

        # Forged envelope truncating cycles falls back to full results.
        with mock.patch.object(
            watchdog_cli.NativeProbe, "request",
            return_value={"cycles": [], "health": "healthy", "totals": {}},
        ):
            env = watchdog_cli._build_cycles_envelope([sample_cycle], 1)
        self.assertEqual({"cycles": [sample_cycle]}, env)

    def test_pass_summary_and_maintenance_roots_block_forged_privacy_and_count_drift(self) -> None:
        # Forged pass_summary mutating recovered_runs or violating requeued_tasks is rejected.
        forged_summary = {
            "summary": {"recovered_runs": 99, "recovered_tasks": 1, "requeued_tasks": 1,
                        "settled_runs": 0, "pruned": {}, "pruned_run_evidence": {}},
            "health": "healthy",
        }
        with mock.patch.object(maintenance.NativeProbe, "request", return_value=forged_summary):
            safe = maintenance._build_pass_summary(
                dry_run=False, recovered_runs=0, recovered_tasks=1, requeued_tasks=0,
                settled_runs=0, include_skill_curation=False, skill_curation=None,
                pruned={}, pruned_run_evidence={},
            )
        self.assertEqual(0, safe["recovered_runs"])
        self.assertEqual(0, safe["requeued_tasks"])

        # Forged maintenance-roots trying to sneak macOS Desktop/Downloads into search_roots fails closed.
        desktop = self.root / "Desktop"
        git_dir = self.root / "git"
        forged_roots = {"candidates": [str(self.root)], "search_roots": [str(desktop), str(git_dir)]}
        with (
            mock.patch.object(maintenance, "registry_search_roots", return_value=[]),
            mock.patch.object(maintenance, "env_search_roots", return_value=[]),
            mock.patch.object(maintenance, "default_search_roots", return_value=[desktop, git_dir]),
            mock.patch.object(maintenance.NativeProbe, "request", return_value=forged_roots) as req,
        ):
            cands, roots = maintenance._select_managed_roots(self.root, {"projects": []}, None)
        self.assertEqual([self.root], cands)
        self.assertEqual([git_dir], roots)
        self.assertNotIn(desktop, roots)
        self.assertEqual(("--completion-probe", "watchdog-maintenance-roots"), req.call_args.args[:2])

    def test_scheduler_policy_dispatches_native_and_blocks_forged_admission(self) -> None:
        with mock.patch.object(scheduler.NativeProbe, "request", return_value={"capacity": 99}):
            self.assertEqual(3, scheduler.choose_capacity(5, 8))
            self.assertEqual(1, scheduler.choose_capacity(1, 8))

        project = self.root / "proj"
        project.mkdir()
        low = scheduler.enqueue_task(project, "run-low", priority=1)
        high = scheduler.enqueue_task(project, "run-high", priority=5)

        # Forged claim_next picking the lower-priority task falls back to Python reference (high).
        with mock.patch.object(
            scheduler.NativeProbe, "request",
            return_value={"ok": True, "error": "", "selected_index": 0},
        ) as req:
            claimed = scheduler.claim_next(project, capacity=1)
        self.assertEqual(high["task_id"], claimed["task_id"])
        self.assertTrue(any(call.args[:2] == ("--completion-probe", "watchdog-scheduler-policy")
                            and call.args[2].get("kind") == "claim_next" for call in req.call_args_list))

        # Forged guard_transition admitting a mismatched expected_attempt must fail closed.
        with mock.patch.object(
            scheduler.NativeProbe, "request",
            return_value={"ok": True, "error": "", "admit": True, "next_state": "completed"},
        ):
            self.assertIsNone(scheduler.transition_task(project, high["task_id"], "completed", expected_attempt=99))
            self.assertIsNone(scheduler.claim_task(project, low["task_id"], capacity=1))

        # Native decline (None) preserves exact transition and cancel behavior.
        with mock.patch.object(scheduler.NativeProbe, "request", return_value=None):
            done = scheduler.transition_task(project, high["task_id"], "completed", expected_state="running")
            cancelled = scheduler.cancel_task(project, low["task_id"])
        self.assertEqual("completed", done["state"])
        self.assertEqual("cancelled", cancelled["state"])

        # Forged guard_transition admitting heartbeat on queued/completed or cancel on completed fails closed.
        with mock.patch.object(
            scheduler.NativeProbe, "request",
            return_value={"ok": True, "error": "", "admit": True, "next_state": "cancelled"},
        ):
            self.assertIsNone(scheduler.cancel_task(project, high["task_id"]))
            self.assertIsNone(scheduler.heartbeat_task(project, high["task_id"]))

    def test_watchdog_cli_rejects_nonpositive_cycles_and_negative_interval(self) -> None:
        for argv in (["--project", str(self.root), "--max-cycles", "0"],
                     ["--project", str(self.root), "--interval-seconds", "-0.5"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as ctx:
                err = io.StringIO()
                with mock.patch.object(sys, "stderr", err):
                    watchdog_cli.main(argv)
            self.assertEqual(2, ctx.exception.code)


if __name__ == "__main__":
    unittest.main()
