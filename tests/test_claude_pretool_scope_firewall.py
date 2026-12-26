#!/usr/bin/env python3
"""Tests (including negative controls) for opt-in ScopeFirewall pretool gate."""

from __future__ import annotations

import json
import os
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
)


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

            with patch.dict(os.environ, clean_env, clear=False), patch.object(
                ScopeFirewall, "evaluate", side_effect=AssertionError("firewall must not run when unset")
            ):
                os.environ.pop("MORU_SCOPE_FIREWALL", None)
                unset_results = [_decide(p) for p in payloads]

            with patch.dict(os.environ, {**clean_env, "MORU_SCOPE_FIREWALL": "0"}, clear=False), patch.object(
                ScopeFirewall, "evaluate", side_effect=AssertionError("firewall must not run when 0")
            ):
                zero_results = [_decide(p) for p in payloads]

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


if __name__ == "__main__":
    unittest.main()
