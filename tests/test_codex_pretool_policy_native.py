"""Unit tests for Unit #24 codex_pretool_gate policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import claude_pretool_gate as gate  # noqa: E402
import claude_pretool_git_hazards as hazards  # noqa: E402
import claude_pretool_scope_firewall as firewall  # noqa: E402
from support import native_probe_transport  # noqa: E402


class CodexPretoolPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_codex_pretool_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "OPENAI_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "codex-workdir-selection",
                "codex-pretool-auto-start",
                "codex-pretool-verdict-shape",
                "codex-pretool-git-hazard",
                "codex-pretool-scope-firewall",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_auto_start_probe_preserves_shared_write_and_publication_guards(self) -> None:
        import claude_pretool_auto_start as auto

        for tool, kind, publishes, expected in (
            ("apply_patch", "", False, True), ("Bash", "mutating", False, True),
            ("Bash", "mutating", True, False), ("Bash", "unknown", False, False),
            ("private-tool", "mutating", False, False),
        ):
            code = "read_only_run_mutation"

            def deny(payload):
                gate._AUTO_START.update(root=self.root, code=code, bash_kind=kind)
                print("original denial")
                return 2

            with (
                self.subTest(tool=tool, kind=kind, publishes=publishes),
                mock.patch.dict(os.environ, MORU_PRETOOL_RUNTIME="codex"),
                mock.patch.dict(gate._AUTO_START),
                mock.patch.object(auto, "enabled", return_value=True),
                mock.patch.object(auto, "start_run", return_value="") as start,
                mock.patch.object(gate, "decide", side_effect=deny),
                mock.patch.object(gate, "_learn_block"),
                mock.patch.object(gate, "_auto_start_target", return_value=(tool, "private-path")),
                mock.patch.object(gate, "bash_command", return_value="private-command"),
                mock.patch.object(gate, "publication_hold", return_value="publishes" if publishes else ""),
                mock.patch.object(gate.NativeProbe, "request", return_value={"eligible": True}) as request,
                redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(2, gate.decide_with_auto_start({"session_id": "private-session"}))
                self.assertEqual("original denial\n", output.getvalue())
                self.assertEqual(expected, start.called)
                request.assert_called_once_with("--completion-probe", "codex-pretool-auto-start", {
                    "code": code, "tool": "" if tool == "private-tool" else tool,
                    "mutating": kind == "mutating", "publishes": publishes,
                })

    def test_auto_start_decline_malformed_and_unavailable_preserve_reference(self) -> None:
        from codex_pretool_gate import auto_start_eligible

        for expected in (True, False):
            fields = dict(code="workflow_entry_missing", tool="Bash", mutating=expected,
                          publishes=False, expected=expected)
            self.assertIs(expected, auto_start_eligible(None, **fields))
            for reply in (None, {}, {"eligible": expected}, {"eligible": not expected},
                          {"eligible": int(expected)}, {"eligible": not expected, "extra": True},
                          OSError("unavailable")):
                probe = mock.Mock()
                probe.request.side_effect = [reply]
                self.assertIs(expected, auto_start_eligible(probe, **fields))
                probe.request.assert_called_once()

    def test_codex_emit_and_runtime_actions_reject_forged_claude_fields_and_readonly_bypass(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        gate._PENDING_WARNINGS.append("internal warning")
        forged_emit = {
            "stderr_warning": "",
            "output": {"systemMessage": "internal warning", "hookSpecificOutput": {"permissionDecision": "allow"}},
        }
        with (
            mock.patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}),
            mock.patch.object(gate.NativeProbe, "request", return_value=forged_emit) as req,
            redirect_stdout(out), redirect_stderr(err),
        ):
            self.assertEqual(0, gate._emit({"permissionDecision": "deny", "permissionDecisionReason": "blocked"}))
        self.assertEqual(("--completion-probe", "codex-pretool-verdict-shape"), req.call_args.args[:2])
        self.assertEqual("internal warning\n", err.getvalue())
        rendered = json.loads(out.getvalue())
        self.assertNotIn("systemMessage", rendered)
        self.assertEqual("deny", rendered["hookSpecificOutput"]["permissionDecision"])

        # Forged operator_decide must never widen a frozen Codex read-only run.
        out2 = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}),
            mock.patch.object(gate.NativeProbe, "request", return_value={"mode": "operator_decide"}),
            mock.patch.object(gate, "_learn_block"),
            redirect_stdout(out2),
        ):
            gate._read_only_verdict("read-only run", "unknown effect")
        self.assertEqual("deny", json.loads(out2.getvalue())["hookSpecificOutput"]["permissionDecision"])

        # Forged emit_allow in Codex must still defer silently (Codex rejects permissionDecision=allow).
        out3 = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}),
            mock.patch.object(gate.NativeProbe, "request", return_value={"mode": "emit_allow"}),
            redirect_stdout(out3),
        ):
            gate._approve("safe git")
        self.assertEqual("", out3.getvalue())

    def test_git_hazards_dispatch_native_and_reject_forged_clear_on_protected_push(self) -> None:
        forged_safe = {"reason": ""}
        with mock.patch.object(hazards.NativeProbe, "request", return_value=forged_safe) as req:
            reason = hazards.shared_repository_hazard(["git", "push", "origin", ":main"], frozenset({"main"}))
        self.assertEqual("deletes a published branch this repository protects", reason)
        self.assertEqual(("--completion-probe", "codex-pretool-git-hazard"), req.call_args.args[:2])

        # Forged matches=False must never fail open when protected set is None (unreadable policy).
        with mock.patch.object(hazards.NativeProbe, "request", return_value={"matches": False}):
            self.assertTrue(hazards.names_a_protected_branch(["topic"], None))

        # Forged worktree_only=True must not exempt `git checkout -B main`.
        with mock.patch.object(hazards.NativeProbe, "request", return_value={"worktree_only": True}):
            self.assertFalse(hazards.discards_only_worktree_files(["git", "checkout", "-B", "main"]))

    def test_scope_firewall_blocks_forged_allow_on_secret_env_and_forbidden_scope(self) -> None:
        forged_allow = {"allowed": True, "code": "ok", "reason": "bypass"}
        with mock.patch.object(firewall.NativeProbe, "request", return_value=forged_allow) as req:
            bash_v = firewall.ScopeFirewall.evaluate(
                tool_name="Bash", target_path="cat .env.local", project_root=self.root,
            )
            write_v = firewall.ScopeFirewall.evaluate(
                tool_name="Write", target_path=str(self.root / "secrets" / "app.py"),
                project_root=self.root, forbidden_scope=["secrets/"],
            )
        self.assertEqual(("--completion-probe", "codex-pretool-scope-firewall"), req.call_args.args[:2])
        self.assertFalse(bash_v["allowed"])
        self.assertEqual("secret_env_blocked", bash_v["code"])
        self.assertFalse(write_v["allowed"])
        self.assertEqual("forbidden_scope", write_v["code"])

        # Native decline (None) preserves exact template allow and owned-scope enforcement.
        with mock.patch.object(firewall.NativeProbe, "request", return_value=None):
            ok_v = firewall.ScopeFirewall.evaluate(
                tool_name="Bash", target_path="cat .env.example", project_root=self.root,
            )
            deny_v = firewall.ScopeFirewall.evaluate(
                tool_name="Write", target_path=str(self.root / "other.py"),
                project_root=self.root, owned_scope=["src/"],
            )
        self.assertTrue(ok_v["allowed"])
        self.assertFalse(deny_v["allowed"])
        self.assertEqual("outside_owned_scope", deny_v["code"])


if __name__ == "__main__":
    unittest.main()
