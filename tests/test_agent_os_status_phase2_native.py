"""Unit tests for Unit #8 Phase 2 agent-os-status CLI, goal-usage, and trend-helper native probes."""

from __future__ import annotations

import argparse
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

import agent_goal_usage as goal_mod  # noqa: E402
import agent_observability as obs  # noqa: E402
import agent_os_api as api  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _load_status_cli():
    spec = importlib.util.spec_from_file_location("agent_os_status_b82", ROOT / "scripts" / "agent-os-status.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


status_cli = _load_status_cli()


class OsStatusPhase2NativeTests(unittest.TestCase):
    def test_catalog_single_probe_preserves_json_order(self):
        with mock.patch.object(api.NativeProbe, "request", return_value=None):
            reference = api.runtime_adapter_catalog()
        reply = json.loads(json.dumps({"catalog": reference}, sort_keys=True))
        with mock.patch.object(api.NativeProbe, "request", return_value=reply) as request:
            self.assertEqual(json.dumps(api.runtime_adapter_catalog()), json.dumps(reference))
            request.assert_called_once_with("--completion-probe", "os-status-adapter-catalog",
                                            {"runtimes": list(api.SUPPORTED_RUNTIMES)})

    def test_catalog_rejects_forged_status_order_and_numeric_aliases(self):
        with mock.patch.object(api.NativeProbe, "request", return_value=None):
            rows = api.runtime_adapter_catalog()
        for change in ({"integration_status": "connected"}, {"contract_version": True},
                       {"capabilities": dict(rows[0]["capabilities"], read_only=1)}):
            forged = [rows[0] | change, *rows[1:]]
            with mock.patch.object(api.NativeProbe, "request", return_value={"catalog": forged}):
                self.assertEqual(json.dumps(api.runtime_adapter_catalog()), json.dumps(rows))
        for reply in ({}, {"catalog": rows[::-1]}, {"catalog": rows[:-1]}, {"catalog": None}):
            with mock.patch.object(api.NativeProbe, "request", return_value=reply):
                self.assertEqual(api.runtime_adapter_catalog(), rows)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_phase2_status_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in ("os-status-cli-policy", "os-status-goal-usage-policy", "os-status-trend-helpers",
                       "os-status-adapter-catalog"):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_cli_dispatch_long_runs_roots_table_and_validate_envelope_fail_closed(self) -> None:
        args = argparse.Namespace(
            long_runs=False, efficiency_trends=True, goal_usage=None,
            work_type="fix", validate=False, all_projects=False, month=" 2026-10 ",
        )
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((op, payload.get("kind")))
            if op != "os-status-cli-policy":
                return None
            kind = payload.get("kind")
            if kind == "cli_dispatch_plan":
                return {"valid": True, "mode": "efficiency_trends", "allow_native_cli": False,
                        "month_trimmed": "2026-10", "error": ""}
            if kind == "long_runs_roots_plan":
                return {"roots": [["셸", f"{self.root}/.moru/shell-runs", 45], ["HQ", f"{self.root}/.moru/hq/runs", 300]]}
            if kind == "long_runs_table_render":
                return {"lines": ["종류\t상태\t실행 / 단계\t시작\t마지막 갱신\t로그", "newer", "older"]}
            return None

        with mock.patch.object(native_probe_transport.NativeProbe, "request", side_effect=fake_probe):
            plan = status_cli._cli_dispatch_plan(args)
            roots = status_cli._long_runs_roots(self.root)
            lines = status_cli._render_long_runs_table([("2026-01-01", "older"), ("2026-02-01", "newer")])
        self.assertEqual("efficiency_trends", plan["mode"])
        self.assertFalse(plan["allow_native_cli"])
        self.assertEqual(2, len(roots))
        self.assertEqual(["newer", "older"], lines[1:])
        self.assertIn(("os-status-cli-policy", "cli_dispatch_plan"), seen)
        self.assertIn(("os-status-cli-policy", "long_runs_roots_plan"), seen)
        self.assertIn(("os-status-cli-policy", "long_runs_table_render"), seen)

        # Forged allow_native_cli=True on goal_usage or forged validate exit_code=0 on failures must fail closed.
        goal_args = argparse.Namespace(
            long_runs=False, efficiency_trends=False, goal_usage=self.root / "r.jsonl",
            work_type="fix", validate=False, all_projects=False, month="",
        )
        forged_plan = {"valid": True, "mode": "status", "allow_native_cli": True, "month_trimmed": "", "error": ""}
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_plan):
            safe_plan = status_cli._cli_dispatch_plan(goal_args)
        self.assertEqual("goal_usage", safe_plan["mode"])
        self.assertFalse(safe_plan["allow_native_cli"])

        # Forged validate envelope saying valid=True/exit_code=0 on failing snapshot must still exit 1.
        buf = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["agent-os-status.py", "--project", str(self.root), "--validate"]),
            mock.patch.object(status_cli, "_native_cli", return_value=None),
            mock.patch("agent_observability.status_snapshot", return_value={"api_version": 99}),
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value={"valid": True, "exit_code": 0}),
            redirect_stdout(buf),
        ):
            self.assertEqual(1, status_cli.main())
        out = json.loads(buf.getvalue())
        self.assertFalse(out["valid"])
        self.assertTrue(out["failures"])

    def test_adapter_contract_dispatches_native_and_blocks_forged_capabilities(self) -> None:
        calls = []

        def fake_probe(protocol, op, payload):
            calls.append((op, payload.get("kind")))
            return {"contract": {
                "contract_version": 1, "runtime": "codex",
                "capabilities": {"read_only": True, "workspace_write": False},
                "enforcement": "runtime-read-only",
            }}

        with mock.patch.object(api.NativeProbe, "request", side_effect=fake_probe):
            contract = api.runtime_adapter_contract(
                "codex", capabilities={"read_only": True, "workspace_write": False}, enforcement="runtime-read-only",
            )
        self.assertEqual([("os-status-cli-policy", "build_adapter_contract")], calls)
        self.assertFalse(contract["capabilities"]["workspace_write"])

        # Forged capability escalation (workspace_write=True) fails closed to Python truth.
        forged = {"contract": {**contract, "capabilities": {"read_only": True, "workspace_write": True}}}
        with mock.patch.object(api.NativeProbe, "request", return_value=forged):
            safe = api.runtime_adapter_contract(
                "codex", capabilities={"read_only": True, "workspace_write": False}, enforcement="runtime-read-only",
            )
        self.assertFalse(safe["capabilities"]["workspace_write"])

    def test_goal_usage_rollout_and_cohort_dispatch_native_and_block_forged_totals(self) -> None:
        rows = [
            json.dumps({"type": "event_msg", "ordinal": 1, "payload": {
                "type": "task_started", "turn_id": "t1",
                "turn_attribution": {"turn_id": "t1", "turn_trigger": "goal"},
            }}),
            json.dumps({"type": "event_msg", "ordinal": 2, "payload": {
                "type": "token_count", "info": {
                    "last_token_usage": {"input_tokens": 10, "cached_input_tokens": 6, "output_tokens": 2},
                    "total_token_usage": {"total_tokens": 12},
                },
            }}),
        ]
        expected = goal_mod.goal_usage(rows, work_type="fix")
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((op, payload.get("kind")))
            if payload.get("kind") == "aggregate_rollout":
                return expected
            if payload.get("kind") == "summarize_cohort":
                return expected["goal"]
            return None

        with mock.patch.object(goal_mod.NativeProbe, "request", side_effect=fake_probe):
            actual = goal_mod.goal_usage(rows, work_type="fix")
            cohort = goal_mod._cohort([{"usageRecords": 1, "freshInput": 4, "cachedInput": 6, "cacheWriteInput": 0, "output": 2}])
        self.assertEqual(expected, actual)
        self.assertEqual(expected["goal"], cohort)
        self.assertIn(("os-status-goal-usage-policy", "aggregate_rollout"), seen)
        self.assertIn(("os-status-goal-usage-policy", "summarize_cohort"), seen)

        # Forged rollout report leaking private keys or zeroing token counts fails closed.
        forged = {**expected, "goal": {**expected["goal"], "freshInput": 0, "leaked": "SECRET"}}
        with mock.patch.object(goal_mod.NativeProbe, "request", return_value=forged):
            safe = goal_mod.goal_usage(rows, work_type="fix")
        self.assertEqual(4, safe["goal"]["freshInput"])
        self.assertNotIn("leaked", safe["goal"])

        # Native decline falls back cleanly.
        with mock.patch.object(goal_mod.NativeProbe, "request", return_value=None):
            self.assertEqual(expected, goal_mod.goal_usage(rows, work_type="fix"))

    def test_observability_trend_helpers_dispatch_native_and_block_forged_replies(self) -> None:
        gate_file = self.root / "gate-evidence.json"
        gate_file.write_text(json.dumps({"entries": [{"reused": True}, {"source": "hook"}]}), encoding="utf-8")
        items = [
            {"turns": 2, "weighted_tokens": 1_000_000.0, "reasoning_tokens": 4,
             "state": "completed", "required_docs_count": 1, "reused_gate_count": 0},
        ]
        seen = []

        def fake_probe(protocol, op, payload):
            seen.append((op, payload.get("kind")))
            return {"route": "forged", "count": 99, "bucket": "9999-99", "run_count": 99}

        with mock.patch.object(obs.NativeProbe, "request", side_effect=fake_probe):
            self.assertEqual("review", obs._extract_route_name({}, {}, {"workflow_command": "review"}))
            self.assertEqual(1, obs._count_reused_gates(gate_file))
            self.assertEqual("2026-10-W1", obs._period_bucket("2026-10-05", single_month=True))
            summary = obs._summarize_runs(items)
        self.assertEqual(1, summary["run_count"])
        self.assertEqual(2.0, summary["turns_p50"])
        self.assertEqual(
            [("os-status-trend-helpers", k) for k in ("extract_route_name", "count_reused_gates", "period_bucket", "summarize_runs")],
            seen,
        )


if __name__ == "__main__":
    unittest.main()
