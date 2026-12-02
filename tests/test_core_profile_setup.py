"""Unit tests for setup --profile core checklist and Claude env installation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from support.core_profile_setup import (  # noqa: E402
    CHECKLIST_BEGIN,
    CHECKLIST_END,
    PROFILE_ENV_KEY,
    configure_claude_workflow_profile,
    install_core_checklist,
)
from support.setup_agent_hooks_impl import _argument_parser  # noqa: E402


class CoreProfileSetupTests(unittest.TestCase):
    def test_install_core_checklist_creates_updates_and_preserves_repo_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "proj"
            project.mkdir()

            # Dry run reports missing without writing
            dry = install_core_checklist(project, REPO_ROOT, dry_run=True)
            self.assertEqual(dry["status"], "missing")
            self.assertFalse((project / "AGENTS.md").exists())

            # Install creates AGENTS.md with stripped frontmatter
            installed = install_core_checklist(project, REPO_ROOT, dry_run=False)
            self.assertEqual(installed["status"], "installed")
            content = (project / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(CHECKLIST_BEGIN, content)
            self.assertIn(CHECKLIST_END, content)
            self.assertNotIn("keyflow_id:", content)

            # Idempotent rerun reports ok
            again = install_core_checklist(project, REPO_ROOT, dry_run=False)
            self.assertEqual(again["status"], "ok")

            # Replaces legacy managed routing block while preserving repo-owned sections
            (project / "AGENTS.md").write_text(
                "<!-- BEGIN MANAGED MORU CORE ROUTING -->\nold verbose routing\n<!-- END MANAGED MORU CORE ROUTING -->\n\n# Repo Owned\nKeep this section.\n",
                encoding="utf-8",
            )
            migrated = install_core_checklist(project, REPO_ROOT, dry_run=False)
            self.assertEqual(migrated["status"], "installed")
            updated = (project / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(CHECKLIST_BEGIN, updated)
            self.assertNotIn("old verbose routing", updated)
            self.assertIn("# Repo Owned\nKeep this section.", updated)
            # Preserving MANAGED MORU CORE ROUTING keeps worktree isolation active!
            from claude_worktree_gate import adopts_moru_routing

            self.assertTrue(adopts_moru_routing(project))

    def test_configure_claude_workflow_profile_sets_and_clears_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({"env": {"SPILL_AI_TOOL": "claude"}}), encoding="utf-8")

            dry = configure_claude_workflow_profile(settings, "core", dry_run=True)
            self.assertEqual(dry["status"], "would_update")
            self.assertNotIn(PROFILE_ENV_KEY, json.loads(settings.read_text(encoding="utf-8"))["env"])

            res = configure_claude_workflow_profile(settings, "core", dry_run=False)
            self.assertEqual(res["status"], "installed")
            data = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(data["env"][PROFILE_ENV_KEY], "core")
            self.assertEqual(data["env"]["SPILL_AI_TOOL"], "claude")

            self.assertEqual(
                configure_claude_workflow_profile(settings, "core", dry_run=False)["status"],
                "ok",
            )

            cleared = configure_claude_workflow_profile(settings, "standard", dry_run=False)
            self.assertEqual(cleared["status"], "installed")
            data_after = json.loads(settings.read_text(encoding="utf-8"))
            self.assertNotIn(PROFILE_ENV_KEY, data_after["env"])
            self.assertEqual(data_after["env"]["SPILL_AI_TOOL"], "claude")

    def test_setup_cli_accepts_profile_flag(self) -> None:
        parser = _argument_parser()
        self.assertIsNone(parser.parse_args([]).profile)
        self.assertEqual(parser.parse_args(["--profile", "core"]).profile, "core")
        self.assertEqual(parser.parse_args(["--profile", "standard"]).profile, "standard")
        with self.assertRaises(SystemExit):
            parser.parse_args(["--profile", "invalid"])


if __name__ == "__main__":
    unittest.main()
