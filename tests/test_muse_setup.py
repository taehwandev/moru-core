"""Muse setup: settings.json keeps schema_version 1, hooks merge per event, project hooks preserve others, agents install; identity resolves muse only via MORU_AI_TOOL."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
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
        self.assertNotIn("SessionEnd_finish_gate", statuses)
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
        self.assertEqual({"installed"}, {statuses["PreToolUse_workflow_gate"], statuses["Stop_finish_gate"]})
        self.assertEqual("ok", statuses["settings.schema_version"])
        config = json.loads(self.settings.read_text())
        self.assertEqual(1, config["schema_version"])
        self.assertTrue(config["other_setting"])
        # The unrelated PreToolUse group survives beside the managed one.
        self.assertIn(OTHER_HOOK, config["hooks"]["PreToolUse"])
        managed = [g for g in config["hooks"]["PreToolUse"] if "matcher" not in g][0]
        self.assertIn("muse-hook pre-tool", managed["hooks"][0]["command"])
        self.assertNotIn("matcher", config["hooks"]["Stop"][0])
        self.assertIn("muse-hook stop", config["hooks"]["Stop"][0]["hooks"][0]["command"])
        self.assertNotIn("SessionEnd", config["hooks"])
        self.assertFalse(self.project_hooks.exists())
        for name in muse_setup.AGENT_NAMES:
            installed = (self.settings.parent / "agents" / f"{name}.md").read_text()
            self.assertIn("# Moru Core managed Muse agent", installed)
            self.assertIn(f"name: {name}", installed)
        after_first = self.settings.read_text()
        self.assertEqual({"ok"}, set(self.configure(False).values()))
        self.assertEqual(after_first, self.settings.read_text())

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
        self.assertEqual(1, sum("muse-hook pre-tool" in c for c in commands))
        self.assertNotIn(stale, commands)


class MuseIdentityTests(unittest.TestCase):
    def test_muse_resolves_using_native_session_without_borrowing_launcher_id(self):
        env = {"MUSE_SESSION_ID": "sess-1", "MORU_CLI_SESSION_ID": "launcher"}
        self.assertEqual(("muse", "sess-1"), agent_runtime_identity.detect_runtime(env))
        self.assertEqual(("muse", "child"), agent_runtime_identity.detect_runtime({
            **env, "MUSE_THREAD_ID": "child",
        }))
        # MORU_CLI_SESSION_ID alone never identifies muse: a Claude session
        # launched by moru carries it too, and must still resolve as claude.
        env = {"MORU_CLI_SESSION_ID": "sess-1", "CLAUDE_CODE_SESSION_ID": "claude-9"}
        self.assertEqual(("claude", "claude-9"), agent_runtime_identity.detect_runtime(env))
        self.assertEqual(("muse", ""), agent_runtime_identity.detect_runtime({"MORU_AI_TOOL": "muse"}))


class MuseLauncherHookTests(unittest.TestCase):
    def test_launcher_routes_pretool_and_keeps_muse_approval_for_reads(self):
        for tool, expected in (("read_file", None), ("write_file", "deny")):
            with self.subTest(tool=tool):
                result = subprocess.run(
                    [sys.executable, "-c",
                     "from support.launcher_python import LAUNCHER_SCRIPT; exec(LAUNCHER_SCRIPT)",
                     "muse-hook", "pre-tool"],
                    cwd=ROOT, env={**os.environ, "MORU_HOME": str(ROOT), "PYTHONPATH": str(ROOT / "scripts")},
                    input=json.dumps({
                        "hook_event_name": "PreToolUse", "cwd": str(ROOT),
                        "tool_name": tool, "tool_input": {"path": "README.md"},
                    }),
                    text=True, capture_output=True, check=True, timeout=10,
                )
                specific = json.loads(result.stdout).get("hookSpecificOutput", {})
                self.assertEqual(expected, specific.get("permissionDecision"))


if __name__ == "__main__":
    unittest.main()
