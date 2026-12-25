"""Unit tests for Unit #16 project-memory policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_project_memory as memory  # noqa: E402
import agent_project_memory_consolidate as consolidate  # noqa: E402
from support import native_probe_transport  # noqa: E402


class ProjectMemoryPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.project / "state-home")})
        env.start()
        self.addCleanup(env.stop)
        self.review_on = (date.today() + timedelta(days=30)).isoformat()

    def _capture_sample(self, body: str = "Use checked contracts.") -> dict:
        return memory._capture(
            self.project, body=body, source="design note", scope="task", review_on=self.review_on,
        )

    def test_memory_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.project), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in ("memory-retire-policy", "memory-cli-guard", "memory-summary-notice"):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_retire_dispatches_native_blocks_forged_skip_and_keeps_idempotency(self) -> None:
        rec = self._capture_sample()
        forged_noop = {
            "already_retired": True, "write_needed": False, "next_status": "retired",
            "set_retired_at": None, "set_replaced_by": None,
        }
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_noop) as req:
            retired = memory._retire(self.project, rec["id"])
        self.assertEqual("retired", retired["status"])
        self.assertTrue(retired.get("retired_at"))
        self.assertEqual(("--completion-probe", "memory-retire-policy"), req.call_args.args[:2])

        # Second retire is idempotent even if a forged reply asks to rewrite.
        forged_rewrite = {
            "already_retired": False, "write_needed": True, "next_status": "retired",
            "set_retired_at": "2099-01-01T00:00:00+00:00", "set_replaced_by": "0123456789abcdef",
        }
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_rewrite),
            mock.patch.object(memory, "atomic_write_json", side_effect=AssertionError("must not rewrite")),
        ):
            again = memory._retire(self.project, rec["id"])
        self.assertEqual(retired["retired_at"], again["retired_at"])
        self.assertNotIn("replaced_by", again)

        # Native decline (None) falls back cleanly on a fresh record.
        rec2 = self._capture_sample("Second record.")
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None):
            retired2 = memory._retire(self.project, rec2["id"], replaced_by=rec["id"])
        self.assertEqual("retired", retired2["status"])
        self.assertEqual(rec["id"], retired2["replaced_by"])

    def test_cli_guard_blocks_forged_valid_on_bad_retire_id_mixed_recall_and_negative_days(self) -> None:
        forged_valid = {"valid": True, "mode": "retire", "mutating": True, "error": None}
        stderr = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_valid) as req,
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as exc:
                memory._main(["--project", str(self.project), "retire", "BAD-ID"])
        self.assertEqual(2, exc.exception.code)
        self.assertIn("invalid memory id", stderr.getvalue())
        self.assertEqual(("--completion-probe", "memory-cli-guard"), req.call_args.args[:2])

        forged_recall = {"valid": True, "mode": "analysis", "mutating": False, "error": None}
        stderr2 = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_recall) as req2,
            redirect_stderr(stderr2),
        ):
            with self.assertRaises(SystemExit) as exc2:
                memory._main([
                    "--project", str(self.project), "recall",
                    "--analysis-question", "Q?", "--analysis-context", "C", "--request", "mix",
                ])
        self.assertEqual(2, exc2.exception.code)
        self.assertIn("cannot be mixed", stderr2.getvalue())
        self.assertEqual(("--completion-probe", "memory-cli-guard"), req2.call_args.args[:2])

        with mock.patch.object(
            native_probe_transport.NativeProbe, "request",
            return_value={"valid": True, "mode": "consolidate", "mutating": False, "error": None},
        ) as req3:
            with self.assertRaisesRegex(ValueError, "--within-days must not be negative"):
                consolidate.findings([], 0, today=date.today(), within_days=-5)
        self.assertEqual(("--completion-probe", "memory-cli-guard"), req3.call_args.args[:2])

    def test_summary_notice_dispatches_native_quotes_paths_and_blocks_forged_notice(self) -> None:
        empty_report = {
            "expired": [], "expiring": [], "duplicate_groups": [],
            "shared_source_groups": [], "unfinished_replacements": [],
        }
        forged = {"line": "Project memory upkeep: expired=9 -> fake", "command": "fake", "has_findings": True}
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged) as req:
            self.assertEqual("", consolidate.summary_line(empty_report, self.project, "moru-hook"))
        self.assertEqual(("--completion-probe", "memory-summary-notice"), req.call_args.args[:2])

        non_empty = {**empty_report, "expired": [{"id": "a"}], "duplicate_groups": [{"ids": ["a", "b"]}]}
        tricky_project = Path("/tmp/o'brien 한글 repo")
        launcher = "/home/u/.moru/bin/moru-hook"
        expected_cmd = shlex.join([launcher, "project-memory", "--project", str(tricky_project), "consolidate"])
        expected_line = (
            f"Project memory upkeep: expired=1 expiring=0 duplicates=1 shared_source=0 unfinished=0 -> {expected_cmd}"
        )
        exact_reply = {"line": expected_line, "command": expected_cmd, "has_findings": True}
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=exact_reply):
            self.assertEqual(expected_line, consolidate.summary_line(non_empty, tricky_project, launcher))
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None):
            self.assertEqual(expected_line, consolidate.summary_line(non_empty, tricky_project, launcher))

    def test_retire_cli_succeeds_end_to_end_on_native_decline(self) -> None:
        rec = self._capture_sample()
        stdout = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None),
            redirect_stdout(stdout),
        ):
            code = memory._main(["--project", str(self.project), "retire", rec["id"]])
        self.assertEqual(0, code)
        self.assertEqual("retired", json.loads(stdout.getvalue())["status"])


if __name__ == "__main__":
    unittest.main()
