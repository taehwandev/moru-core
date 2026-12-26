"""Unit tests for native path-claim CLI, overlap, lease, and report policy probes (Unit #48)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from support import native_probe_transport  # noqa: E402
import path_claims  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class PathClaimsPolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "path-claim-blockers",
            "path-claim-edit-target",
            "path-claim-cli-parse",
            "path-claim-overlap-classify",
            "path-claim-lease-policy",
            "path-claim-report-format",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_edit_target_precedence_and_private_inputs(self):
        op = "path-claim-edit-target"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENROUTER_API_KEY": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", op)
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        inputs = {"file_path": "private", "notebook_path": "other", "content": "hidden"}
        payload = {"tool_name": "NotebookEdit", "tool_input": inputs}
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request"
        ) as probe:
            for reply in ({"field": "file_path"}, None, [], {"field": "notebook_path"},
                          {"field": "content"}, {"field": None}, {"field": "notebook_path", "extra": 1}):
                probe.return_value = reply
                self.assertEqual(path_claims._edit_target(payload), "private")
                probe.assert_called_with("--completion-probe", op,
                                         {"tool": "NotebookEdit", "file": True, "notebook": True})
            probe.return_value = {"field": "file_path"}
            payload["tool_name"] = "Read"
            self.assertIsNone(path_claims._edit_target(payload))
            inputs["file_path"] = ""
            for tool in path_claims.HOOK_EDIT_TOOLS:
                payload["tool_name"] = tool
                self.assertEqual(path_claims._edit_target(payload), "other")
        with patch.object(path_claims.NativeProbe, "available", return_value=False), patch.object(
            path_claims.NativeProbe, "request"
        ) as probe:
            self.assertEqual(path_claims._edit_target(payload), "other")
            probe.assert_not_called()

    def test_active_blockers_keep_order_and_exclude_private_metadata(self):
        paths = ["src", "src2", "한/x", ".", "src"]
        rows = [dict(path=p, holder="other", since=i) for i, p in enumerate(paths)]
        active = [dict(path=".", holder="mine"), *rows]
        wanted = ["한", "src/a"]
        expected = [rows[i] for i in (0, 2, 3, 4)]
        with patch.object(path_claims, "_scan_claims", return_value=None), \
                patch.object(path_claims, "_active_claims", return_value=active), \
                patch.object(path_claims.NativeProbe, "available", return_value=True), \
                patch.object(path_claims.NativeProbe, "request") as probe:
            for indices in ([0, 2, 3, 4], [], [False, 2, 3, 4], [1], [4, 3, 2, 0], [-1], [99]):
                with self.subTest(indices=indices):
                    probe.return_value = {"indices": indices}
                    self.assertEqual(path_claims.conflicts(ROOT, wanted, "mine"), expected)
                    probe.assert_called_with("--completion-probe", "path-claim-blockers",
                                             {"paths": paths, "wanted": wanted})
            for reply in (None, {}, {"indices": [], "extra": True}):
                probe.return_value = reply
                self.assertEqual(path_claims.conflicts(ROOT, wanted, "mine"), expected)

    def test_blocker_isolation_and_missing_binary(self):
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENROUTER_API_KEY": "drop", "OTHER": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "path-claim-blockers")
            self.assertEqual({"HOME", "MORU_HOME"}, set(env))
        rows = [{"path": "src/a", "holder": "other"}]
        with patch.object(path_claims.NativeProbe, "available", return_value=False), \
                patch.object(path_claims.NativeProbe, "request") as probe:
            self.assertEqual(path_claims._active_blockers(rows, ["."], "mine"), rows)
            self.assertEqual(path_claims._active_blockers(rows, [], "mine"), [])
            self.assertEqual(path_claims._active_blockers(rows, ["src"], "other"), [])
            probe.assert_not_called()

    def test_cli_parse_native_dispatch_ambiguity_mutex_and_forged_rejection(self) -> None:
        argv = ["claim", "--pr", "/tmp/p", "--pa", "src/a.py", "--path=src/b.py", "--ttl", "60", "--wait", "1.5", "--ho", "s1"]
        expected = path_claims._parse_cli_args_python(argv)
        self.assertEqual("ok", expected["status"])
        self.assertEqual(["src/a.py", "src/b.py"], expected["paths"])
        self.assertEqual(60, expected["ttl"])
        self.assertEqual(1.5, expected["wait"])

        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request", return_value=expected
        ) as probe:
            self.assertEqual(expected, path_claims._parse_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "path-claim-cli-parse", {"argv": argv})

        # Forged native reply attempting to mutate holder/paths/ttl is rejected fail-closed.
        for forged in (
            None,
            {**expected, "holder": "attacker"},
            {**expected, "paths": ["."]},
            {**expected, "ttl": True},
        ):
            with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
                path_claims.NativeProbe, "request", return_value=forged
            ):
                self.assertEqual(expected, path_claims._parse_cli_args(argv))

        # Ambiguous prefixes, mutex groups, invalid numbers, and record target semantics.
        with patch.object(path_claims.NativeProbe, "available", return_value=False):
            self.assertEqual("ambiguous_option", path_claims._parse_cli_args(["claim", "--p", "/tmp/p"])["error_kind"])
            self.assertEqual("ambiguous_option", path_claims._parse_cli_args(["status", "--h"])["error_kind"])
            self.assertEqual(
                "mutually_exclusive",
                path_claims._parse_cli_args(["release", "--project", "/tmp/p", "--path", "a.py", "--all"])["error_kind"],
            )
            self.assertEqual(
                "missing_required_group",
                path_claims._parse_cli_args(["release", "--project", "/tmp/p"])["error_kind"],
            )
            self.assertEqual(
                "invalid_int",
                path_claims._parse_cli_args(["claim", "--project", "/tmp/p", "--path", "a.py", "--ttl", "bad"])["error_kind"],
            )
            self.assertEqual(
                "invalid_float",
                path_claims._parse_cli_args(["claim", "--project", "/tmp/p", "--path", "a.py", "--wait", "bad"])["error_kind"],
            )
            rec = path_claims._parse_cli_args(["record", "--project", "/tmp/p"])
            self.assertEqual("ok", rec["status"])
            self.assertTrue(rec["record_missing_target"])
            rec_ok = path_claims._parse_cli_args(["record", "--project", "/tmp/p", "--files", "a.ts", "b.ts"])
            self.assertEqual(["a.ts", "b.ts"], rec_ok["files"])
            self.assertFalse(rec_ok["record_missing_target"])

    def test_overlap_classify_native_dispatch_expiry_arbitration_and_forged_rejection(self) -> None:
        # Pair negative control: sibling prefix must not overlap.
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request", return_value={"overlaps": True}
        ):
            self.assertFalse(
                path_claims._classify_claim_overlap_policy("pair", {"first": "src", "second": "src-old"})["overlaps"]
            )

        # Conflicts + expiry cutoff (expires_epoch <= now is expired).
        payload = {
            "claims": [
                {"path": "src/a.py", "holder": "other", "expires_epoch": 100.0},
                {"path": "src/b.py", "holder": "other", "expires_epoch": 200.0},
                {"path": "src/c.py", "holder": "me", "expires_epoch": 200.0},
                {"path": "src-old/d.py", "holder": "other", "expires_epoch": 200.0},
            ],
            "wanted": ["src"],
            "holder": "me",
            "now": 100.0,
        }
        expected = {"active_indices": [1, 2, 3], "expired_indices": [0], "blocking_indices": [1]}
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request", return_value=expected
        ) as probe:
            self.assertEqual(expected, path_claims._classify_claim_overlap_policy("conflicts", payload))
            probe.assert_called_once_with(
                "--completion-probe", "path-claim-overlap-classify", {"mode": "conflicts", **payload}
            )

        # Forged reply hiding blocking claim is rejected fail-closed.
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe,
            "request",
            return_value={"active_indices": [1, 2, 3], "expired_indices": [0], "blocking_indices": []},
        ):
            self.assertEqual(expected, path_claims._classify_claim_overlap_policy("conflicts", payload))

        # Post-write arbitration tiebreak (since, holder) < (started, holder).
        arb_payload = {
            "claims": [
                {"path": "src/a.py", "holder": "alpha", "since": "2026-01-01T00:00:00+00:00"},
                {"path": "src/b.py", "holder": "zulu", "since": "2026-01-01T00:00:00+00:00"},
                {"path": "src/c.py", "holder": "earlier"},
            ],
            "wanted": ["src"],
            "holder": "middle",
            "started": "2026-01-01T00:00:00+00:00",
        }
        with patch.object(path_claims.NativeProbe, "available", return_value=False):
            arb = path_claims._classify_claim_overlap_policy("arbitrate", arb_payload)
        self.assertEqual([0, 1, 2], arb["blocking_indices"])
        self.assertEqual([0, 2], arb["lost_indices"])

        # Release selection separates owned vs refused only for explicit paths.
        rel_payload = {
            "claims": [{"path": "a.py", "holder": "me"}, {"path": "b.py", "holder": "other"}],
            "paths": ["a.py", "b.py"],
            "holder": "me",
        }
        with patch.object(path_claims.NativeProbe, "available", return_value=False):
            rel = path_claims._classify_claim_overlap_policy("release_select", rel_payload)
        self.assertEqual({"owned_indices": [0], "refused_indices": [1]}, rel)

    def test_lease_policy_renewal_scan_row_and_wait_step_fail_closed(self) -> None:
        # Path traversal scan row is rejected even if forged native reply claims valid.
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request", return_value={"valid": True}
        ):
            self.assertFalse(path_claims._validate_scan_row_policy(["../evil.json", 123.0, "{}"]))
            self.assertFalse(path_claims._validate_scan_row_policy(["ok.json", True, "{}"]))

        # Foreign holder renewal is refused even if forged native reply claims allowed.
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe,
            "request",
            return_value={"allowed": True, "action": "renew", "since": "t0", "expires": "t1"},
        ):
            decision = path_claims._lease_renewal_policy("other", "t0", "me", "t1", "t2")
        self.assertFalse(decision["allowed"])
        self.assertEqual("conflict", decision["action"])

        # Same holder renewal preserves original since timestamp.
        expected_renew = {"allowed": True, "action": "renew", "since": "t0", "expires": "t2"}
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request", return_value=expected_renew
        ) as probe:
            self.assertEqual(expected_renew, path_claims._lease_renewal_policy("me", "t0", "me", "t1", "t2"))
            probe.assert_called_once()

        # Wait step handles finite, timed-out, and infinite deadlines.
        with patch.object(path_claims.NativeProbe, "available", return_value=False):
            self.assertEqual(
                {"timed_out": False, "use_native_wait": True, "sleep_seconds": 0.05},
                path_claims._wait_step_policy(100.0, 100.02),
            )
            self.assertEqual(
                {"timed_out": True, "use_native_wait": False, "sleep_seconds": 0.0},
                path_claims._wait_step_policy(100.0, 100.0),
            )
            self.assertEqual(
                {"timed_out": False, "use_native_wait": False, "sleep_seconds": 1.0},
                path_claims._wait_step_policy(100.0, float("inf")),
            )

    def test_report_format_and_end_to_end_claim_release_dispatch(self) -> None:
        claims = [
            {"path": "z.py", "holder": "b", "since": "t2", "expires": "e2"},
            {"path": "a.py", "holder": "a", "since": "t1", "expires": "e1"},
        ]
        expected_status = {
            "exit_code": 0,
            "sorted_indices": [1, 0],
            "lines": [
                "held by a since t1: a.py (expires e1)",
                "held by b since t2: z.py (expires e2)",
            ],
        }
        with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
            path_claims.NativeProbe, "request", return_value=expected_status
        ) as probe:
            self.assertEqual(expected_status, path_claims._format_status_report(claims, False))
            probe.assert_called_once_with(
                "--completion-probe",
                "path-claim-report-format",
                {"mode": "status", "claims": claims, "as_json": False},
            )

        # End-to-end claim & release CLI exercises native policy probes and falls back cleanly on decline.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            seen_ops: list[str] = []

            def _decline(protocol: str, operation: str, payload: dict):
                seen_ops.append(operation)
                return None

            stdout = io.StringIO()
            with patch.object(path_claims.NativeProbe, "available", return_value=True), patch.object(
                path_claims.NativeProbe, "request", side_effect=_decline
            ), redirect_stdout(stdout):
                code = path_claims.main(["claim", "--project", str(project), "--holder", "s1", "--path", "src/a.py"])
                rel_code = path_claims.main(["release", "--project", str(project), "--holder", "s1", "--path", "src/a.py"])
            self.assertEqual(0, code)
            self.assertEqual(0, rel_code)
            self.assertIn("path-claim-cli-parse", seen_ops)
            self.assertIn("path-claim-report-format", seen_ops)
            self.assertIn("path-claim-overlap-classify", seen_ops)
            self.assertIn("claimed by s1: src/a.py", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
