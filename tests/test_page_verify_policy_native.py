"""Focused parity, negative-control, and fallback tests for page_verify native policy probes."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PAGE_VERIFY = SCRIPTS / "page_verify"
for folder in (str(SCRIPTS), str(PAGE_VERIFY)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import verify  # noqa: E402
import verify_backend  # noqa: E402
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS, _process_environment  # noqa: E402


class PageVerifyPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_page_verify_policy_ops(self) -> None:
        expected = {
            "page-verify-large-round",
            "page-verify-round-outcomes",
            "page-verify-cli-parse",
            "page-verify-remote-url-guard",
            "page-verify-backend-policy",
            "page-verify-effect-record",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_large_round_private_order_and_exact_exit(self):
        op = "page-verify-large-round"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        unknown = dict(id="private", reason="missing", verdict="fail", basis="unverified")
        skipped = dict(unknown, basis="unchecked")
        with (mock.patch.object(NativeProbe, "available") as available,
              mock.patch.object(NativeProbe, "request") as send):
            for last, code, failed in ((unknown, "U", False), (dict(unknown, reason="observer failed: x"), "O", True),
                                       (dict(unknown, basis="contradicted"), "B", True)):
                rows = [unknown] + [skipped] * 4095 + [last]
                available.return_value = False
                send.reset_mock()
                expected = verify._cli_output(rows)
                self.assertEqual(expected[2], int(failed))
                send.assert_not_called()
                available.return_value = True
                indices = [0] if code == "B" else [0, 4096]
                good = dict(indices=indices, failed=failed)
                send.return_value = good
                self.assertIs(verify._large_round_plan(rows)[0], indices)
                send.assert_called_once_with("--completion-probe", op, {"codes": "U" + "-" * 4095 + code})
                for reply in (None, {}, dict(good, indices=[False] + indices[1:]), dict(good, failed=int(failed)),
                              dict(good, failed=not failed), dict(good, indices=[1]), dict(good, extra=True)):
                    send.return_value = reply
                    self.assertEqual(verify._cli_output(rows), expected)
                    self.assertIsNot(verify._large_round_plan(rows)[0], (reply or {}).get("indices"))
            send.return_value = None
            self.assertTrue(verify._large_round_plan([unknown] * 4097)[1])

    def test_round_outcomes_strict_positions_and_isolation(self):
        op = "page-verify-round-outcomes"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        rows = [{"verdict": "pass"}, {"id": "private", "verdict": "fail", "basis": "unchecked"}]
        good = {"counts": [1, 0, 0, 1], "failing": [1]}
        with (mock.patch.object(NativeProbe, "available", return_value=True) as available,
              mock.patch.object(NativeProbe, "request", return_value=good) as send):
            self.assertEqual(verify._native_round_summary(rows),
                             (dict(zip(verify._ROUND_BUCKETS, good["counts"])), ["private"]))
            send.assert_called_once_with("--completion-probe", op, {"outcomes": "PX"})
            for reply in (None, {}, dict(good, counts=[1, 1, 0, 0]), dict(good, counts=[True, 0, 0, 1]),
                          dict(good, failing=[True]), dict(good, failing=[0]), dict(good, extra=True)):
                send.return_value = reply
                self.assertIsNone(verify._native_round_summary(rows))
            send.reset_mock()
            for invalid in ([], rows * 2049, [dict(rows[1], basis="unknown")]):
                self.assertIsNone(verify._native_round_summary(invalid))
            available.return_value = False
            self.assertIsNone(verify._native_round_summary(rows))
            send.assert_not_called()

    def test_cli_parse_validates_required_viewport_seconds_help_and_forgeries(self) -> None:
        cases = [
            (["--url", "http://127.0.0.1/", "--request=nav", "--out", "/tmp/o",
              "--viewport", "mobile", "--seconds", "45"], "run", None),
            (["-h"], "help", None),
            (["--url", "http://127.0.0.1/"], "missing_required",
             "the following arguments are required: --request, --out"),
            (["--url", "u", "--request", "r", "--out", "o", "--viewport", "tablet"], "invalid_viewport", None),
            (["--url", "u", "--request", "r", "--out", "o", "--seconds", "abc"], "invalid_seconds", None),
            (["--unknown"], "unrecognized_option", None),
        ]
        for argv, action, exact_err in cases:
            with self.subTest(argv=argv):
                expected = verify_backend._cli_parse_policy_python(argv)
                self.assertEqual(expected["action"], action)
                if exact_err is not None:
                    self.assertEqual(expected["error"], exact_err)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"status": "forged"}) as req):
                    self.assertEqual(verify._cli_parse_policy(argv), expected)
                req.assert_called_once_with("--completion-probe", "page-verify-cli-parse", {"argv": argv})

    def test_remote_url_guard_enforces_https_loopback_and_rejects_forgeries(self) -> None:
        for url, allowed in (
            ("https://judge.example.com/", True),
            ("http://127.0.0.1:8765/", True),
            ("http://[::1]:8765", True),
            ("http://host.docker.internal:1", True),
            ("http://judge.example.com:8765", False),
            ("ftp://127.0.0.1/x", False),
        ):
            with self.subTest(url=url):
                expected = verify_backend._remote_url_policy_python(url, "/derive")
                self.assertEqual(expected["allowed"], allowed)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"allowed": not allowed}) as req):
                    self.assertEqual(verify._remote_url_policy(url, "/derive"), expected)
                req.assert_called_once_with("--completion-probe", "page-verify-remote-url-guard",
                                            {"base_url": url, "path": "/derive"})

    def test_backend_policy_enforces_paid_gate_unknown_clamping_and_fallback(self) -> None:
        unpaid = {
            "env_backend": "openrouter", "env_model": "", "env_effort": "",
            "saved_backend": "", "saved_model": "m1", "saved_effort": "low",
            "judge_url": "", "allow_paid": "0", "codex_available": False, "has_api_key": True,
        }
        expected = verify_backend._backend_policy_python(unpaid)
        self.assertEqual(expected["backend"], "openrouter")
        self.assertFalse(expected["can_judge"])
        self.assertIn("MORU_VERIFY_ALLOW_PAID=1", expected["require_error"])
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"can_judge": True}) as req):
            self.assertEqual(verify._backend_policy(unpaid), expected)
        req.assert_called_once_with("--completion-probe", "page-verify-backend-policy", unpaid)

        clamped = verify._backend_policy({**unpaid, "env_backend": "unknown"}, native=False)
        self.assertEqual(clamped["backend"], "none")
        self.assertFalse(clamped["judge_configured"])

    def test_effect_record_classifies_stages_and_exit_status(self) -> None:
        cases = [
            ({"pass": 2, "contradicted": 0, "unverified": 0, "unchecked": 0}, [], False, "clean_pass", 0),
            ({"pass": 1, "contradicted": 0, "unverified": 1, "unchecked": 0}, ["u1"], False, "unverified_only", 0),
            ({"pass": 0, "contradicted": 0, "unverified": 2, "unchecked": 0}, ["u1", "u2"], False, "all_unverified", 1),
            ({"pass": 1, "contradicted": 0, "unverified": 1, "unchecked": 0}, ["u1"], True, "observer_failed", 1),
            ({"pass": 1, "contradicted": 1, "unverified": 0, "unchecked": 1}, ["c1", "s1"], False, "blocked_contradicted", 1),
        ]
        for counts, failing, has_obs, stage, exit_code in cases:
            payload = {
                "at": "2026-12-26T06:45:00", "judged": False, "backend": "codex", "model": "m",
                "seconds": 12, "counts": counts, "failing": failing, "has_observer_error": has_obs,
            }
            with self.subTest(stage=stage):
                expected = verify_backend._effect_record_policy_python(payload)
                self.assertEqual((expected["outcome_stage"], expected["exit_status"]), (stage, exit_code))
                self.assertEqual(expected["entry"]["backend"], "none")
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=None) as req):
                    self.assertEqual(verify._effect_record_policy(payload), expected)
                req.assert_called_once_with("--completion-probe", "page-verify-effect-record", payload)


if __name__ == "__main__":
    unittest.main()
