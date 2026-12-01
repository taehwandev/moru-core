"""Grok setup: hook file, rules bridge and config.toml merge preserve what Moru does not own."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import grok_setup  # noqa: E402

LAUNCHER = Path("/opt/moru/bin/moru-hook")
EXISTING_CONFIG = '[cli]\ninstaller = "internal"\n\n[marketplace]\ndefault_skills_installs_purged = true\n'


class GrokSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"HOME": str(self.home)})
        self.env.start()
        self.grok = self.home / ".grok"
        (self.grok / "hooks").mkdir(parents=True)
        self.other_hook = self.grok / "hooks" / "orca-status.json"
        self.other_hook.write_text('{"hooks": {}}\n')
        (self.grok / "config.toml").write_text(EXISTING_CONFIG)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def configure(self, dry_run: bool) -> dict:
        rows = grok_setup.configure_grok(dry_run, root=ROOT, launcher_path=LAUNCHER, home=self.home)
        return {row["hook"]: row["status"] for row in rows}

    def test_dry_run_reports_and_writes_nothing(self):
        before = sorted(p.relative_to(self.home) for p in self.home.rglob("*"))
        self.assertEqual({"hooks.moru-core": "missing", "runtime_bridge.rules": "missing",
                          "config.compat.claude.hooks": "missing", "config.ui.status_line": "missing"},
                         self.configure(True))
        self.assertEqual(before, sorted(p.relative_to(self.home) for p in self.home.rglob("*")))
        self.assertEqual(EXISTING_CONFIG, (self.grok / "config.toml").read_text())

    def test_install_is_complete_preserving_and_idempotent(self):
        statuses = self.configure(False)
        self.assertEqual({"installed"}, set(statuses.values()))
        self.assertEqual('{"hooks": {}}\n', self.other_hook.read_text())
        hooks = json.loads((self.grok / "hooks" / "moru-core.json").read_text())["hooks"]
        pre = hooks["PreToolUse"][0]["hooks"][0]
        self.assertEqual((str(LAUNCHER), ["grok-hook", "pre-tool"], 30), (pre["command"], pre["args"], pre["timeout"]))
        self.assertEqual(600, hooks["Stop"][0]["hooks"][0]["timeout"])
        failure = hooks["StopFailure"][0]
        self.assertEqual(("rate_limit", ["grok-hook", "stop-failure"]), (failure["matcher"], failure["hooks"][0]["args"]))
        self.assertEqual(["user-prompt-submit"], hooks["UserPromptSubmit"][0]["hooks"][0]["args"][1:])
        config = (self.grok / "config.toml").read_text()
        self.assertTrue(config.startswith(EXISTING_CONFIG))
        self.assertIn("[compat.claude]\nhooks = false\n", config)
        self.assertIn('[ui.status_line]\ntype = "command"\ncommand = "\'/opt/moru/bin/moru-hook\' grok-statusline"\n'
                      'refresh_interval = 300\n', config)
        bridge = (self.grok / "rules" / "moru-core.md").read_text()
        self.assertIn("Grok reads AGENTS.md.", bridge)
        self.assertTrue((self.grok / "config.toml.moru-backup").is_file())
        self.assertEqual({"ok"}, set(self.configure(False).values()))
        self.assertEqual(config, (self.grok / "config.toml").read_text())

    def test_existing_tables_are_updated_in_place(self):
        (self.grok / "config.toml").write_text('[compat.claude]\nhooks = true\nskills = true\n\n[cli]\nx = 1\n')
        self.configure(False)
        config = (self.grok / "config.toml").read_text()
        self.assertIn("[compat.claude]\nhooks = false\nskills = true\n", config)
        self.assertEqual(1, config.count("[compat.claude]"))
        self.assertIn("[cli]\nx = 1\n", config)

    def test_foreign_status_line_and_dotted_keys_are_left_alone(self):
        (self.grok / "config.toml").write_text('[ui.status_line]\ntype = "command"\ncommand = "~/my.sh"\n\n'
                                              '[compat]\nclaude.hooks = true\n')
        statuses = self.configure(False)
        self.assertTrue(statuses["config.ui.status_line"].startswith("ok (kept"))
        self.assertEqual("conflict", statuses["config.compat.claude.hooks"])
        self.assertIn('command = "~/my.sh"', (self.grok / "config.toml").read_text())


if __name__ == "__main__":
    unittest.main()
