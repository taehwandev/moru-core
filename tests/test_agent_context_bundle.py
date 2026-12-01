#!/usr/bin/env python3
"""Tests for read-only Context Bundle compiler (lead and 2nd-stage subagent slice)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.agent_context_bundle import ContextBundleCompiler, MAX_MEMORY_CHARS, MAX_MEMORY_ITEMS


class TestAgentContextBundle(unittest.TestCase):
    def test_enforces_memory_item_and_char_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            records = [
                {"id": f"m{i}", "review_on": "2027-01-01", "summary": f"auth token cache pitfall {i} " + ("x" * 450)}
                for i in range(6)
            ]
            (moru / "project-memory.json").write_text(json.dumps({"records": records}), encoding="utf-8")

            bundle = ContextBundleCompiler.compile(
                root,
                route="bugfix",
                required_docs=["common/skills/agent-operating-skill/SKILL.md"],
                query="auth cache",
            )
            self.assertEqual(bundle["stage"], "lead_pre_execution")
            self.assertLessEqual(len(bundle["project_memory"]), MAX_MEMORY_ITEMS)
            total_chars = sum(len(item["summary"]) for item in bundle["project_memory"])
            self.assertLessEqual(total_chars, MAX_MEMORY_CHARS)

    def test_compiles_subagent_slice_from_delegation_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moru = root / ".moru"
            moru.mkdir()
            plan = {
                "schema_version": 1,
                "mode": "parallel",
                "workers": [
                    {
                        "id": "worker-a",
                        "role": "builder",
                        "owned_scope": ["src/auth/*.py"],
                        "forbidden_scope": ["src/billing/*.py"],
                        "isolation": "worktree",
                        "contract": "Implement token refresh only",
                        "acceptance": ["unit tests pass"],
                        "verification": ["python3 -m unittest tests/test_auth.py"],
                    }
                ],
            }
            (moru / "agent-delegation-plan.json").write_text(json.dumps(plan), encoding="utf-8")

            bundle = ContextBundleCompiler.compile(root, route="feature", worker_id="worker-a")
            self.assertEqual(bundle["stage"], "subagent_slice")
            self.assertIsNotNone(bundle["worker_slice"])
            self.assertEqual(bundle["worker_slice"]["owned_scope"], ["src/auth/*.py"])
            self.assertEqual(bundle["worker_slice"]["forbidden_scope"], ["src/billing/*.py"])


if __name__ == "__main__":
    unittest.main()
