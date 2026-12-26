#!/usr/bin/env python3
"""Focused tests for FinishStatusPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import argparse
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import agent_finish_status as afs
from scripts.support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class FinishStatusPolicyNativeTests(unittest.TestCase):
    def test_early_status_exact_order_and_fail_closed(self):
        from scripts.support.native_probe_transport import _process_environment

        op = "finish-status-early"
        with patch.dict(os.environ, {"HOME": "/tmp", "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(_process_environment("--completion-probe", op)))
        for exists, run, status in ((False, "bad/id", "unavailable"), (True, None, "unverified"),
                                    (True, "bad/id", "invalid_run_id")):
            expected = dict(run_id=run, finish_verified=False, finish_status=status,
                            vibeguard_overall=None, remaining_gates=[], recorded_at=None, evidence_path=None)
            with patch.object(afs.NativeProbe, "available", return_value=False):
                self.assertEqual(afs._select_run_policy(exists, run, None)["result"], expected)
            for reply in (dict(reversed(list(expected.items()))), None, OSError(),
                          dict(expected, finish_verified=0), dict(expected, finish_verified=True),
                          dict(expected, finish_status="completed"), dict(expected, extra=True),
                          dict(expected, evidence_path="/foreign")):
                with (patch.object(afs.NativeProbe, "available", return_value=True),
                      patch.object(afs.NativeProbe, "request", side_effect=[reply]) as probe):
                    selection = afs._select_run_policy(exists, run, None)
                    self.assertIs(selection["proceed"], False)
                    self.assertEqual(json.dumps(selection["result"]), json.dumps(expected))
                    probe.assert_called_once_with("--completion-probe", op, {
                        "moru_dir_exists": exists, "requested_run_id": run, "preflight_evidence": None})

    def test_projection_isolated_environment(self):
        from scripts.support.native_probe_transport import _process_environment

        op = "finish-status-project"
        self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
        with patch.dict(os.environ, {"HOME": "/tmp", "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(_process_environment("--completion-probe", op)))

    def test_registry_projection_preserves_cli_order_and_rejects_false_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / ".moru"
            directory.mkdir()
            run = "abcd1234"
            record = {"run_id": run, "state": "completed", "updated_at": "시각"}
            (directory / "run-registry.json").write_text(json.dumps({"runs": [record]}))
            with patch.object(afs.NativeProbe, "available", return_value=False):
                expected = afs.FinishStatusReader.read(root, run)
            self.assertFalse(expected["finish_verified"])
            self.assertEqual("시각", expected["recorded_at"])
            for reply in (dict(reversed(list(expected.items()))), None, OSError(),
                          dict(expected, finish_verified=True), dict(expected, finish_verified=0),
                          dict(expected, recorded_at="stale"), dict(expected, extra=True)):
                def dispatch(protocol, operation, payload):
                    if operation != "finish-status-project":
                        return None
                    self.assertEqual("--completion-probe", protocol)
                    self.assertEqual("시각", payload["updated_at"])
                    if isinstance(reply, Exception):
                        raise reply
                    return reply

                with patch.object(afs.NativeProbe, "available", return_value=True), patch.object(
                    afs.NativeProbe, "request", side_effect=dispatch
                ) as probe:
                    actual = afs.FinishStatusReader.read(root, run)
                self.assertEqual("finish-status-project", probe.call_args.args[1])
                self.assertEqual(json.dumps(expected), json.dumps(actual))

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in ("finish-status-cli-parse", "finish-status-select-run", "finish-status-classify"):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_parse_dispatches_native_matches_argparse_and_rejects_forged_replies(self) -> None:
        cases = [
            ["--project", "/tmp/repo"],
            ["--run-id=deadbeef", "--project", "unused", "--proj=/tmp/repo", "--run", "-1.5"],
            ["--project", "-", "--run-id="],
            ["--project=/tmp/repo", "--run-id", "-.5"],
            ["--unknown", "--help"],
            ["--project", "--help"],
            ["--project=/tmp/repo", "--run-id", "-1e5"],
            ["--project=/tmp/repo", "--", "--help"],
            ["--", "--project=/tmp/repo"],
            ["-hx"],
            ["--help=foo"],
            [],
        ]
        for argv in cases:
            expected = afs._parse_cli_args_python(argv)
            parser = argparse.ArgumentParser(prog="agent_finish_status.py", exit_on_error=False)
            parser.add_argument("--project", required=True)
            parser.add_argument("--run-id", default=None)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                try:
                    ns = parser.parse_args(argv)
                    self.assertEqual("ok", expected["status"], argv)
                    self.assertEqual(ns.project, expected["project"], argv)
                    self.assertEqual(ns.run_id, expected["run_id"], argv)
                except SystemExit as exc:
                    if exc.code == 0:
                        self.assertEqual("help", expected["status"], argv)
                    else:
                        self.assertEqual("error", expected["status"], argv)
                        self.assertEqual(2, expected["exit_code"], argv)
                except argparse.ArgumentError:
                    self.assertEqual("error", expected["status"], argv)
                    self.assertEqual(2, expected["exit_code"], argv)

        seen: list[tuple[str, str, dict]] = []
        valid_reply = {
            "status": "ok", "project": "/tmp/repo", "run_id": "abcd1234",
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }

        def fake_request(protocol: str, operation: str, payload: dict):
            seen.append((protocol, operation, payload))
            return valid_reply

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", side_effect=fake_request),
        ):
            result = afs._parse_cli_args(["--project", "/tmp/repo", "--run-id", "abcd1234"])
            self.assertIs(result, valid_reply)
        self.assertEqual(
            [("--completion-probe", "finish-status-cli-parse",
              {"argv": ["--project", "/tmp/repo", "--run-id", "abcd1234"]})],
            seen,
        )

        # Negative controls: forged exit_code bool vs int, forged project, or native decline.
        for forged in (
            None,
            {**valid_reply, "exit_code": False},
            {**valid_reply, "project": "/etc/passwd"},
            {**valid_reply, "status": "help"},
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged),
            ):
                fallback = afs._parse_cli_args(["--project", "/tmp/repo", "--run-id", "abcd1234"])
                self.assertEqual(valid_reply, fallback)
                self.assertIsNot(fallback, forged)

    def test_select_run_and_classify_dispatch_native_and_reject_forged_verdicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            run_id = "270510064e2a4351be6d69943f9dd3ea"
            finish_path = str(moru.resolve() / "finish.json")
            registry_path = str(moru.resolve() / "run-registry.json")
            (moru / "finish.json").write_text(json.dumps({
                "preflight_evidence": f"C:\\repo\\.moru\\runs\\{run_id}\\PREFLIGHT.JSON",
                "failures": [],
                "missed_gates": [],
                "vibeguard": {"overall": {"status": "Ready"}},
                "timestamp": {"시각": [2 ** 64]},
            }), encoding="utf-8")
            (moru / "run-registry.json").write_text(json.dumps({"runs": [
                {"run_id": run_id, "state": "completed", "updated_at": "2026-12-01T00:00:00Z"},
                {"run_id": run_id, "state": "running", "updated_at": "2026-12-01T00:01:00Z"},
            ]}), encoding="utf-8")

            calls: list[tuple[str, dict]] = []
            expected_select = {
                "proceed": True, "target_run_id": run_id, "finish_run_id": run_id,
                "finish_matches_target": True, "early_status": None,
            }
            expected_classify = {
                "matched_registry_index": 1, "finish_verified": False,
                "finish_status": "failed", "vibeguard_overall": "Ready",
                "remaining_gates": [], "recorded_at_source": "finish",
                "evidence_path": finish_path,
            }

            def dispatch(_proto: str, op: str, payload: dict):
                calls.append((op, payload))
                if op == "finish-status-read":
                    return None
                if op == "finish-status-select-run":
                    return expected_select
                if op == "finish-status-classify":
                    return expected_classify
                raise AssertionError(f"unexpected op {op}")

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", side_effect=dispatch),
            ):
                res = afs.FinishStatusReader.read(root)
            self.assertEqual([op for op, _ in calls], [
                "finish-status-read", "finish-status-select-run", "finish-status-classify",
            ])
            self.assertFalse(res["finish_verified"])
            self.assertEqual("failed", res["finish_status"])
            self.assertEqual("Ready", res["vibeguard_overall"])
            self.assertEqual({"시각": [2 ** 64]}, res["recorded_at"])
            self.assertEqual(finish_path, res["evidence_path"])
            self.assertEqual(registry_path, calls[2][1]["registry_path"])

            # Forged classify replies (elevating finish_verified, bool/int confusion, wrong source) fail closed.
            for forged in (
                {**expected_classify, "finish_verified": True, "finish_status": "completed"},
                {**expected_classify, "matched_registry_index": True},
                {**expected_classify, "recorded_at_source": "registry"},
                {**expected_classify, "evidence_path": registry_path},
            ):
                def forged_dispatch(_proto: str, op: str, _payload: dict, bad=forged):
                    if op == "finish-status-read":
                        return None
                    if op == "finish-status-select-run":
                        return expected_select
                    return bad

                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", side_effect=forged_dispatch),
                ):
                    safe = afs.FinishStatusReader.read(root)
                self.assertFalse(safe["finish_verified"])
                self.assertEqual("failed", safe["finish_status"])
                self.assertEqual({"시각": [2 ** 64]}, safe["recorded_at"])

    def test_main_uses_cli_parse_policy_and_preserves_stdout_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=None) as probe,
                redirect_stdout(buf),
            ):
                code = afs.main(["--project", tmp, "--run-id", "abcd1234"])
            self.assertEqual(0, code)
            payload = json.loads(buf.getvalue())
            self.assertEqual("abcd1234", payload["run_id"])
            self.assertEqual("unavailable", payload["finish_status"])
            ops = [call.args[1] for call in probe.call_args_list]
            self.assertEqual(["finish-status-cli-parse", "finish-status-read", "finish-status-early"], ops)


if __name__ == "__main__":
    unittest.main()
