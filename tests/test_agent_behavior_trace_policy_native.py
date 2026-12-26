"""Focused parity, privacy-guard, and fallback tests for agent_behavior_trace native policy probes."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_behavior_trace as trace_mod  # noqa: E402
from support import native_probe_transport  # noqa: E402
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class AgentBehaviorTracePolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_behavior_trace_policy_ops(self) -> None:
        expected = {
            "behavior-trace-render",
            "behavior-trace-outcome",
            "behavior-trace-cli-parse",
            "behavior-trace-validate-journal",
            "behavior-trace-normalize-export",
            "behavior-trace-privacy-guard",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_export_outcomes_are_content_free_and_exact(self):
        op = "behavior-trace-outcome"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "OTHER": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", op)
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        known = b"review_receipt_mismatch"
        with (mock.patch.object(NativeProbe, "available", return_value=True) as available,
              mock.patch.object(NativeProbe, "request") as probe):
            for api, code, out, err, expected in (
                (False, 78, b"", b"", "fallback"),
                (False, 78, b"private", b"", "reject"),
                (False, 78, b"", b"warning", "reject"),
                (False, 0, b"x" * (trace_mod.MAX_BYTES + 1), b"", "reject"),
                (True, 65, known, b"", "raise"),
                (True, 65, known, b"warning", "fallback"),
                (True, 65, b"unknown", b"", "fallback"),
            ):
                done = trace_mod.subprocess.CompletedProcess([], code, out, err)
                for reply in ({"action": expected}, None, {}, {"action": "accept"},
                              {"action": "accept", "extra": True}):
                    probe.return_value = reply
                    self.assertEqual(trace_mod._export_outcome(done, api=api), expected)
                    probe.assert_called_with("--completion-probe", op, {
                        "api": api, "code": code, "size": len(out),
                        "has_stderr": bool(err), "known_error": expected == "raise",
                    })
            probe.reset_mock()
            success = trace_mod.subprocess.CompletedProcess([], 0, b"x" * trace_mod.MAX_BYTES, b"")
            self.assertEqual(trace_mod._export_outcome(success, api=False), "accept")
            available.return_value = False
            self.assertEqual(trace_mod._export_outcome(done, api=True), "fallback")
            probe.assert_not_called()

    def test_render_exact_bytes_and_isolation(self):
        events = [{"kind": "worker_started"}] * 2047 + [{"kind": "final", "status": "blocked"}]
        run = {"provider": "agy", "case_id": "c1", "events": events}
        result = {"schema_version": 1, "runs": [run]}
        text = json.dumps(result)
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "OPENROUTER_API_KEY": "drop", "OTHER": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "behavior-trace-render")
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        with mock.patch.object(NativeProbe, "available", return_value=True), \
                mock.patch.object(NativeProbe, "request", return_value={"text": text}) as probe:
            self.assertIs(trace_mod._render_trace(result, "agy", "c1"), text)
            probe.assert_called_once_with("--completion-probe", "behavior-trace-render", {
                "provider": "agy", "case_id": "c1", "kinds": ["worker_started"] * 2047, "status": "blocked",
            })
            for reply in (None, {}, {"text": True}, {"text": text + "\n"}, {"text": "{}", "extra": True},
                          {"text": text.replace("blocked", "ok")}, {"text": json.dumps(result, sort_keys=True)}):
                probe.return_value = reply
                self.assertEqual(trace_mod._render_trace(result, "agy", "c1"), text)

    def test_render_keeps_custom_results_local_and_cli_prints_one_newline(self):
        final = {"kind": "final", "status": "ok"}
        run = {"provider": "agy", "case_id": "c1", "events": [final]}
        result = {"schema_version": 1, "runs": [run]}
        with mock.patch.object(NativeProbe, "available", return_value=True) as available, \
                mock.patch.object(NativeProbe, "request") as probe:
            for custom in (dict(run, session_id="private"), dict(run, case_id="other"),
                           dict(run, events=[{"kind": "private"}, final]), dict(run, events=[final, final]),
                           dict(run, events=[dict(final, content="private")]), dict(run, events=[final] * 2049)):
                doc = dict(result, runs=[custom])
                self.assertEqual(trace_mod._render_trace(doc, "agy", "c1"), json.dumps(doc))
            available.return_value = False
            with mock.patch.object(trace_mod, "_native_export", return_value=False), \
                    mock.patch.object(trace_mod, "_export_review_python", return_value=result), \
                    mock.patch.object(sys, "stdout", io.StringIO()) as out:
                trace_mod.main(["--review-record", "r", "--provider", "agy", "--case-id", "c1",
                                "--native-executable", "candidate"])
                self.assertEqual(out.getvalue(), json.dumps(result) + "\n")
            probe.assert_not_called()

    def test_cli_parse_covers_required_flags_choices_forgeries_and_declines(self) -> None:
        cases = [
            (["--rev=rec.json", "--pro", "agy", "--cas", "case_1", "--nat", "/bin/moru"],
             "ok", "rec.json", "agy", "case_1", "/bin/moru", None),
            (["--review-record", "", "--provider", "codex", "--case-id", "c", "--native-executable", ""],
             "ok", ".", "codex", "c", ".", None),
            (["-h"], "help", None, None, None, None, None),
            (["--he"], "help", None, None, None, None, None),
            (["--help=1"], "error", None, None, None, None, "ignored_argument"),
            (["--provider", "other"], "error", None, None, None, None, "invalid_choice"),
            (["--provider", "codex"], "error", None, None, None, None, "missing_required"),
            (["--review-record", "r", "--provider", "agy", "--case-id", "c", "--native-executable", "n", "--", "extra"],
             "error", None, None, None, None, "unrecognized_arguments"),
        ]
        for argv, status, rec, prov, cid, exe, err_kind in cases:
            with self.subTest(argv=argv):
                expected = trace_mod._parse_cli_args_python(argv)
                self.assertIsNotNone(expected)
                assert expected is not None
                self.assertEqual(expected["status"], status)
                self.assertEqual(expected["review_record"], rec)
                self.assertEqual(expected["provider"], prov)
                self.assertEqual(expected["case_id"], cid)
                self.assertEqual(expected["native_executable"], exe)
                self.assertEqual(expected["error_kind"], err_kind)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(trace_mod._parse_cli_args(argv), expected)
                req.assert_called_once_with("--completion-probe", "behavior-trace-cli-parse", {"argv": argv})

        with mock.patch.object(NativeProbe, "request") as req:
            self.assertIsNone(trace_mod._parse_cli_args(["-hx"]))
        req.assert_not_called()

        forged = trace_mod._cli_reply("ok", review_record="f", provider="agy", case_id="c", native_executable="n")
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=forged)):
            self.assertEqual(trace_mod._parse_cli_args(["--provider", "codex"]),
                             trace_mod._parse_cli_args_python(["--provider", "codex"]))

    def test_validate_journal_and_normalize_export_enforce_receipt_and_event_schema(self) -> None:
        good_journal = {
            "phase": "finished", "runtime_path": "/bin/acp", "runtime_digest": "sha",
            "status": "ok", "response": "private model response",
            "events": [
                {"event_type": "review.record_initialized"},
                {"event_type": "review.prompt_submitted"},
                {"event_type": "review.finished", "status": "ok"},
            ],
        }
        got = trace_mod._validate_journal_policy(good_journal)
        self.assertEqual(got, {
            "valid": True, "error": None, "event_count": 3, "final_status": "ok",
            "stripped_private_keys": ["phase", "response", "runtime_digest", "runtime_path", "status"],
        })

        for bad_journal, expected_err in (
            ({**good_journal, "phase": "submitted"}, "review_evidence_incomplete"),
            ({**good_journal, "runtime_digest": ""}, "review_evidence_incomplete"),
            ({**good_journal, "status": "blocked"}, "review_receipt_mismatch"),
            ({**good_journal, "events": [{**good_journal["events"][0], "content": "private"}, good_journal["events"][-1]]},
             "review_event_schema_invalid"),
        ):
            with self.subTest(expected_err=expected_err):
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"valid": True, "error": None,
                                                                              "event_count": 1, "final_status": "ok",
                                                                              "stripped_private_keys": []})):
                    res = trace_mod._validate_journal_policy(bad_journal)
                self.assertEqual(res["valid"], False)
                self.assertEqual(res["error"], expected_err)

        probe_input = {
            "schema_version": 1, "provider": "agy", "case_id": "durable_prompt_completion",
            "events": good_journal["events"],
        }
        expected_norm = {
            "valid": True, "error": None,
            "trace": {"schema_version": 1, "runs": [{
                "provider": "agy", "case_id": "durable_prompt_completion",
                "events": [
                    {"kind": "durable_record_written"},
                    {"kind": "prompt_submitted"},
                    {"kind": "final", "status": "ok"},
                ],
            }]},
        }
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=dict(expected_norm)) as req):
            self.assertEqual(trace_mod._normalize_export_policy(probe_input), expected_norm)
        req.assert_called_once_with("--completion-probe", "behavior-trace-normalize-export", {"input": probe_input})

        bad_norm = trace_mod._normalize_export_policy({
            **probe_input, "events": [{"event_type": "unknown"}, {"event_type": "review.finished", "status": "ok"}],
        })
        self.assertEqual(bad_norm, {"valid": False, "error": "unknown_event", "trace": None})

    def test_privacy_guard_and_main_cli_wiring_preserve_safety_and_fallback(self) -> None:
        leaky = {
            "schema_version": 1, "provider": "agy", "case_id": "c1",
            "events": [{"event_type": "review.finished", "status": "ok", "session_id": "secret"}],
        }
        expected_leaky = {"safe": False, "schema_ok": True, "forbidden_keys": ["session_id"]}
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"safe": True, "schema_ok": True, "forbidden_keys": []})):
            self.assertEqual(trace_mod._privacy_guard_policy("outbound_payload", {"payload": leaky}), expected_leaky)

        self.assertEqual(
            trace_mod._privacy_guard_policy("api_error", {
                "returncode": 65, "stdout": "review_receipt_mismatch", "stderr": "", "max_bytes": trace_mod.MAX_BYTES,
            }),
            {"action": "raise_api_error", "error": "review_receipt_mismatch"},
        )
        self.assertEqual(
            trace_mod._privacy_guard_policy("api_error", {
                "returncode": 65, "stdout": "review_receipt_mismatch", "stderr": "warn", "max_bytes": trace_mod.MAX_BYTES,
            }),
            {"action": "fallback", "error": None},
        )

        seen_ops: list[str] = []

        def fake_request(_flag: str, op: str, _payload: dict):
            seen_ops.append(op)
            return None

        reply = subprocess.CompletedProcess([], 0, b'{"schema_version": 1, "runs": []}\n', b"")
        out = io.StringIO()
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", side_effect=fake_request),
              mock.patch.object(trace_mod, "_native_export_command", return_value=["candidate"]),
              mock.patch.object(trace_mod, "_run_native_export", return_value=reply),
              mock.patch.object(sys, "stdout", out)):
            trace_mod.main(["--review-record", "rec.json", "--provider", "agy", "--case-id", "c1",
                            "--native-executable", "candidate"])
        self.assertEqual(json.loads(out.getvalue()), {"schema_version": 1, "runs": []})
        self.assertEqual(seen_ops, ["behavior-trace-cli-parse"])


if __name__ == "__main__":
    unittest.main()
