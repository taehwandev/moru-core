"""Exercise the documented Python-script entry points without a native build."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class DirectNativeDiscoveryStatusTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "workspace" / "fixture"
        self.project.mkdir(parents=True)
        (self.project / "AGENTS.md").touch()
        self.calls = self.root / "calls"
        self.binary = self.root / ".moru/bin/moru-hook-native"
        self.binary.parent.mkdir(parents=True)
        self.env = {
            **os.environ,
            "HOME": str(self.root),
            "MORU_STATE_HOME": str(self.root / ".moru"),
            "MORU_LAUNCHER_BACKEND": "auto",
            "MORU_DISCOVERY_NATIVE_DECLINED": "0",
            "MORU_STATUS_NATIVE_DECLINED": "0",
        }

    def stub(self, code, output=""):
        self.binary.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$@" >> {shlex.quote(str(self.calls))}\n'
            f"printf '%s' {shlex.quote(output)}\nexit {code}\n"
        )
        self.binary.chmod(0o755)

    def call(self, script, args, backend="auto"):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / f"{script}.py"), *args],
            cwd=self.project,
            env={**self.env, "MORU_LAUNCHER_BACKEND": backend},
            capture_output=True, text=True, timeout=15,
        )

    def test_discovery_returns_native_output_and_all_three_exit_codes(self):
        args = ["--request", "inspect", "--cwd", str(self.project), "--format=json"]
        for code in (0, 2, 3):
            with self.subTest(code=code):
                self.calls.unlink(missing_ok=True)
                self.stub(code, '{"native": "discovery"}\n')
                result = self.call("project-discover", args)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (code, '{"native": "discovery"}\n', ""))
                self.assertEqual(self.calls.read_text().splitlines()[1:],
                                 ["project-discover", "--native-probe", *args])

        self.stub(125)
        expected = self.call("project-discover", args, backend="python")
        fallback = self.call("project-discover", args)
        self.assertEqual((fallback.returncode, fallback.stdout, fallback.stderr),
                         (expected.returncode, expected.stdout, expected.stderr))
        self.assertEqual(json.loads(fallback.stdout)["status"], "selected")

    def assert_status_path(self, args, fallback_field):
        self.stub(0, '{"native": "status"}\n')
        result = self.call("agent-os-status", args)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, '{"native": "status"}\n', ""))
        self.assertEqual(self.calls.read_text().splitlines()[1:],
                         ["agent-os-status", "--native-probe", *args])

        self.calls.unlink()
        self.stub(125)
        fallback = self.call("agent-os-status", args)
        self.assertEqual((fallback.returncode, fallback.stderr), (0, ""))
        self.assertIn(fallback_field, json.loads(fallback.stdout))
        calls = self.calls.read_text().splitlines()
        self.assertEqual(calls[1:3 + len(args)], ["agent-os-status", "--native-probe", *args])
        self.assertEqual(calls.count("--native-probe"), 1)

        self.calls.unlink()
        forced_python = self.call("agent-os-status", args, backend="python")
        self.assertEqual((forced_python.returncode, forced_python.stderr), (0, ""))
        self.assertIn(fallback_field, json.loads(forced_python.stdout))
        self.assertFalse(self.calls.exists())

    def test_declined_goal_rollout_is_not_sent_back_to_the_same_reader(self):
        rollout = self.root / "private.jsonl"
        rollout.write_text('{"type":"event_msg","payload":{"type":"task_started","turn_id":"private"}}\n')
        args = ["--goal-usage", str(rollout), "--work-type", "review"]
        expected = self.call("agent-os-status", args, backend="python")
        self.assertEqual(0, expected.returncode)
        self.assertEqual(1, json.loads(expected.stdout)["coverage"]["unknownTurns"])
        self.stub(125)
        self.env["MORU_STATUS_NATIVE_DECLINED"] = "1"
        actual = self.call("agent-os-status", args)
        self.assertFalse(self.calls.exists())
        self.assertEqual((0, expected.stdout, ""), (actual.returncode, actual.stdout, actual.stderr))
        self.env["MORU_STATUS_NATIVE_DECLINED"] = "0"
        direct = self.call("agent-os-status", args)
        self.assertEqual((0, expected.stdout, ""), (direct.returncode, direct.stdout, direct.stderr))
        self.assertEqual(["--goal-rollout-usage-probe", str(rollout), "review"],
                         self.calls.read_text().splitlines()[1:])

    def test_goal_probe_accepts_only_aggregate_numbers_for_the_requested_cohort(self):
        from test_agent_goal_usage import goal_usage, start, usage

        rollout = self.root / "rollout.jsonl"
        args = ["--goal-usage", str(rollout), "--work-type", "fix"]
        rows = [start(1, "private", "goal"), usage(2, 10), start(3, "other", "goal")]
        for length in (0, 2, 3):
            with self.subTest(length=length):
                report = goal_usage(rows[:length], work_type="fix")
                self.stub(0, json.dumps(report))
                result = self.call("agent-os-status", args)
                self.assertEqual((0, json.dumps(report, sort_keys=True) + "\n", ""),
                                 (result.returncode, result.stdout, result.stderr))
        rollout.write_text("bad record\n")
        fallback = self.call("agent-os-status", args, backend="python")
        self.assertEqual(0, fallback.returncode)
        for change in ({"schemaVersion": True}, {"workType": "feature"}, {"prompt": "private"},
                       {"coverage": {**report["coverage"], "text": "private"}},
                       {"coverage": {**report["coverage"], "openTurns": True}},
                       {"goal": {}}, {"goal": {**report["goal"], "output": "private"}},
                       {"goal": {**report["goal"], "usageRecordsMedian": float("nan")}},
                       {"goal": {**report["goal"], "topDecileTokenShare": 1.5}}):
            with self.subTest(change=change):
                self.stub(0, json.dumps({**report, **change}))
                result = self.call("agent-os-status", args)
                self.assertEqual((0, fallback.stdout, ""), (result.returncode, result.stdout, result.stderr))

    def test_plain_and_validated_prepared_status(self):
        for args, field in [([], "active_runs"), (["--validate"], "snapshot")]:
            with self.subTest(args=args):
                self.assert_status_path(args, field)

    def test_cross_project_efficiency_trends(self):
        self.assert_status_path(
            ["--efficiency-trends", "--all-projects",
             "--workspace-root", str(self.project.parent), "--month=2025-01"],
            "project_count",
        )
