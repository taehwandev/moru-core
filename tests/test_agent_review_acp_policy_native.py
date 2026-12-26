#!/usr/bin/env python3
"""Focused tests for ReviewAcpPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_acp as acp
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class ReviewAcpPolicyNativeTests(unittest.TestCase):
    def test_cancel_plan_exact_dispatch_and_fallback(self):
        op = "review-acp-cancel-plan"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENAI_API_KEY": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        for error, kind in ((TimeoutError("private"), "timeout"), (ValueError("private"), "invalid"),
                            (KeyboardInterrupt(), "interrupt")):
            for client in (None, Mock(prompt_sent=False), Mock(prompt_sent=True)):
                sent = client is not None and client.prompt_sent
                exact = {"cancel": sent, "checkpoint_event": "review.cancel_requested" if sent else None,
                         "failure_code": "interrupted" if kind == "interrupt" else None}
                with patch.object(NativeProbe, "available", return_value=False):
                    self.assertEqual(exact, acp._cancel_plan(error, client))
                for reply in (exact, None, FileNotFoundError(), dict(exact, cancel=int(sent)),
                              dict(exact, cancel=not sent), dict(exact, failure_code="success"),
                              dict(exact, checkpoint_event="review.startup_retry"), dict(exact, retry=True)):
                    with (
                        patch.object(NativeProbe, "available", return_value=True),
                        patch.object(NativeProbe, "request", side_effect=[reply]) as probe,
                    ):
                        result = acp._cancel_plan(error, client)
                    probe.assert_called_once_with("--completion-probe", op, {
                        "failure": kind, "client_created": client is not None, "prompt_sent": sent,
                    })
                    self.assertEqual(exact, result)
                    self.assertIs(result["cancel"], sent)
                    if reply is exact:
                        self.assertIs(result, exact)

    def test_setup_requests_exact_dispatch_fallback_and_isolation(self):
        op = "review-acp-setup-requests"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENAI_API_KEY": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        for resume in (True, False):
            with patch.object(NativeProbe, "available", return_value=False):
                expected = acp._setup_requests(resume)
            valid = {"requests": expected}
            for reply in (valid, None, FileNotFoundError(), dict(valid, extra=True),
                          {"requests": expected[::-1]},
                          {"requests": [dict(expected[0], id=True), *expected[1:]]},
                          {"requests": [expected[0], dict(expected[1], params={"mcpServers": ["x"]}),
                                        *expected[2:]]}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", side_effect=[reply]) as probe,
                ):
                    result = acp._setup_requests(resume)
                probe.assert_called_once_with("--completion-probe", op, {"resume": resume})
                self.assertEqual(expected, result)
                self.assertIs(type(result[0]["id"]), int)
                if reply is valid:
                    self.assertIs(result, expected)

    def test_setup_rejects_forged_mode_and_session_switch(self):
        for resume in ("", "original"):
            client = Mock()
            client.wait.side_effect = [
                {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}},
                {"sessionId": "new", "modes": {"availableModes": [{"id": "plan"}]}}, {},
            ]
            with patch.object(NativeProbe, "available", return_value=False):
                forged = acp._setup_requests(False)
            forged[2]["params"]["modeId"] = "edit"
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"requests": forged})):
                acp._setup(client, Path("/work"), None, resume)
            calls = [call("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, 1)]
            if resume:
                calls.append(call("session/load", {"sessionId": resume, "cwd": "/work", "mcpServers": []}, 2))
            else:
                calls.extend([call("session/new", {"cwd": "/work", "mcpServers": []}, 2),
                              call("session/set_mode", {"sessionId": "new", "modeId": "plan"}, 3)])
            self.assertEqual(client.send.call_args_list, calls)

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "review-acp-cancel-plan",
            "review-acp-setup-requests",
            "review-acp-cli-validate",
            "review-acp-frame-policy",
            "review-acp-retry-cleanup",
            "review-acp-cli-output",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_validate_dispatches_native_and_rejects_forged_approval(self) -> None:
        ok_reply = {"valid": True, "error_kind": None, "error": ""}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=ok_reply) as probe,
        ):
            out = acp._validate_cli_policy("/usr/bin/agy", 120.0, 900.0, 15.0)
            self.assertIs(ok_reply, out)
            probe.assert_called_once_with("--completion-probe", "review-acp-cli-validate", {
                "executable_present": True,
                "idle_timeout_finite": True, "idle_timeout": 120.0,
                "max_seconds_finite": True, "max_seconds": 900.0,
                "cancel_timeout_finite": True, "cancel_timeout": 15.0,
            })

        # Forged {"valid": True} for missing executable or NaN/negative timeout fails closed.
        for args, expected_kind in (
            ((None, 120.0, 900.0, 15.0), "missing_executable"),
            (("/usr/bin/agy", float("nan"), 900.0, 15.0), "invalid_time_limits"),
            (("/usr/bin/agy", 120.0, -5.0, 15.0), "invalid_time_limits"),
        ):
            for forged in (None, ok_reply, {"valid": 0, "error_kind": expected_kind, "error": ""}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = acp._validate_cli_policy(*args)
                    self.assertFalse(res["valid"])
                    self.assertEqual(expected_kind, res["error_kind"])

    def test_frame_policy_dispatches_native_and_rejects_forged_progress_or_bypass(self) -> None:
        perm_msg = {"id": 90, "method": "session/request_permission", "params": {"sessionId": "owned"}}
        expected_perm = {
            "kind": "permission_denied", "activity_delta": 0, "append_text": "",
            "error": None, "error_code": None,
            "reply_frame": {"jsonrpc": "2.0", "id": 90, "result": {"outcome": {"outcome": "cancelled"}}},
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_perm) as probe,
        ):
            self.assertIs(expected_perm, acp._classify_acp_frame("owned", 4, 0, perm_msg))
            self.assertEqual("review-acp-frame-policy", probe.call_args.args[1])

        # Forged {"kind": "ignore"} cannot suppress permission denial; forged progress cannot bypass size cap.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={
                "kind": "ignore", "activity_delta": 0, "append_text": "",
                "error": None, "error_code": None, "reply_frame": None,
            }),
        ):
            safe_perm = acp._classify_acp_frame("owned", 4, 0, perm_msg)
            self.assertEqual("permission_denied", safe_perm["kind"])
            big_msg = {"method": "session/update", "params": {"sessionId": "owned", "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "한글"}}}}
            safe_cap = acp._classify_acp_frame("owned", 4, 65535, big_msg)
            self.assertEqual("error", safe_cap["kind"])
            self.assertEqual("review_response_too_large", safe_cap["error"])

    def test_retry_cleanup_and_cli_output_reject_forged_replay_or_response_leak(self) -> None:
        # Forged {"retry": True} after prompt_sent fails closed.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"retry": True, "checkpoint_event": "review.startup_retry"}),
        ):
            res = acp._retry_cleanup_policy(
                "startup_retry",
                {"transport_error": True, "client_created": True, "prompt_sent": True,
                 "resume_session": "", "attempt": 0, "cleanup_error": ""},
                {"retry": False, "checkpoint_event": None},
            )
            self.assertFalse(res["retry"])

        # Forged project_output leaking response body or wrong exit_code bool fails closed.
        raw_result = {"status": "ok", "response": "private review text", "session_id": "owned"}
        for forged in (
            None,
            {"stdout_payload": raw_result, "exit_code": 0},
            {"stdout_payload": {"status": "ok", "session_id": "owned"}, "exit_code": False},
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged),
            ):
                proj = acp._cli_output_policy(
                    "project_output", {"result": raw_result},
                    {"stdout_payload": {"status": "ok", "session_id": "owned"}, "exit_code": 0},
                )
                self.assertNotIn("response", proj["stdout_payload"])
                self.assertIs(0, proj["exit_code"])

        # End-to-end _main error path dispatches review-acp-cli-validate and review-acp-cli-output.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt = root / "prompt.txt"
            prompt.write_text("Review code.", encoding="utf-8")
            missing_exec = root / "missing-acp"
            argv = [
                "agent_review_acp.py",
                "--project", str(root),
                "--prompt-file", str(prompt),
                "--output", str(root / "review.json"),
                "--executable", str(missing_exec),
            ]
            buf = io.StringIO()
            with (
                patch.object(sys, "argv", argv),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=None) as probe,
                redirect_stdout(buf),
            ):
                rc = acp._main()
            self.assertEqual(1, rc)
            printed = json.loads(buf.getvalue())
            self.assertEqual("review_record_unavailable", printed["failure_code"])
            ops = [c.args[1] for c in probe.call_args_list]
            self.assertEqual(["review-acp-cli-validate", "review-acp-cli-output", "review-acp-cli-output"], ops)


if __name__ == "__main__":
    unittest.main()
