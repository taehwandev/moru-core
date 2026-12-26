"""Unit tests for Unit #8 agent-os-status policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_observability as obs  # noqa: E402
import agent_os_api as api  # noqa: E402
from agent_scheduler import enqueue_task  # noqa: E402
from agent_state_read import registry_path  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _load_status_cli():
    spec = importlib.util.spec_from_file_location("agent_os_status_b18", ROOT / "scripts" / "agent-os-status.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


status_cli = _load_status_cli()


def _valid_goal_report(*, turns: int = 2, work_type: str = "fix") -> dict:
    even = turns > 0 and turns % 2 == 0
    return {
        "schemaVersion": 1,
        "workType": work_type,
        "goal": {
            "turns": turns,
            "zeroUsageRecordTurns": 0,
            "usageRecords": turns,
            "freshInput": 100 if turns else 0,
            "cachedInput": 20 if turns else 0,
            "cacheWriteInput": 0,
            "output": 40 if turns else 0,
            "freshInputPlusOutputMedian": (70.0 if even else 70) if turns else None,
            "freshInputPlusOutputP90": 90 if turns else None,
            "usageRecordsMedian": (1.0 if even else 1) if turns else None,
            "usageRecordsP90": 1 if turns else None,
            "topDecileTokenShare": 0.6 if turns else None,
        },
        "coverage": {
            "invalidLines": 0,
            "duplicateRecords": 0,
            "orphanUsageRecords": 0,
            "unkeyedUsageRecords": 0,
            "usageWithoutTotals": 0,
            "supersededTurns": 0,
            "openTurns": 0,
            "manualTurns": 0,
            "manualUsageRecords": 0,
            "unknownTurns": 0,
            "unknownUsageRecords": 0,
        },
    }


class OsStatusPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_status_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "os-status-snapshot-validate",
                "os-status-goal-schema",
                "os-status-snapshot-rollup",
                "os-status-long-run-row",
                "os-status-long-runs",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_manifest_and_snapshot_validate_dispatch_and_reject_forged_empty_failures(self) -> None:
        bad_manifest = {**api.api_contract_manifest(), "status_api_version": 99}
        with mock.patch.object(api.NativeProbe, "request", return_value={"failures": []}) as req:
            manifest_failures = api.validate_api_contract_manifest(bad_manifest)
        self.assertEqual(("--completion-probe", "os-status-snapshot-validate"), req.call_args.args[:2])
        self.assertEqual(["status_api_version contract version mismatch"], manifest_failures)

        bad_snapshot = {"api_version": 99, "consistency": "none"}
        with mock.patch.object(api.NativeProbe, "request", return_value={"failures": []}) as req:
            failures = api.validate_status_snapshot(bad_snapshot)
        self.assertEqual(("--completion-probe", "os-status-snapshot-validate"), req.call_args.args[:2])
        self.assertTrue(any("api_version" in f for f in failures))
        self.assertTrue(any("consistency" in f for f in failures))
        self.assertTrue(any("runtime_adapters" in f for f in failures))

        snap = obs.status_snapshot(self.root)
        with mock.patch.object(api.NativeProbe, "request", return_value={"failures": []}) as req:
            self.assertEqual([], api.validate_status_snapshot(snap))
        self.assertEqual("os-status-snapshot-validate", req.call_args.args[1])

        # Valid snapshot passes cleanly when native declines (None).
        with mock.patch.object(api.NativeProbe, "request", return_value=None):
            self.assertEqual([], api.validate_status_snapshot(snap))

    def test_goal_report_schema_parity_edge_cases_and_forged_leak_rejection(self) -> None:
        for turns in (0, 1, 2):
            report = _valid_goal_report(turns=turns, work_type="fix")
            with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value={"valid": True}) as req:
                self.assertTrue(status_cli._goal_report_matches(report, "fix"))
            self.assertEqual(("--completion-probe", "os-status-goal-schema"), req.call_args.args[:2])
            with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None):
                self.assertTrue(status_cli._goal_report_matches(report, "fix"))

        even_int_median = _valid_goal_report(turns=2)
        even_int_median["goal"]["freshInputPlusOutputMedian"] = 70
        odd_float_median = _valid_goal_report(turns=1)
        odd_float_median["goal"]["freshInputPlusOutputMedian"] = 70.0
        zero_tokens_share = _valid_goal_report(turns=0)
        zero_tokens_share["goal"]["topDecileTokenShare"] = 0.5
        leaked = {"schemaVersion": 1, "workType": "fix", "goal": {"rawPrompt": "SECRET"}, "coverage": {}}
        for bad in (even_int_median, odd_float_median, zero_tokens_share, leaked):
            with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value={"valid": True}):
                self.assertFalse(status_cli._goal_report_matches(bad, "fix"))

    def test_status_snapshot_rollup_omits_private_fields_and_blocks_forged_counts(self) -> None:
        reg = registry_path(self.root)
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text(json.dumps({
            "schema_version": 1,
            "runs": [
                {"run_id": "r-run", "state": "running", "secret_note": "PRIVATE"},
                {"run_id": "r-pause", "state": "paused"},
                {"run_id": "r-done", "state": "completed"},
                "malformed-entry",
            ],
        }), encoding="utf-8")
        enqueue_task(self.root, "r-run")
        calls = []

        def fake_forged(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"active_runs": 99, "task_counts": {"queued": 0}, "event_counts": {}}

        with mock.patch.object(obs.NativeProbe, "request", side_effect=fake_forged):
            snap = obs.status_snapshot(self.root)
        self.assertEqual(2, snap["active_runs"])
        self.assertEqual({"queued": 1}, snap["task_counts"])
        self.assertEqual([("--completion-probe", "os-status-snapshot-rollup"),
                          ("--completion-probe", "os-status-adapter-catalog")], [c[:2] for c in calls])
        self.assertEqual({"runtimes": ["codex", "claude", "antigravity"]}, calls[1][2])
        self.assertEqual({"run_states", "task_states", "event_types"}, set(calls[0][2]))
        self.assertNotIn("PRIVATE", json.dumps(calls[0][2]))

        # Exact matching native rollup is accepted; None fallback preserves exact counts.
        exact = {"active_runs": 2, "task_counts": {"queued": 1}, "event_counts": snap["events"]}
        with mock.patch.object(obs.NativeProbe, "request", return_value=exact):
            snap_native = obs.status_snapshot(self.root)
        self.assertEqual(snap["active_runs"], snap_native["active_runs"])
        self.assertEqual(snap["task_counts"], snap_native["task_counts"])
        with mock.patch.object(obs.NativeProbe, "request", return_value=None):
            snap_fallback = obs.status_snapshot(self.root)
        self.assertEqual(2, snap_fallback["active_runs"])

    def test_long_run_snapshot_exact_table_and_declines(self):
        rows = [("2026", "a"), ("2026", "z"), ("2025", "old")]
        observations = [{"when_iso": stamp} for stamp, _ in rows]
        expected = status_cli._render_long_runs_table(rows, use_native=False)
        self.assertEqual(expected[1:], ["z", "a", "old"])
        exact = {"lines": expected.copy()}
        for reply in (exact, None, OSError(), {"lines": expected[:-1]},
                      {"lines": expected[::-1]}, {"lines": expected, "extra": True}):
            with self.subTest(reply=reply), mock.patch.object(
                native_probe_transport.NativeProbe, "request", side_effect=[reply]
            ) as req:
                result = status_cli._long_run_snapshot(rows, observations)
                self.assertEqual(result, expected)
                if reply is exact:
                    self.assertIs(result, exact["lines"])
                elif isinstance(reply, dict):
                    self.assertIsNot(result, reply["lines"])
                req.assert_called_once_with("--completion-probe", "os-status-long-runs", {"rows": observations})

    def test_long_run_snapshot_over_limit_preserves_all_rows_locally(self):
        rows = [("—", "unknown")] * 513
        with mock.patch.object(native_probe_transport.NativeProbe, "request") as req:
            self.assertEqual(status_cli._long_run_snapshot(rows, [{}] * 513)[1:], ["unknown"] * 513)
            req.assert_not_called()

    def test_show_long_runs_dispatches_native_and_blocks_forged_stale_label(self) -> None:
        run_dir = self.root / ".moru" / "shell-runs" / "build-1"
        run_dir.mkdir(parents=True)
        old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        (run_dir / "status.json").write_text(json.dumps({
            "state": "running", "name": "build", "phase": "test", "startedAt": old, "updatedAt": old,
        }), encoding="utf-8")
        hq_dir = self.root / ".moru" / "hq" / "runs" / "hq-1"
        hq_dir.mkdir(parents=True)
        fresh = datetime.now(timezone.utc).isoformat()
        (hq_dir / "status.json").write_text(json.dumps({
            "state": "paused", "usagePause": True, "startedAt": fresh, "updatedAt": fresh,
        }), encoding="utf-8")
        forged_row = {"status": "실행 중", "display_name": "build · test", "line": "셸\t실행 중\tforged"}
        buf = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_row) as req,
            redirect_stdout(buf),
        ):
            status_cli.show_long_runs(self.root)
        self.assertEqual(["os-status-cli-policy", "os-status-long-runs"],
                         [call.args[1] for call in req.call_args_list])
        self.assertEqual(len(req.call_args.args[2]["rows"]), 2)
        out = buf.getvalue()
        self.assertIn("확인 필요", out)
        self.assertIn("build · test", out)
        self.assertIn("사용량 일시 중지", out)

        buf_fallback = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None),
            redirect_stdout(buf_fallback),
        ):
            status_cli.show_long_runs(self.root)
        self.assertEqual(out, buf_fallback.getvalue())


if __name__ == "__main__":
    unittest.main()
