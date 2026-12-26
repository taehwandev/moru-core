"""Focused parity, security negative-control, and fallback tests for judge_service native policy probes."""
from __future__ import annotations

import json
import sys
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PAGE_VERIFY = SCRIPTS / "page_verify"
for folder in (str(SCRIPTS), str(PAGE_VERIFY)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import judge_service  # noqa: E402
import verify  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class JudgeServicePolicyNativeTests(unittest.TestCase):
    def test_recurring_layouts_keep_content_local_and_preserve_order(self):
        from support.native_probe_transport import _process_environment
        op = "judge-archive-layouts"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "MORU_VERIFY_JUDGE_TOKEN": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        rows = [{"private": "한\n%s"}, {"proof": ["\0"]}] * 512
        layouts = ["  {\n    \0: \0\n  }", "  {\n    \0: [\n      \0\n    ]\n  }"]
        with mock.patch.object(verify.NativeProbe, "available", return_value=True):
            for ascii_only in (True, False):
                with mock.patch.object(verify.NativeProbe, "request", return_value={"layouts": layouts}) as req:
                    self.assertEqual(judge_service._native_archive(rows, ascii_only),
                                     json.dumps(rows, indent=2, ensure_ascii=ascii_only))
                    req.assert_called_once_with("--completion-probe", op, {"shapes": [[None], [1]]})
            for reply in (None, OSError(), {"layouts": layouts[::-1]}, {"layouts": layouts[:1]},
                          {"layouts": layouts, "extra": True}, {"layouts": [layouts[0], False]}):
                with mock.patch.object(verify.NativeProbe, "request", side_effect=[reply]):
                    self.assertEqual(judge_service._archive_text(rows), json.dumps(rows, indent=2))

    def test_archive_layout_limits_stay_local(self):
        with (mock.patch.object(verify.NativeProbe, "available", return_value=True) as available,
              mock.patch.object(verify.NativeProbe, "request") as req):
            for count in (9, 2):
                available.return_value = count == 9
                rows = [{"key": ["x"] * (i % count)} for i in range(1024)]
                self.assertEqual(judge_service._archive_text(rows), json.dumps(rows, indent=2))
            req.assert_not_called()

    def test_envelope_environment(self):
        from support.native_probe_transport import _process_environment
        env = {"HOME": "/fixture", "MORU_VERIFY_JUDGE_TOKEN": "fixture", "OPENROUTER_API_KEY": "fixture"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "judge-service-envelope"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_success_projection_keeps_values_local(self):
        clear = judge_service._success_envelope.cache_clear
        clear()
        self.addCleanup(clear)
        for kind, field in (("judge", "results"), ("derive", "items"),
                            ("state_ack", "ok"), ("state_read", "value")):
            with (mock.patch.object(verify.NativeProbe, "available", return_value=True),
                  mock.patch.object(verify.NativeProbe, "request",
                                    return_value={"status": 200, "field": field}) as req):
                for value in (None, True, [{"private": "fixture"}]):
                    self.assertEqual(judge_service._success_response(kind, value), (200, {field: value}))
                req.assert_called_once_with("--completion-probe", "judge-service-envelope", {"kind": kind})

    def test_envelope_decline_and_forgery(self):
        clear = judge_service._success_envelope.cache_clear
        self.addCleanup(clear)
        for reply in (None, {"status": 200, "field": "ok"}, {"status": 403, "field": "results"},
                      {"status": 200.0, "field": "results"}, {"status": 200, "field": "results", "extra": 1}):
            clear()
            with (mock.patch.object(verify.NativeProbe, "available", return_value=True),
                  mock.patch.object(verify.NativeProbe, "request", return_value=reply)):
                status, body = judge_service._success_response("judge", [])
                self.assertIs(type(status), int)
                self.assertEqual((status, body), (200, {"results": []}))
        clear()
        with (mock.patch.object(verify.NativeProbe, "available", return_value=False),
              mock.patch.object(verify.NativeProbe, "request") as req):
            self.assertEqual(judge_service._success_response("state_read", None), (200, {"value": None}))
            req.assert_not_called()

    def test_isolated_completion_operations_register_judge_service_policy_ops(self) -> None:
        expected = {
            "judge-service-cli-parse",
            "judge-service-request-guard",
            "judge-service-state-policy",
            "judge-service-response-policy",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_cli_parse_rejects_raw_token_flag_invalid_ports_and_forgeries(self) -> None:
        cases = [
            ([], "run"),
            (["--token-file", "/etc/tok", "--port", "0", "--keep-dir=/tmp/k", "--bind", "0.0.0.0"], "run"),
            (["--help"], "help"),
            (["--token", "secret"], "unrecognized_option"),
            (["--port", "70000"], "invalid_port"),
            (["--port", "abc"], "invalid_port"),
            (["--bind"], "missing_value"),
        ]
        for argv, action in cases:
            with self.subTest(argv=argv):
                expected = judge_service._cli_parse_policy_python(argv)
                self.assertEqual(expected["action"], action)
                with (mock.patch.object(verify.NativeProbe, "available", return_value=True),
                      mock.patch.object(verify.NativeProbe, "request", return_value={"status": "forged"}) as req):
                    self.assertEqual(judge_service._cli_parse_policy(argv), expected)
                req.assert_called_once_with("--completion-probe", "judge-service-cli-parse", {"argv": argv})

    def test_request_guard_enforces_401_413_404_precedence_and_rejects_forgeries(self) -> None:
        cases = [
            ({"auth_matched": False, "content_length": 0, "path": "/bad", "max_body_bytes": 100}, 401, False),
            ({"auth_matched": True, "content_length": 0, "path": "/derive", "max_body_bytes": 100}, 413, False),
            ({"auth_matched": True, "content_length": 101, "path": "/bad", "max_body_bytes": 100}, 413, False),
            ({"auth_matched": True, "content_length": None, "path": "/derive", "max_body_bytes": 100}, 413, False),
            ({"auth_matched": True, "content_length": 50, "path": "/bad", "max_body_bytes": 100}, 404, False),
            ({"auth_matched": True, "content_length": 50, "path": "/judge", "max_body_bytes": 100}, 200, True),
        ]
        for payload, status, allowed in cases:
            with self.subTest(status=status, path=payload["path"]):
                expected = judge_service._request_guard_policy_python(payload)
                self.assertEqual((expected["status"], expected["allowed"]), (status, allowed))
                with (mock.patch.object(verify.NativeProbe, "available", return_value=True),
                      mock.patch.object(verify.NativeProbe, "request",
                                        return_value={"allowed": not allowed, "status": 200}) as req):
                    self.assertEqual(judge_service._request_guard_policy(payload), expected)
                req.assert_called_once_with("--completion-probe", "judge-service-request-guard", payload)

    def test_state_and_response_policies_enforce_caps_sanitization_and_fallback(self) -> None:
        long_key = "한" * 250
        state_cases = [
            ({"op": "put", "raw_key": long_key, "value_is_null": False, "value_is_dict": True,
              "key_exists": False, "state_len": 256, "max_keys": 256}, "noop"),
            ({"op": "put", "raw_key": "k", "value_is_null": False, "value_is_dict": True,
              "key_exists": True, "state_len": 256, "max_keys": 256}, "set"),
            ({"op": "put", "raw_key": "k", "value_is_null": True, "value_is_dict": False,
              "key_exists": True, "state_len": 1, "max_keys": 256}, "delete"),
            ({"op": "get", "raw_key": "k", "value_is_null": True, "value_is_dict": False,
              "key_exists": True, "state_len": 1, "max_keys": 256}, "get"),
        ]
        for payload, action in state_cases:
            with self.subTest(action=action):
                expected = judge_service._state_policy_python(payload)
                self.assertEqual(expected["action"], action)
                self.assertLessEqual(len(expected["key"]), 200)
                with (mock.patch.object(verify.NativeProbe, "available", return_value=True),
                      mock.patch.object(verify.NativeProbe, "request", return_value=None) as req):
                    self.assertEqual(judge_service._state_policy(payload), expected)
                req.assert_called_once_with("--completion-probe", "judge-service-state-policy", payload)

        keep_payload = {"image_names": ["../../etc/passwd", "00-initial.jpg", ".."],
                        "items_count": 1024, "results_count": 10}
        keep_expected = judge_service._response_policy_python("keep_plan", keep_payload)
        self.assertEqual(keep_expected["safe_images"], ["passwd", "00-initial.jpg"])
        self.assertEqual(keep_expected["rejected_images"], [".."])
        self.assertTrue(keep_expected["items_archive_eligible"])
        self.assertFalse(keep_expected["results_archive_eligible"])
        with (mock.patch.object(verify.NativeProbe, "available", return_value=True),
              mock.patch.object(verify.NativeProbe, "request", return_value={"safe_images": []}) as req):
            self.assertEqual(judge_service._response_policy("keep_plan", keep_payload), keep_expected)
        req.assert_called_once_with("--completion-probe", "judge-service-response-policy",
                                    {"mode": "keep_plan", **keep_payload})

        err_payload = {"error_type": "ValueError", "error_message": "x" * 250}
        err_res = judge_service._response_policy("error_response", err_payload, native=False)
        self.assertEqual(err_res["status"], 500)
        self.assertEqual(len(err_res["body"]["error"]), len("ValueError: ") + 200)


if __name__ == "__main__":
    unittest.main()
