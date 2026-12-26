#!/usr/bin/env python3
"""Tests (including negative controls) for opt-in ScopeFirewall pretool gate."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.claude_pretool_scope_firewall import ScopeFirewall
from tests.test_claude_pretool_gate import (
    STATE_HOME_ENV,
    _decide,
    _decision_of,
    _opt_in_project,
    _reason,
    _write_preflight,
    gate,
)
# The gate imports this module by its bare name, which is a different class object.
import claude_pretool_scope_firewall as gate_firewall
from support import native_probe_transport

PROBE = "support.native_probe_transport.NativeProbe.request"
SCRIPT = Path(gate_firewall.__file__)


class TestClaudeScopeDenial(unittest.TestCase):
    def test_literal_prefix_fallback_is_exact_and_isolated(self):
        op = "claude-scope-prefix"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(set(native_probe_transport._process_environment("--completion-probe", op)),
                             {"HOME", "MORU_HOME"})
        with tempfile.TemporaryDirectory() as tmp:
            def evaluate(path):
                return ScopeFirewall.evaluate(tool_name="Edit", target_path=path, project_root=Path(tmp),
                                              owned_scope=[" ./src/ "], forbidden_scope=["/src/private"])

            for path, code in (("src/private/a", "forbidden_scope"), ("src/private", "forbidden_scope"),
                               ("src/private2/a", "ok"), ("src2/a", "outside_owned_scope")):
                with patch(PROBE, side_effect=FileNotFoundError):
                    expected = evaluate(path)
                self.assertEqual(expected["code"], code)
                with patch(PROBE, side_effect=[None, expected]) as probe:
                    self.assertIs(evaluate(path), expected)
                    self.assertEqual(probe.call_args.args, ("--completion-probe", op, {
                        "path": path, "owned": ["src/"], "forbidden": ["src/private"],
                    }))
                for reply in (None, {}, dict(expected, allowed=not expected["allowed"]),
                              dict(expected, allowed=int(expected["allowed"])),
                              dict(expected, extra=True), dict(expected, reason="forged")):
                    with patch(PROBE, side_effect=[None, reply]):
                        result = evaluate(path)
                    self.assertEqual(result, expected)
                    self.assertIsNot(result, reply)

    def test_only_exact_line_is_used(self) -> None:
        reason = '범위\n"outside"'
        line = ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", '
                '"permissionDecision": "deny", "permissionDecisionReason": "범위\\n\\"outside\\""}}')
        for reply in ({"line": line}, None, {}, {"line": False}, [line],
                      {"line": line, "extra": True}, {"line": line.replace("deny", "allow")},
                      {"line": line + "\n"}, {"line": line.replace("outside", "inside")}):
            with self.subTest(reply=reply), patch(PROBE, return_value=reply) as probe, patch("builtins.print") as emit:
                gate_firewall._emit_deny(reason)
                probe.assert_called_once_with("--completion-probe", "claude-scope-denial", {"reason": reason})
                emit.assert_called_once_with(line)
                self.assertEqual(emit.call_args.args[0] is line, reply == {"line": line})
        with patch(PROBE, side_effect=FileNotFoundError), patch("builtins.print") as emit:
            gate_firewall._emit_deny(reason)
            emit.assert_called_once_with(line)

    def test_denial_environment_is_isolated(self) -> None:
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_VALUE": "fixture"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "claude-scope-denial")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})


class TestClaudePretoolScopeFirewall(unittest.TestCase):
    def test_negative_controls_block_secrets_dotdirs_escapes_and_out_of_scope_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Negative control 1: reading .env must be denied.
            env_read = ScopeFirewall.evaluate(
                tool_name="Read",
                target_path=str(root / ".env"),
                project_root=root,
            )
            self.assertFalse(env_read["allowed"])
            self.assertEqual(env_read["code"], "secret_env_blocked")

            # Negative control 2: writing .env.local must be denied.
            env_local = ScopeFirewall.evaluate(
                tool_name="Write",
                target_path=".env.local",
                project_root=root,
                owned_scope=[".env.local"],
            )
            self.assertFalse(env_local["allowed"])
            self.assertEqual(env_local["code"], "secret_env_blocked")

            # Negative control 3: path traversal escaping repo root must be denied.
            escape = ScopeFirewall.evaluate(
                tool_name="Read",
                target_path="../outside-secret.txt",
                project_root=root,
            )
            self.assertFalse(escape["allowed"])
            self.assertEqual(escape["code"], "outside_repo")

            # Negative control 4: writing outside owned_scope must be denied.
            outside_owned = ScopeFirewall.evaluate(
                tool_name="Edit",
                target_path="src/billing/charge.py",
                project_root=root,
                owned_scope=["src/auth/*.py"],
            )
            self.assertFalse(outside_owned["allowed"])
            self.assertEqual(outside_owned["code"], "outside_owned_scope")

            # Negative control 5: dot-prefixed forbidden_scope (.github/, .moru/) must not be stripped.
            dot_forbidden = ScopeFirewall.evaluate(
                tool_name="Write",
                target_path=".github/workflows/ci.yml",
                project_root=root,
                owned_scope=["**"],
                forbidden_scope=[".github/", ".moru/"],
            )
            self.assertFalse(dot_forbidden["allowed"])
            self.assertEqual(dot_forbidden["code"], "forbidden_scope")

            # Negative control 6: Bash command reading .env must be denied.
            bash_env = ScopeFirewall.evaluate(
                tool_name="Bash",
                target_path="cat .env",
                project_root=root,
            )
            self.assertFalse(bash_env["allowed"])
            self.assertEqual(bash_env["code"], "secret_env_blocked")

    def test_positive_controls_allow_in_scope_writes_rules_reads_and_safe_env_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            rules = base / "moru-core"
            root.mkdir()
            rules.mkdir()

            ok_write = ScopeFirewall.evaluate(
                tool_name="Edit",
                target_path="src/auth/login.py",
                project_root=root,
                owned_scope=["src/auth/*.py"],
                forbidden_scope=["src/billing/*.py"],
            )
            self.assertTrue(ok_write["allowed"])

            ok_template = ScopeFirewall.evaluate(
                tool_name="Read",
                target_path=".env.example",
                project_root=root,
            )
            self.assertTrue(ok_template["allowed"])

            ok_rules_read = ScopeFirewall.evaluate(
                tool_name="Read",
                target_path=str(rules / "common/skills/agent-operating-skill/SKILL.md"),
                project_root=root,
                rules_root=rules,
            )
            self.assertTrue(ok_rules_read["allowed"])
            self.assertEqual(ok_rules_read["code"], "ok_rules_read")


class TestClaudePretoolGateScopeFirewallOptIn(unittest.TestCase):
    def _base_env(self, tmp: str) -> dict[str, str]:
        return {
            "MORU_PRETOOL_RUNTIME": "claude",
            STATE_HOME_ENV: str(Path(tmp) / "state"),
            "MORU_SCOPE_FIREWALL": "",
            "MORU_OWNED_SCOPE": "",
            "MORU_FORBIDDEN_SCOPE": "",
            "MORU_PROJECT_ROOT": "",
            "MORU_RULES_ROOT": "",
        }

    def test_bash_firewall_checks_entire_command_only_for_exact_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            (project / "src").mkdir()
            for name in (".env", "src/.env.local", ".env.example", "notes.txt"):
                (project / name).touch()
            for flag in ("1", "0", "", " 1 "):
                env = {**self._base_env(tmp), "MORU_SCOPE_FIREWALL": flag}
                for command in ("cat .env", "cat 'src/.env.local'", "rg --files | rg '.env'",
                                "cat .env.example", "cat notes.txt"):
                    payload = {"tool_name": "Bash", "cwd": str(project), "session_id": "fw-bash",
                               "tool_input": {"command": command}}
                    with self.subTest(flag=flag, command=command), patch.dict(os.environ, env):
                        code, out = _decide(payload)
                        self.assertEqual(0, code)
                        if flag == "1" and command not in ("cat .env.example", "cat notes.txt"):
                            self.assertEqual("deny", _decision_of(out))
                            self.assertIn("secret .env file", _reason(out))
                        else:
                            self.assertEqual("allow", _decision_of(out))

    def test_opt_in_denies_out_of_scope_and_secret_env_writes_through_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "fw-deny", runtime="claude")

            out_of_scope_payload = {
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": "fw-deny",
                "tool_input": {"file_path": str(project / "src/billing/charge.py")},
            }
            env_file_payload = {
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": "fw-deny",
                "tool_input": {"file_path": str(project / ".env")},
            }
            env = {
                **self._base_env(tmp),
                "MORU_SCOPE_FIREWALL": "1",
                "MORU_OWNED_SCOPE": "src/auth/*.py",
            }
            with patch.dict(os.environ, env, clear=False):
                code_scope, out_scope = _decide(out_of_scope_payload)
                code_env, out_env = _decide(env_file_payload)

            self.assertEqual(0, code_scope)
            self.assertEqual("deny", _decision_of(out_scope))
            self.assertIn("outside worker owned_scope", _reason(out_scope))

            self.assertEqual(0, code_env)
            self.assertEqual("deny", _decision_of(out_env))
            self.assertIn("secret env file", _reason(out_env))

    def test_negative_control_unset_or_non_one_matches_baseline_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "fw-off", runtime="claude")

            payloads = [
                {
                    "tool_name": "Write",
                    "cwd": str(project),
                    "session_id": "fw-off",
                    "tool_input": {"file_path": str(project / "src/billing/charge.py")},
                },
                {
                    "tool_name": "Write",
                    "cwd": str(project),
                    "session_id": "fw-off",
                    "tool_input": {"file_path": str(project / ".env")},
                },
            ]
            clean_env = {**self._base_env(tmp), "MORU_OWNED_SCOPE": "src/auth/*.py"}
            clean_env.pop("MORU_SCOPE_FIREWALL", None)

            with patch.object(gate_firewall.ScopeFirewall, "evaluate_batch", return_value=[]) as evaluate:
                with patch.dict(os.environ, clean_env, clear=False):
                    os.environ.pop("MORU_SCOPE_FIREWALL", None)
                    unset_results = [_decide(p) for p in payloads]
                with patch.dict(os.environ, {**clean_env, "MORU_SCOPE_FIREWALL": "0"}, clear=False):
                    zero_results = [_decide(p) for p in payloads]
                evaluate.assert_not_called()
                # Prove the patch observes the class that the gate really uses.
                with patch.dict(os.environ, {**clean_env, "MORU_SCOPE_FIREWALL": "1"}, clear=False):
                    _decide(payloads[0])
                evaluate.assert_called_once()

            self.assertEqual(unset_results, zero_results)
            for code, out in unset_results:
                self.assertEqual(0, code)
                self.assertEqual("allow", _decision_of(out))

    def test_allowed_write_passes_with_firewall_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _write_preflight(project, "fw-allow", runtime="claude")

            payload = {
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": "fw-allow",
                "tool_input": {"file_path": str(project / "src/auth/login.py")},
            }
            env = {
                **self._base_env(tmp),
                "MORU_SCOPE_FIREWALL": "1",
                "MORU_OWNED_SCOPE": "src/auth/*.py",
            }
            with patch.dict(os.environ, env, clear=False):
                code, out = _decide(payload)

            self.assertEqual(0, code)
            self.assertEqual("allow", _decision_of(out))

    def test_existing_gate_denial_is_not_weakened_when_firewall_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            # No preflight recorded: existing gate must still deny before firewall allows.
            payload = {
                "tool_name": "Write",
                "cwd": str(project),
                "session_id": "fw-no-start",
                "tool_input": {"file_path": str(project / "src/auth/login.py")},
            }
            env = {
                **self._base_env(tmp),
                "MORU_SCOPE_FIREWALL": "1",
                "MORU_OWNED_SCOPE": "src/auth/*.py",
            }
            with patch.dict(os.environ, env, clear=False):
                code, out = _decide(payload)

            self.assertEqual(0, code)
            self.assertEqual("deny", _decision_of(out))
            parsed = json.loads(out)
            self.assertIn("start", parsed["hookSpecificOutput"]["permissionDecisionReason"].lower())

    def test_patch_targets_share_one_native_request_and_its_denial_reaches_the_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            names = ("src/auth/a.py", "src/billing/b.py", "src/auth/c.py")
            body = "\n".join(["*** Begin Patch", *(f"*** Add File: {name}\n+x" for name in names), "*** End Patch"])
            payload = {"tool_name": "apply_patch", "cwd": str(project), "session_id": "fw-patch",
                       "tool_input": {"input": body}}
            env = {**self._base_env(tmp), "MORU_SCOPE_FIREWALL": "1", "MORU_OWNED_SCOPE": "src/auth/*.py"}
            replies = {
                "native": {"verdicts": [{"code": "ok", "path": names[0]},
                                        {"code": "outside_owned_scope", "path": names[1]}]},
                "declined": None,
            }
            outputs = {}
            for label, reply in replies.items():
                requests = []

                def answer(protocol, operation, request, **_):
                    if operation != "scope-firewall-verdicts":
                        return None
                    requests.append(request)
                    return reply

                with patch.dict(os.environ, env, clear=False), patch(PROBE, side_effect=answer):
                    outputs[label] = gate._scope_firewall_denial(payload)
                self.assertEqual(1, len(requests), label)
                self.assertEqual([["Edit", str(project.resolve() / name)] for name in names], requests[0]["checks"])
            expected = ("Write falls outside worker owned_scope: src/billing/b.py",
                        "scope_firewall_outside_owned_scope")
            self.assertEqual({"native": expected, "declined": expected}, outputs)


class TestScopeFirewallNativeVerdicts(unittest.TestCase):
    """Rust resolves the path. Python keeps every name rule and all failure behavior."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        self.rules = self.root.parent / "rules"
        self.root.mkdir()
        self.rules.mkdir()
        (self.root / "linked").symlink_to(self.rules)
        (self.root / "notes.txt").symlink_to(".env")
        self.scope = {"project_root": self.root, "rules_root": self.rules,
                      "owned_scope": [" ./src/auth/ ", "docs/[ab]*.md"], "forbidden_scope": ["src/auth/gen"]}

    def test_native_codes_reproduce_every_reference_verdict(self) -> None:
        cases = (
            ("Edit", "src/auth/a.py", "ok", "src/auth/a.py"),
            ("Write", "docs/b/guide.md", "ok", "docs/b/guide.md"),
            ("NotebookEdit", "docs/c.md", "outside_owned_scope", "docs/c.md"),
            ("MultiEdit", "src/auth/gen/x.py", "forbidden_scope", "src/auth/gen/x.py"),
            ("Edit", "src/authority.py", "outside_owned_scope", "src/authority.py"),
            ("Write", "linked/a.md", "outside_repo", None),
            ("Read", "linked/a.md", "ok_rules_read", "a.md"),
            ("Read", "linked/.env", "outside_repo", None),
            ("Read", "notes.txt", "secret_env_blocked", ".env"),
            ("Read", "missing/../src/.ENV.Local", "secret_env_blocked", "src/.ENV.Local"),
            ("Read", ".env.example", "ok", ".env.example"),
            ("Glob", ".", "ok", "."),
            ("Grep", "../outside", "outside_repo", None),
            ("Edit", "", "invalid_path", None),
            ("Edit", "a\0b", "invalid_path", None),
        )
        for tool, target, code, path in cases:
            with self.subTest(tool=tool, target=target):
                with patch(PROBE, return_value=None):
                    expected = ScopeFirewall.evaluate(tool_name=tool, target_path=target, **self.scope)
                self.assertEqual(code, expected["code"])
                with patch(PROBE, return_value={"verdicts": [{"code": code, "path": path}]}) as probe, \
                        patch.object(ScopeFirewall, "_local_verdict", side_effect=AssertionError("native reply unused")):
                    actual = ScopeFirewall.evaluate(tool_name=tool, target_path=target, **self.scope)
                self.assertEqual(expected, actual)
                probe.assert_called_once_with("--completion-probe", "scope-firewall-verdicts", {
                    "root": str(self.root), "rules_root": str(self.rules),
                    "owned": [" ./src/auth/ ", "docs/[ab]*.md"], "forbidden": ["src/auth/gen"],
                    "checks": [[tool, target]],
                })

    def test_replies_that_would_clear_a_denial_select_the_reference(self) -> None:
        row = lambda code, path: {"code": code, "path": path}  # noqa: E731
        cases = (
            ("Read", ".env", [row("ok", ".env")]),
            ("Read", ".env", [row("ok_rules_read", ".env")]),
            ("Write", "src/auth/gen/x.py", [row("ok", "src/auth/gen/x.py")]),
            ("Write", "src/billing/b.py", [row("ok", "src/billing/b.py")]),
            ("Write", "src/billing/b.py", [row("ok_rules_read", "src/billing/b.py")]),
            ("Write", "../x.py", [row("ok", "src/auth/../../x.py")]),
            ("Read", "../x.py", [row("ok", "/x.py")]),
            ("Read", "../x.py", [row("ok", None)]),
            ("Read", "../x.py", [row("ok", "")]),
            ("Read", "../x.py", [row("ok", True)]),
            ("Edit", "", [row("ok", "src/auth/a.py")]),
            ("Write", "src/billing/b.py", []),
            ("Write", "src/billing/b.py", [{"code": "ok"}]),
            ("Write", "src/billing/b.py", [{**row("ok", "src/auth/a.py"), "allowed": True}]),
            ("Write", "src/billing/b.py", [row("ok", "src/auth/a.py")] * 2),
        )
        for tool, target, rows in cases:
            with self.subTest(tool=tool, target=target, rows=rows):
                with patch(PROBE, return_value=None):
                    expected = ScopeFirewall.evaluate(tool_name=tool, target_path=target, **self.scope)
                self.assertFalse(expected["allowed"])
                with patch(PROBE, return_value={"verdicts": rows}):
                    self.assertEqual(
                        expected, ScopeFirewall.evaluate(tool_name=tool, target_path=target, **self.scope))

    def test_declined_or_broken_probes_keep_the_reference_verdict(self) -> None:
        def denied() -> bool:
            verdict = ScopeFirewall.evaluate(tool_name="Edit", target_path="src/billing/b.py", **self.scope)
            return verdict["code"] == "outside_owned_scope"

        for reply in (None, {}, [], {"verdicts": None}, {"verdicts": [], "extra": 1}, {"verdicts": ["ok"]}):
            with self.subTest(reply=reply), patch(PROBE, return_value=reply):
                self.assertTrue(denied())
        for error in (OSError("spawn"), ValueError("json"), RuntimeError("home")):
            with self.subTest(error=error), patch(PROBE, side_effect=error):
                self.assertTrue(denied())
        with patch.dict(sys.modules, {"support.native_probe_transport": None}):
            self.assertTrue(denied())

    def test_batches_accept_an_early_stop_only_at_a_denial(self) -> None:
        checks = [("Edit", "src/auth/a.py"), ("Edit", "src/billing/b.py"), ("Edit", "src/auth/c.py")]
        ok, denied, last = ({"code": "ok", "path": "src/auth/a.py"},
                            {"code": "outside_owned_scope", "path": "src/billing/b.py"},
                            {"code": "ok", "path": "src/auth/c.py"})
        for rows, native in (([ok, denied], True), ([ok], False), ([ok, denied, last], False)):
            with self.subTest(rows=len(rows)), patch(PROBE, return_value={"verdicts": rows}) as probe, \
                    patch.object(ScopeFirewall, "_local_verdict", wraps=ScopeFirewall._local_verdict) as local:
                verdicts = ScopeFirewall.evaluate_batch(checks, **self.scope)
                self.assertEqual(["ok", "outside_owned_scope"], [verdict["code"] for verdict in verdicts])
                probe.assert_called_once()
                self.assertEqual(0 if native else 2, local.call_count)
        with patch(PROBE) as probe:
            self.assertEqual([], ScopeFirewall.evaluate_batch([], **self.scope))
        probe.assert_not_called()

    def test_text_only_and_unknown_tools_never_start_a_process(self) -> None:
        with patch(PROBE) as probe:
            for tool, target, code in (("Bash", "cat .env", "secret_env_blocked"), ("Bash", "cat .env.example", "ok"),
                                       ("Other", ".env", "secret_env_blocked")):
                self.assertEqual(
                    code, ScopeFirewall.evaluate(tool_name=tool, target_path=target, **self.scope)["code"])
        probe.assert_not_called()

    def test_probe_environment_omits_credentials(self) -> None:
        with patch.dict(os.environ, {"FIXTURE_API_KEY": "fixture"}):
            env = native_probe_transport._process_environment("--completion-probe", "scope-firewall-verdicts")
        self.assertTrue(env is None or "FIXTURE_API_KEY" not in env)

    def test_direct_hook_keeps_its_streams_and_exit_code_without_a_native_binary(self) -> None:
        def hook(payload: str, **extra: str) -> tuple[int, str, str]:
            env = {"PATH": os.environ["PATH"], "HOME": str(self.root.parent), "MORU_SCOPE_FIREWALL": "1",
                   "MORU_PROJECT_ROOT": str(self.root), "MORU_OWNED_SCOPE": "src/auth/*.py", **extra}
            done = subprocess.run([sys.executable, "-B", str(SCRIPT)], input=payload, capture_output=True,
                                  text=True, env=env, timeout=60)
            return done.returncode, done.stdout, done.stderr

        def deny(reason: str) -> str:
            return json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason,
            }}) + "\n"

        def call(tool: str, **fields: str) -> str:
            return json.dumps({"tool_name": tool, "tool_input": fields})

        outside = "Write falls outside worker owned_scope: src/billing/b.py"
        for payload, expected in (
            (call("Write", file_path="src/auth/a.py"), ""),
            (call("Write", file_path="src/billing/b.py"), deny(outside)),
            (call("Read", path="../x"), deny("Path escapes bound project root: ../x")),
            (call("Write"), ""),
            ("{", deny("Scope firewall fail-closed: malformed PreToolUse JSON payload")),
            ("[]", deny("Scope firewall fail-closed: non-object PreToolUse payload")),
        ):
            with self.subTest(payload=payload):
                self.assertEqual((0, expected, ""), hook(payload))
        self.assertEqual((0, "", ""), hook(call("Read", file_path=".env"), MORU_SCOPE_FIREWALL="0"))


if __name__ == "__main__":
    unittest.main()
