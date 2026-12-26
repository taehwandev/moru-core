"""Codex delegation is silent only outside the hidden-worker denial."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_launcher_support import require_launcher_binary
from native_pretool_support import encode, invoke, prepare, result
from support.stable_launcher import _launcher_script_text


class CodexDelegation(unittest.TestCase):
    def setUp(self):
        binary = require_launcher_binary()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.entry, self.project = prepare(self.base)
        self.entry.write_text(_launcher_script_text(native=True))
        sibling = self.entry.with_name("moru-hook-native")
        sibling.unlink(missing_ok=True)
        sibling.symlink_to(binary)
        spy = self.base / "python3"
        spy.write_text('#!/bin/sh\nprintf x >> "$HOME/../calls"\n/bin/cat\nexit 91\n')
        spy.chmod(0o700)
        self.calls = self.base / "calls"

    def snapshot(self):
        return {str(p.relative_to(self.base)): (p.lstat().st_mode,
                os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
                for p in self.base.rglob("*") if p != self.calls}

    def call(self, raw, alias="codex-pretool-gate", **env):
        return result(invoke(self.entry, self.base, self.project, alias, raw, **env))

    def check(self, raw, quiet, **env):
        self.calls.write_bytes(b"")
        before = self.snapshot()
        trapped = self.call(raw, PATH=str(self.base), **env)
        self.assertEqual((0, b"", b"") if quiet else (91, raw, b""), trapped)
        self.assertEqual(b"" if quiet else b"x", self.calls.read_bytes())
        self.assertEqual(before, self.snapshot())

    def payload(self, name, **fields):
        args = {"message": "한글\n" * 80, "target" if name == "followup_task" else "task_name": "reader"}
        data = dict(cwd=str(self.project), session_id="fixture", hook_event_name="PreToolUse",
                    tool_name=name, tool_input=args)
        return b" \t" + encode({**data, **fields}) + b"\r\n"

    def test_visible_worker_policy_and_silent_deferrals(self):
        app = dict(MORU_SESSION_ID="app", MORU_ADE_BIN="/synthetic/ade")
        for name in ("spawn_agent", "followup_task"):
            raw = self.payload(name)
            for env in ({}, {"MORU_SESSION_ID": "app"}, {"MORU_ADE_BIN": "/synthetic/ade"},
                        dict(app, MORU_ALLOW_BACKGROUND_AGENTS="1")):
                with self.subTest(name=name, keys=tuple(env)):
                    before = self.snapshot()
                    self.assertEqual((0, b"", b""), self.call(raw, backend="python", **env))
                    self.assertEqual(before, self.snapshot())
                    self.check(raw, True, **env)
            for env in (app, dict(app, MORU_ALLOW_BACKGROUND_AGENTS="true")):
                self.check(raw, False, **env)
                expected = self.call(raw, backend="python", **env)
                self.assertEqual("deny", json.loads(expected[1])["hookSpecificOutput"]["permissionDecision"])
                self.assertEqual(expected, self.call(raw, **env))

    def test_wrong_event_or_source_and_unrelated_calls_replay_exactly_once(self):
        raw = self.payload("spawn_agent")
        self.check(raw, False, alias="claude-pretool-gate")
        self.check(raw, False, MORU_HOME=str(self.project))
        self.check(raw, False, MORU_SCOPE_FIREWALL="1")
        for data in (raw[:-4], raw + b"\xff", self.payload("resume_agent"),
                     self.payload("spawn_agent", hook_event_name="Stop"),
                     self.payload("followup_task", tool_input=[])):
            self.check(data, False)
