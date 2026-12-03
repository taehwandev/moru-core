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

from scripts.agent_finish_status import FinishStatusReader


class TestDirectFinishStatusCli(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
