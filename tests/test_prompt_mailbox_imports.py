"""Fresh UserPromptSubmit processes must reach the right inbox without loading project memory."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_mailbox_reference import ReferenceMailboxStore
from native_pretool_support import environment, prepare


class PromptMailboxImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.launcher, self.project = prepare(base)
        self.env = dict(environment(base), MORU_LAUNCHER_BACKEND="python")
        with patch.dict(os.environ, self.env, clear=True):
            self.store = ReferenceMailboxStore(self.project)

    def submit(self, runtime, **fields):
        args = ["claude-prompt-hook"] if runtime == "claude" else ["mailbox-hook", "deliver", "--runtime", "codex"]
        payload = dict(cwd=str(self.project), session_id="synthetic-session",
                       hook_event_name="UserPromptSubmit", prompt="Update the example.", **fields)
        done = subprocess.run(
            [sys.executable, "-X", "importtime", str(self.launcher), *args],
            input=json.dumps(payload), env=self.env, cwd=self.project,
            text=True, capture_output=True, timeout=15, check=True,
        )
        modules = {line.rsplit("|", 1)[-1].strip() for line in done.stderr.splitlines()
                   if line.startswith("import time:")}
        self.assertIn("agent_mailbox_reference", modules)
        self.assertNotIn("agent_project_memory", modules)
        return done.stdout

    def check_delivery(self, runtime, sender):
        self.assertIn("Current shared continuation guidance", self.submit(runtime))
        self.assertEqual("", self.submit(runtime))
        with patch.dict(os.environ, self.env, clear=True):
            packet = self.store.enqueue(sender=sender, recipient=runtime, kind="task",
                                        body="Synthetic delivery", ttl_seconds=3600)
        if runtime == "claude":
            self.assertEqual("", self.submit(runtime, error="rate_limit"))
            self.assertFalse((self.store.lease_dir(runtime) / (packet["message_id"] + ".json")).exists())
        self.assertIn(packet["message_id"], self.submit(runtime))
        self.assertEqual("", self.submit(runtime))
        self.assertEqual(1, self.store.status(runtime)["acked"])

    def test_claude_unchanged_route_still_honors_quota_and_delivers(self):
        self.check_delivery("claude", "codex")

    def test_codex_unchanged_guidance_still_delivers(self):
        self.check_delivery("codex", "claude")
