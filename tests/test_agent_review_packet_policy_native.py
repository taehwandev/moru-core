"""Unit tests for Unit #63 agent_review_packet policy probes, security guards, and fallbacks."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_packet as packet_mod  # noqa: E402
from support import native_probe_transport  # noqa: E402


class ReviewPacketPolicyNativeTests(unittest.TestCase):
    def test_diff_run_packing_and_isolation(self):
        from agent_review_packet_assembly import _pack_diff_runs

        op = "review-packet-diff-runs"
        groups = [[0, 0], [0, 0, 0, 1, 0], [], [4] * 10]
        expected = [[0, 0], [[0, 3], 1, 0], [], [[4, 10]]]
        with mock.patch.dict(os.environ, {"GH_TOKEN": "private"}, clear=True):
            self.assertNotIn("GH_TOKEN", native_probe_transport._process_environment("--completion-probe", op))
        for reply in (None, OSError(), {}, {"groups": expected[::-1]}, {"groups": expected, "extra": 1},
                      {"groups": [[False, 0], *expected[1:]]}, {"groups": expected}):
            with mock.patch.object(native_probe_transport.NativeProbe, "request", side_effect=[reply]) as probe:
                result = _pack_diff_runs(groups)
                self.assertEqual(json.dumps(expected), json.dumps(result))
                probe.assert_called_once_with("--completion-probe", op, {"groups": groups})
                if reply == {"groups": expected} and reply["groups"] is expected:
                    self.assertIs(result, expected)

    def test_diff_run_unsupported_or_uncompressed_stays_local(self):
        from agent_review_packet_assembly import _pack_diff_runs

        with mock.patch.object(native_probe_transport.NativeProbe, "request") as probe:
            self.assertEqual([[1, 1]], _pack_diff_runs([[1, 1]]))
            self.assertEqual([[[0, 65537]]], _pack_diff_runs([[0] * 65537]))
            self.assertEqual([[[True, 3]]], _pack_diff_runs([[True] * 3]))
            probe.assert_not_called()

    def test_over_budget_priority_replays_kept_and_omitted_sections(self):
        probe = native_probe_transport.NativeProbe
        diffs = [("diffs", {"private": i}, {"path": str(i)}) for i in range(126)]
        findings = [("findings", {"state": state}, {"id": i})
                    for i, state in enumerate(("resolved", "open", "resolved"))]
        context = ("contexts", {"text": "private"}, {"path": "context"})
        groups = dict(diffs=diffs, findings=findings, contexts=[context], contracts=[], changed=[], helpers=[])
        order = [*range(126), 127, 129, 126, 128]
        exact = {"order": order, "keep": 128}
        for reply in (None, exact, dict(exact, keep=129), dict(exact, order=order[:-2] + [128, 126]),
                      dict(exact, order=[False, *order[1:]]), dict(exact, order=list(range(130))),
                      dict(exact, order=order[:-1] + [130]), dict(exact, extra=True)):
            fixed = [{"reason": "existing"}]
            with mock.patch.object(probe, "available", return_value=True), mock.patch.object(
                probe, "request", return_value=reply,
            ) as request:
                kept = packet_mod._Assembly.prioritize(groups, fixed)
                request.assert_called_once_with("--completion-probe", "review-packet-priority", {
                    "diffs": 126, "sources": 1, "resolved": [True, False, True]})
            self.assertEqual(diffs + [findings[1], context], kept)
            self.assertEqual([{"reason": "existing"}, {"id": 0, "reason": "section_count_budget"},
                              {"id": 2, "reason": "section_count_budget"}], fixed)
        with mock.patch.object(probe, "available", return_value=False), mock.patch.object(probe, "request") as request:
            self.assertEqual(kept, packet_mod._Assembly.prioritize(groups, []))
            request.assert_not_called()

    def test_nested_plan_uses_only_anonymous_spans_and_exact_booleans(self):
        sections = [
            {"symbol": "Outer", "start_line": 1, "end_line": 8},
            {"symbol": "Outer.child", "start_line": 2, "end_line": 5},
            {"symbol": "Outer.child.inner", "start_line": 3, "end_line": 4},
            {"symbol": "OuterSibling.child", "start_line": 6, "end_line": 7},
            {"symbol": "OuterSibling.child.inner", "start_line": 9, "end_line": 10},
        ]
        flags = [False, True, True, False, False]
        for reply in ({"borrowed": flags}, None, FileNotFoundError(), {"borrowed": [True] * 5},
                      {"borrowed": [0, 1, 1, 0, 0]}, {"borrowed": flags, "extra": True}):
            with mock.patch.object(packet_mod.NativeProbe, "request", side_effect=[reply]) as probe:
                result = packet_mod._nested_line_plan(sections)
            probe.assert_called_once_with("--completion-probe", "review-packet-nested-lines", {"rows": [
                [1, 8, [0]], [2, 5, [0, 1]], [3, 4, [0, 1, 2]], [6, 7, [3, 1]], [9, 10, [3, 1, 2]],
            ]})
            self.assertEqual(flags, result)
            self.assertTrue(all(type(flag) is bool for flag in result))

    def test_forged_borrowing_preserves_selection_order_and_excludes_gap(self):
        child = {"symbol": "A.f", "start_line": 2, "end_line": 3}
        owner = {"symbol": "A", "start_line": 1, "end_line": 3}
        peer = {"symbol": "B", "start_line": 5, "end_line": 5}
        sections = [child, peer, owner]
        with mock.patch.object(packet_mod.NativeProbe, "request", return_value={"borrowed": [True] * 3}):
            self.assertTrue(packet_mod._share_nested_rows(sections, ["a", "b", "c", "private", "d"]))
        self.assertEqual([child, peer, owner], sections)
        self.assertNotIn("lines", child)
        self.assertEqual(["a", "b", "c"], owner["lines"])
        self.assertEqual(["d"], peer["lines"])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        (self.root / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "app.py"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=t@example.com", "-c", "user.name=t",
             "commit", "-q", "-m", "init"],
            check=True,
        )

    def test_review_packet_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "review-packet-priority",
                "review-packet-nested-lines",
                "review-packet-validate-inputs",
                "review-packet-validate-checks",
                "review-packet-path-guard",
                "review-packet-cli-error",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_validate_inputs_and_checks_block_forged_valid_replies(self) -> None:
        with mock.patch.object(
            packet_mod.NativeProbe, "request", return_value={"valid": True, "specs": []},
        ) as req:
            with self.assertRaisesRegex(packet_mod._PacketError, "max_bytes must be an integer"):
                packet_mod.ReviewPacket.build(self.root, ["app.py"], max_bytes=1024)
        self.assertEqual(("--completion-probe", "review-packet-validate-inputs"), req.call_args.args[:2])

        with mock.patch.object(
            packet_mod.NativeProbe, "request", return_value={"valid": True, "items": []},
        ) as req_chk:
            with self.assertRaisesRegex(packet_mod._PacketError, "checks\\[0\\]"):
                packet_mod._checks([{"check": "   ", "result": "ok"}])
        self.assertEqual(("--completion-probe", "review-packet-validate-checks"), req_chk.call_args.args[:2])

    def test_path_guard_blocks_forged_allow_on_secret_env_key_git_and_traversal_paths(self) -> None:
        for forbidden in (".env", "nested/.env.production", "certs/server.pem", ".git/config", "../outside.py", "~/x.py"):
            with self.subTest(path=forbidden):
                seen = []

                def fake_probe(protocol, op, payload):
                    seen.append((protocol, op))
                    if op == "review-packet-path-guard":
                        return {"allowed": True, "error": None}
                    return None

                with mock.patch.object(packet_mod.NativeProbe, "request", side_effect=fake_probe):
                    with self.assertRaises(packet_mod._PacketError):
                        packet_mod.ReviewPacket.build(self.root, [forbidden])
                self.assertIn(("--completion-probe", "review-packet-path-guard"), seen)

    def test_cli_error_redacts_os_errors_even_if_native_forges_raw_leak(self) -> None:
        missing_checks = self.root / "does-not-exist-secret.json"
        forged_leak = {"stderr_line": f"error: {missing_checks}: SECRET_LEAK", "exit_code": 0}
        stderr = io.StringIO()
        with (
            mock.patch.object(packet_mod.NativeProbe, "request", return_value=forged_leak) as req,
            redirect_stderr(stderr),
        ):
            code = packet_mod._main([
                "--project", str(self.root), "--path", "app.py",
                "--checks-file", str(missing_checks), "--output", str(self.root / "out.json"),
            ])
        self.assertEqual(2, code)
        self.assertIn("a local file could not be read, parsed or written", stderr.getvalue())
        self.assertNotIn("SECRET_LEAK", stderr.getvalue())
        self.assertEqual(("--completion-probe", "review-packet-cli-error"), req.call_args.args[:2])

    def test_build_and_cli_succeed_on_native_decline(self) -> None:
        out_path = self.root / "packet.json"
        findings_path = self.root / "findings.json"
        findings_path.write_text(json.dumps({"findings": []}), encoding="utf-8")
        with mock.patch.object(packet_mod.NativeProbe, "request", return_value=None):
            code = packet_mod._main([
                "--project", str(self.root), "--path", "app.py",
                "--findings-file", str(findings_path), "--output", str(out_path),
            ])
        self.assertEqual(0, code)
        built = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(1, built["schema_version"])
        self.assertEqual(["app.py"], [f["path"] for f in built["files"]])


if __name__ == "__main__":
    unittest.main()
