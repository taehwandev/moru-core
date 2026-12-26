from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_statusline
from support import claude_setup, native_probe_transport, statusline
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class ClaudeStatuslinePolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_claude_statusline_policy_ops(self) -> None:
        for op in (
            "claude-statusline-quota",
            "claude-statusline-output",
            "claude-statusline-render-policy",
            "claude-statusline-merge-policy",
            "claude-statusline-cli-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_quota_draw_projects_only_visible_fields_and_normalized_windows(self):
        raw = ('{"model":{"id":" M "},"workspace":{"project_dir":"/here"},"secret":"private",'
               '"rate_limits":[{"kind":"week","percent":90},{"kind":"primary","percent":10},'
               '{"window_minutes":300,"used_percentage":"65","other":"private"}]}')
        op = "claude-statusline-quota"
        with patch.dict(os.environ, {"HOME": "/fixture", "NO_COLOR": "1", "PRIVATE": "hidden"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
            line = statusline.render(raw)
            expected = dict(line=line, write_stdout=True, exit_code=0)
            for reply in (expected, None, OSError(), dict(expected, line="fake"), dict(expected, write_stdout=False)):
                with patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", side_effect=[reply]) as probe, \
                        patch.object(sys, "stdin", io.StringIO(raw)), patch.object(sys, "stdout", io.StringIO()) as out:
                    self.assertEqual(claude_statusline.main([]), 0)
                    self.assertEqual(out.getvalue(), line)
                    probe.assert_called_once_with("--completion-probe", op, {
                        "model": "M", "directory": "/here", "home": "/fixture", "color": False,
                        "windows": [[300, 65.0], [10080, 90.0]],
                    })

    def test_quota_exact_types_and_no_binary_or_unknown_window(self):
        raw = '{"rate_limits":{"primary":{"percent":0}}}'
        expected = dict(line=statusline.render(raw, color=True), write_stdout=True, exit_code=0)
        with patch.object(NativeProbe, "available", return_value=True):
            for reply in (expected.copy(), dict(expected, exit_code=False), dict(expected, extra=True)):
                with patch.object(NativeProbe, "request", return_value=reply):
                    actual = claude_statusline._quota_plan(raw, True, expected)
                    self.assertIs(actual, reply if type(reply["exit_code"]) is int and "extra" not in reply else expected)
        for available, text in ((False, raw), (True, raw.replace("primary", "unknown"))):
            with patch.object(NativeProbe, "available", return_value=available), patch.object(NativeProbe, "request") as probe:
                self.assertIs(claude_statusline._quota_plan(text, True, expected), expected)
                probe.assert_not_called()

    def test_chained_cli_dispatches_only_rendered_parts_and_runs_chain_once(self):
        op = "claude-statusline-output"
        raw = '{"model":{"display_name":"모델"},"other":"private"}\n'
        expected = {"line": "모델  a\nb", "write_stdout": True, "exit_code": 0}
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        for reply in (expected, None, OSError(), dict(expected, line="forged"),
                      dict(expected, write_stdout=False), dict(expected, exit_code=2)):
            with patch.object(claude_statusline, "run_chained", return_value="a\nb") as chain, \
                    patch.object(sys, "stdin", io.StringIO(raw)), patch.object(sys, "stdout", io.StringIO()) as out, \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", side_effect=[reply]) as probe:
                self.assertEqual(0, claude_statusline.main(["--chain=private-command"]))
                chain.assert_called_once_with("private-command", raw)
                self.assertEqual(expected["line"], out.getvalue())
                probe.assert_called_once_with("--completion-probe", op, {"mine": "모델", "chained": "a\nb"})

    def test_output_exact_types_no_chain_and_missing_binary(self):
        op = "claude-statusline-output"
        for available, tail in ((True, ""), (False, "tail")):
            with patch.object(NativeProbe, "available", return_value=available), patch.object(NativeProbe, "request") as probe:
                self.assertEqual(tail, statusline._chained_output_plan(op, "", tail)["line"])
                probe.assert_not_called()
        expected = {"line": "tail", "write_stdout": True, "exit_code": 0}
        for reply in (dict(expected, exit_code=False), dict(expected, write_stdout=1), dict(expected, extra=True)):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request", return_value=reply):
                result = statusline._chained_output_plan(op, "", "tail")
                self.assertEqual(expected, result)
                self.assertIs(result["write_stdout"], True)
                self.assertIs(type(result["exit_code"]), int)

    def test_render_policy_composes_segments_and_rejects_forgeries(self) -> None:
        payload = {
            "payload_text": '{"model":{"display_name":"Claude Opus"},"cwd":"/nowhere","rate_limits":{"five_hour":{"used_percentage":65}}}',
            "home": "/home/someone",
            "color": False,
            "chained_output": "theirs",
        }
        expected = claude_statusline._render_policy(payload, native=False)
        self.assertEqual(expected["mine"], "Claude Opus · /nowhere · 5h ██▊░░░░░  35%")
        self.assertEqual(expected["line"], "Claude Opus · /nowhere · 5h ██▊░░░░░  35%  theirs")

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(claude_statusline._render_policy(payload), expected)
            req.assert_called_once_with("--completion-probe", "claude-statusline-render-policy", payload)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"mine": "forged", "line": "forged"}),
        ):
            self.assertEqual(claude_statusline._render_policy(payload), expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(claude_statusline._render_policy(payload), expected)

    def test_merge_policy_preserves_chain_omits_enabled_and_enforces_vocabulary(self) -> None:
        managed = "MORU_STATUSLINE=1 '/moru/bin/moru-hook' claude-statusline"
        chained_payload = {
            "existing_statusline": {"type": "command", "command": "node spill.mjs --chain 'orca.sh'"},
            "command": "moru statusline",
            "dry_run": False,
        }
        expected = claude_setup._merge_statusline_policy(chained_payload, native=False)
        self.assertEqual(expected["status"], "installed")
        self.assertTrue(expected["should_write"])
        self.assertEqual(
            expected["desired_command"],
            "moru statusline --chain 'node spill.mjs --chain '\\''orca.sh'\\'''",
        )
        # Claude Code's settings entry never includes AGY's "enabled" flag.
        self.assertEqual(
            expected["entry"],
            {"type": "command", "command": expected["desired_command"]},
        )
        self.assertNotIn("enabled", expected["entry"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(claude_setup._merge_statusline_policy(chained_payload), expected)
            req.assert_called_once_with("--completion-probe", "claude-statusline-merge-policy", chained_payload)

        # Reject forged AGY-shaped entry containing "enabled": True.
        forged_enabled = {
            **expected,
            "entry": {**expected["entry"], "enabled": True},
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_enabled),
        ):
            self.assertEqual(claude_setup._merge_statusline_policy(chained_payload), expected)

        dry = claude_setup._merge_statusline_policy(
            {"existing_statusline": None, "command": managed, "dry_run": True}, native=False
        )
        self.assertEqual(dry["status"], "would_update")
        self.assertFalse(dry["should_write"])

        same_payload = {
            "existing_statusline": {"type": "command", "command": f"{managed} --chain 'node spill.mjs'"},
            "command": managed,
            "dry_run": False,
        }
        same = claude_setup._merge_statusline_policy(same_payload, native=False)
        self.assertEqual(same["status"], "ok")
        self.assertFalse(same["should_write"])

        # Reject installer vocabulary drift ("unchanged" is never valid).
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**same, "status": "unchanged"}),
        ):
            self.assertEqual(claude_setup._merge_statusline_policy(same_payload)["status"], "ok")

        # Native decline falls back cleanly to Python reference.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(claude_setup._merge_statusline_policy(same_payload), same)

    def test_cli_policy_parses_chain_flags_defers_errors_and_handles_output_plan(self) -> None:
        for val in ("-", "-1", "-.25", "-٣.٤", "-12\n", "", "printf unused"):
            res = claude_statusline._cli_policy(
                "parse_chain", {"argv": ["--ch", val, "--c=printf final=value"]}, native=False
            )
            self.assertEqual(res, {"parsed": True, "chain": "printf final=value"})

        self.assertEqual(
            claude_statusline._cli_policy("parse_chain", {"argv": ["--chain=--=first"]}, native=False),
            {"parsed": True, "chain": "--=first"},
        )

        for bad in (
            ["--help"],
            ["-h"],
            ["--=first"],
            ["--chain=x", "--he", "--chain"],
            ["--unknown", "--chain=x", "-h"],
            ["--chain=x", "--c", "--help"],
            ["--chain", "--other"],
            ["--cha", "--c=printf ignored"],
            ["--cha"],
            ["--chain", "-1."],
            ["--chain", "-1e3"],
            ["--chain", "-x"],
            ["--chain", "--"],
        ):
            res = claude_statusline._cli_policy("parse_chain", {"argv": bad}, native=False)
            self.assertEqual(res, {"parsed": False, "chain": None}, msg=f"expected argparse deferral for {bad!r}")

        payload = {"argv": ["--c=printf hi"]}
        expected = {"parsed": True, "chain": "printf hi"}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(claude_statusline._cli_policy("parse_chain", payload), expected)
            req.assert_called_once_with(
                "--completion-probe",
                "claude-statusline-cli-policy",
                {"mode": "parse_chain", **payload},
            )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"parsed": True, "chain": "forged"}),
        ):
            self.assertEqual(claude_statusline._cli_policy("parse_chain", payload), expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(claude_statusline._cli_policy("parse_chain", payload), expected)

        self.assertEqual(
            claude_statusline._cli_policy("color_enabled", {"no_color": "1"}, native=False),
            {"color": False},
        )
        self.assertEqual(
            claude_statusline._cli_policy("color_enabled", {"no_color": "  "}, native=False),
            {"color": True},
        )
        self.assertEqual(
            claude_statusline._cli_policy("output_plan", {"line": ""}, native=False),
            {"write_stdout": False, "exit_code": 0},
        )
        self.assertEqual(
            claude_statusline._cli_policy("output_plan", {"line": "Claude · ~/repo"}, native=False),
            {"write_stdout": True, "exit_code": 0},
        )


if __name__ == "__main__":
    unittest.main()
