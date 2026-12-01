#!/usr/bin/env python3
"""Tests (including negative controls) for opt-in ScopeFirewall pretool gate."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.claude_pretool_scope_firewall import ScopeFirewall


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


if __name__ == "__main__":
    unittest.main()
