#!/usr/bin/env python3
"""Tests for read-only Moru Core finish evidence lookup against real .moru/finish.json schema."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.agent_finish_status import FinishStatusReader, NativeProbe


class TestDirectFinishStatusCli(unittest.TestCase):
    def test_python_option_precedence_and_diagnostics(self):
        script = Path(__file__).resolve().parents[1] / "scripts/agent_finish_status.py"
        def run(*args):
            return subprocess.run([sys.executable, str(script), *args], capture_output=True,
                                  env={**os.environ, "MORU_LAUNCHER_BACKEND": "python"})

        project = f"--project={script}"
        result = run("--run-id=deadbeef", "--project", "unused", project, "--run-id=-x=y")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["run_id"], "-x=y")
        self.assertEqual(json.loads(result.stdout)["finish_status"], "unavailable")
        self.assertEqual(run("--run-id", project).returncode, 2)
        self.assertEqual(run(project, "--project").returncode, 2)

    def test_native_bridge_and_exact_python_fallback(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts/agent_finish_status.py"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            launcher = home / ".moru/bin/moru-hook-native"
            launcher.parent.mkdir(parents=True)
            launcher.write_text(
                '#!/bin/sh\n'
                'test "$MORU_HOME" = "$EXPECTED_ROOT" || exit 90\n'
                'test "$2:$3" = "--completion-probe:finish-status-cli" || exit 91\n'
                'case "$4" in\n'
                '  --help) exit 125 ;;\n'
                '  --project) printf "native result\\n"; exit 0 ;;\n'
                'esac\nexit 92\n',
                encoding="utf-8",
            )
            launcher.chmod(0o755)

            def run(backend, *args):
                return subprocess.run(
                    [sys.executable, "-X", "utf8", str(script), *args],
                    env={**os.environ, "HOME": tmp, "EXPECTED_ROOT": str(script.parents[1]),
                         "MORU_LAUNCHER_BACKEND": backend},
                    capture_output=True, check=True,
                )

            self.assertEqual(run("auto", "--project", tmp).stdout, b"native result\n")
            self.assertEqual(run("auto", "--help").stdout, run("python", "--help").stdout)
            fallback = run("python", "--project", tmp)
            self.assertEqual(json.loads(fallback.stdout)["finish_status"], "unverified")
            launcher.unlink()
            self.assertEqual(run("auto", "--project", tmp).stdout, fallback.stdout)


class TestAgentFinishStatus(unittest.TestCase):
    def test_missing_moru_dir_returns_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = FinishStatusReader.read(Path(tmp))
            self.assertFalse(res["finish_verified"])
            self.assertEqual(res["finish_status"], "unavailable")

    def test_verified_run_from_real_finish_json_and_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = "270510064e2a4351be6d69943f9dd3ea"
            moru = root / ".moru"
            (moru / "runs" / run_id).mkdir(parents=True)
            (moru / "finish.json").write_text(
                json.dumps({
                    "preflight_evidence": str(moru / "runs" / run_id / "preflight.json"),
                    "failures": [],
                    "missed_gates": [],
                    "vibeguard": {"overall": {"status": "Ready"}},
                    "timestamp": "2026-12-01T01:49:50.954784+00:00",
                }),
                encoding="utf-8",
            )
            (moru / "run-registry.json").write_text(
                json.dumps({"runs": [{"run_id": run_id, "state": "completed", "updated_at": "2026-12-01T01:49:50Z"}]}),
                encoding="utf-8",
            )
            by_id = FinishStatusReader.read(root, run_id=run_id)
            self.assertTrue(by_id["finish_verified"])
            self.assertEqual(by_id["vibeguard_overall"], "Ready")

            # Another run id must not inherit this run's finish.json.
            other = FinishStatusReader.read(root, run_id="ffffffffffffffff")
            self.assertFalse(other["finish_verified"])
            self.assertEqual(other["finish_status"], "missing")

    def test_invalid_run_id_and_bad_utf8_handled_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            (moru / "finish.json").write_bytes(b"\xff\xfeinvalid")
            res = FinishStatusReader.read(root, run_id="../escape")
            self.assertFalse(res["finish_verified"])
            self.assertEqual(res["finish_status"], "invalid_run_id")

    def test_finish_status_read_dispatches_native_and_rejects_malformed_replies(self) -> None:
        native_reply = {
            "run_id": "abcd1234",
            "finish_verified": True,
            "finish_status": "completed",
            "vibeguard_overall": "Ready",
            "remaining_gates": [],
            "recorded_at": "2026-12-01T00:00:00Z",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            native_reply["evidence_path"] = str(root.resolve() / ".moru/finish.json")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=native_reply) as probe,
            ):
                self.assertEqual(native_reply, FinishStatusReader.read(root, run_id="abcd1234"))
                probe.assert_called_once_with("--completion-probe", "finish-status-read", {
                    "project": str(root),
                    "run_id": "abcd1234",
                })
                registry = {**native_reply, "finish_verified": False,
                            "evidence_path": str(root.resolve() / ".moru/run-registry.json")}
                probe.return_value = registry
                self.assertEqual(registry, FinishStatusReader.read(root, "abcd1234"))
                for malformed in (
                    None, {"finish_status": "completed"}, {**native_reply, "finish_verified": "yes"},
                    {**native_reply, "run_id": "deadbeef"}, {**native_reply, "run_id": None},
                    {**native_reply, "evidence_path": None}, {**native_reply, "evidence_path": "/other/.moru/finish.json"},
                    {**registry, "finish_verified": True}, {**native_reply, "finish_status": "failed"},
                    {**native_reply, "remaining_gates": ["tests"]},
                ):
                    probe.return_value = malformed
                    res = FinishStatusReader.read(root, run_id="abcd1234")
                    self.assertEqual("unavailable", res["finish_status"])
                probe.return_value = {**native_reply, "run_id": "invalid"}
                self.assertEqual("unavailable", FinishStatusReader.read(root)["finish_status"])

    def test_native_decline_preserves_large_timestamp_and_latest_registry_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=None):
            root = Path(tmp)
            state = root / ".moru"
            state.mkdir()
            (state / "finish.json").write_text(json.dumps({
                "preflight_evidence": "/.moru/runs/abcd1234/preflight.json",
                "timestamp": {"시각": [2 ** 64]},
            }), encoding="utf-8")
            (state / "run-registry.json").write_text(json.dumps({"runs": [
                {"run_id": "abcd1234", "state": "completed"},
                {"run_id": "abcd1234", "state": "running"},
            ]}), encoding="utf-8")
            result = FinishStatusReader.read(root)
            self.assertFalse(result["finish_verified"])
            self.assertEqual("failed", result["finish_status"])
            self.assertEqual({"시각": [2 ** 64]}, result["recorded_at"])


if __name__ == "__main__":
    unittest.main()
