"""Muse setup: settings.json keeps schema_version 1, hooks merge per event, project hooks preserve others, agents install; identity resolves muse only via MORU_AI_TOOL."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import muse_setup  # noqa: E402
import agent_runtime_identity  # noqa: E402

LAUNCHER = Path("/opt/moru/bin/moru-hook")
OTHER_HOOK = {"matcher": "Read", "hooks": [{"type": "command", "command": "other-tool", "timeout": 5}]}


class MuseSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.root = self.base / "root"
        # Fake Moru root carrying only the muse templates under test.
        shutil.copytree(ROOT / "templates" / "muse-agents", self.root / "templates" / "muse-agents")
        self.settings = self.home / ".config" / "muse" / "settings.json"
        self.project_hooks = self.root / ".muse" / "hooks.json"
        self.env = patch.dict(os.environ, {"HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def configure(self, dry_run: bool) -> dict[str, str]:
        rows = muse_setup.configure_muse(dry_run, root=self.root, launcher_path=LAUNCHER, home=self.home)
        return {row["hook"]: row["status"] for row in rows}

    def test_dry_run_reports_and_writes_nothing(self):
        before = sorted(p.relative_to(self.base) for p in self.base.rglob("*"))
        statuses = self.configure(True)
        self.assertEqual("missing", statuses["settings.schema_version"])
        self.assertEqual("missing", statuses["PreToolUse_workflow_gate"])
        self.assertEqual("missing", statuses["Stop_finish_gate"])
        self.assertEqual("missing", statuses["SessionEnd_finish_gate"])
        self.assertEqual("missing", statuses["project.PreToolUse_workflow_gate"])
        self.assertEqual({"missing"}, {statuses[f"agents.{name}"] for name in muse_setup.AGENT_NAMES})
        self.assertEqual(before, sorted(p.relative_to(self.base) for p in self.base.rglob("*")))

    def test_install_preserves_unrelated_content_and_is_idempotent(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({
            "schema_version": 1,
            "other_setting": True,
            "hooks": {"PreToolUse": [OTHER_HOOK]},
        }))
        statuses = self.configure(False)
        self.assertEqual({"installed"}, {statuses["PreToolUse_workflow_gate"], statuses["Stop_finish_gate"], statuses["SessionEnd_finish_gate"]})
        self.assertEqual("ok", statuses["settings.schema_version"])
        config = json.loads(self.settings.read_text())
        self.assertEqual(1, config["schema_version"])
        self.assertTrue(config["other_setting"])
        # The unrelated PreToolUse group survives beside the managed one.
        self.assertIn(OTHER_HOOK, config["hooks"]["PreToolUse"])
        managed = [g for g in config["hooks"]["PreToolUse"] if g.get("matcher") == ".*"][0]
        self.assertEqual(".*", managed["matcher"])
        self.assertIn("muse-pretool-gate", managed["hooks"][0]["command"])
        self.assertIn("muse-stop-gate", config["hooks"]["Stop"][0]["hooks"][0]["command"])
        self.assertIn("muse-stop-gate", config["hooks"]["SessionEnd"][0]["hooks"][0]["command"])
        project = json.loads(self.project_hooks.read_text())
        self.assertEqual({"PreToolUse", "Stop", "SessionEnd"}, set(project["hooks"]))
        for name in muse_setup.AGENT_NAMES:
            installed = (self.home / ".muse" / "agents" / f"{name}.md").read_text()
            self.assertIn("# Moru Core managed Muse agent", installed)
            self.assertIn(f"name: {name}", installed)
        after_first = self.settings.read_text(), self.project_hooks.read_text()
        self.assertEqual({"ok"}, set(self.configure(False).values()))
        self.assertEqual(after_first, (self.settings.read_text(), self.project_hooks.read_text()))

    def test_non_one_schema_version_is_a_conflict_and_untouched(self):
        self.settings.parent.mkdir(parents=True)
        original = json.dumps({"schema_version": 2, "hooks": {}})
        self.settings.write_text(original)
        statuses = self.configure(False)
        self.assertEqual("conflict", statuses["settings.schema_version"])
        self.assertNotIn("PreToolUse_workflow_gate", statuses)
        self.assertEqual(original, self.settings.read_text())

    def test_stale_managed_command_is_replaced_not_duplicated(self):
        self.settings.parent.mkdir(parents=True)
        stale = f"MORU_HOOK_SOFT_FAIL=1 '/old/moru' muse-pretool-gate"
        self.settings.write_text(json.dumps({
            "schema_version": 1,
            "hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": stale, "timeout": 10}]}]},
        }))
        self.assertEqual("would_update", self.configure(True)["PreToolUse_workflow_gate"])
        self.configure(False)
        groups = json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
        commands = [h["command"] for g in groups for h in g["hooks"]]
        self.assertEqual(1, sum("muse-pretool-gate" in c for c in commands))
        self.assertNotIn(stale, commands)


class MuseIdentityTests(unittest.TestCase):
    def test_muse_resolves_only_with_explicit_tool_declaration(self):
        env = {"MORU_AI_TOOL": "muse", "MORU_CLI_SESSION_ID": "sess-1"}
        self.assertEqual(("muse", "sess-1"), agent_runtime_identity.detect_runtime(env))
        # MORU_CLI_SESSION_ID alone never identifies muse: a Claude session
        # launched by moru carries it too, and must still resolve as claude.
        env = {"MORU_CLI_SESSION_ID": "sess-1", "CLAUDE_CODE_SESSION_ID": "claude-9"}
        self.assertEqual(("claude", "claude-9"), agent_runtime_identity.detect_runtime(env))
        self.assertEqual(("muse", ""), agent_runtime_identity.detect_runtime({"MORU_AI_TOOL": "muse"}))


if __name__ == "__main__":
    unittest.main()
