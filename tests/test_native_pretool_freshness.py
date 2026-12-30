"""Source drift against a single native launcher, with synthetic requests and temporary homes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_launcher_support import require_launcher_binary
from native_pretool_support import PROJECT, encode, invoke, prepare, request, result
from support.native_source_inputs import pretool_contract
from support.stable_launcher import _launcher_script_text

with patch.object(sys, "path", [str(PROJECT / "native/checkout-identity"), *sys.path]):
    import pretool_contract as contract


ALIASES = ("claude-pretool-gate", "codex-pretool-gate")
SILENT = (0, b"", b"")


class ImportContractTests(unittest.TestCase):
    def test_lazy_relative_package_and_cyclic_edges_grow_the_closure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "support/launcher_python.py": "",
                "claude_pretool_gate.py": "def decide():\n    from policy import gate",
                "policy/__init__.py": "import shared",
                "policy/gate.py": "from . import lazy",
                "policy/lazy.py": "import claude_pretool_gate",
                "shared.py": "raise AssertionError('must not execute')",
                "unrelated.py": "",
            }
            for name, content in files.items():
                path = root / "scripts" / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(content)
            sources, _ = pretool_contract(root)
            self.assertEqual(set(sources) - {"scripts/unrelated.py"},
                             contract._closure(root, sources, "scripts/claude_pretool_gate.py", {}))
            (root / "scripts/policy/lazy.py").write_text("__import__(target)")
            for script in ("codex_pretool_gate", "claude_continuation_hook", "claude_prompt_hook", "agent_mailbox_hook",
                           "support/codex_statusline_setup",
                           "claude_statusline", "agy_statusline", "grok_statusline"):
                (root / "scripts" / f"{script}.py").write_text("import claude_pretool_gate")
            rows = []
            contract.emit_membership(root, pretool_contract(root)[0], rows)
            self.assertEqual(9, len(rows))
            self.assertTrue(all(row.endswith("= SOURCES;") for row in rows))


class FreshnessFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binary = require_launcher_binary()
        temp = tempfile.TemporaryDirectory(prefix="pretool-freshness-")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name).resolve()
        cls.source = cls.base / "source"
        sources, directories = pretool_contract(PROJECT)
        for name in directories:
            (cls.source / name).mkdir(parents=True, exist_ok=True)
        for name in [*sources, "AGENTS.md", "index.md"]:
            shutil.copyfile(PROJECT / name, cls.source / name)
        cls.launcher, cls.project = prepare(cls.base, cls.source)
        cls.launcher.write_text(_launcher_script_text(native=True))
        cls.launcher.with_name("moru-hook-native").symlink_to(binary.resolve())
        cls.spy = cls.base / "python3"
        cls.spy.write_text('#!/bin/sh\nprintf x >> "$HOME/../calls"\n/bin/cat >> "$HOME/../input"\nexit 91\n')
        cls.spy.chmod(0o755)

    def change(self, name, replacement=None):
        path = self.source / "scripts" / name
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        path.write_bytes(original + b"\n# drift\n" if replacement is None else replacement)

    def call(self, alias, payload, **kwargs):
        return result(invoke(self.launcher, self.base, self.project, alias, payload, source=self.source, **kwargs))

    def assert_route(self, alias, payload, *, native, **kwargs):
        calls, raw = self.base / "calls", self.base / "input"
        calls.write_bytes(b"")
        raw.write_bytes(b"")
        actual = self.call(alias, payload, PATH=str(self.base), **kwargs)
        self.assertEqual(SILENT if native else (91, b"", b""), actual)
        self.assertEqual(b"" if native else b"x", calls.read_bytes())
        self.assertEqual(b"" if native else encode(payload), raw.read_bytes())

    def compare(self, alias, payload, **kwargs):
        def snapshot(root):
            return {str(p.relative_to(root)): p.read_bytes()
                    for p in root.rglob("*") if p.is_file() and not p.is_symlink()}

        home, project = snapshot(self.base / "home"), snapshot(self.project)

        def observe(backend):
            with tempfile.TemporaryDirectory(dir=self.base) as state:
                env = {"MORU_STATE_HOME": state, **kwargs}
                done = self.call(alias, payload, backend=backend, **env)
                self.assertEqual(home, snapshot(self.base / "home"))
                self.assertEqual(project, snapshot(self.project))
                return done, snapshot(Path(state))

        reference = observe("python")
        self.assertEqual(reference, observe("auto"))
        return reference


class NativePretoolFreshnessTests(FreshnessFixture):
    def test_unrelated_edit_retains_native_reads_and_policy_replay(self):
        self.change("figma-handoff/figma_parse.py")
        (self.project / ".env").touch()
        self.addCleanup((self.project / ".env").unlink)
        for alias in ALIASES:
            for command in ("pwd", "git status --short", "cat AGENTS.md"):
                payload = request(self.project, command)
                self.assert_route(alias, payload, native=True)
                self.assertEqual(SILENT, self.compare(alias, payload)[0])
            deny = request(self.project, "cat .env")
            self.assert_route(alias, deny, native=False, MORU_SCOPE_FIREWALL="1")
            done, _ = self.compare(alias, deny, MORU_SCOPE_FIREWALL="1")
            self.assertEqual("deny", json.loads(done[1])["hookSpecificOutput"]["permissionDecision"])
            self.assert_route(alias, b"  []\n", native=False)
            self.compare(alias, b"  []\n")
            self.assert_route(alias, b" {bad json\n", native=False)
            # Invalid JSON emits a warning and normally records a wall-clock
            # lesson. Use the built-in no-user-store test mode for this case.
            self.compare(alias, b" {bad json\n", MORU_UNDER_UNITTEST="1", MORU_STATE_HOME="")

    def test_bash_post_source_closure_and_import_shadow(self):
        alias = "claude-continuation-hook"
        state = self.project / ".moru"
        for name in (".state.lock.lock", ".run-registry.json.lock", "run-registry.json"):
            path = state / name
            self.addCleanup(path.unlink, missing_ok=True)
            path.write_bytes(b'{"schema_version": 1, "runs": []}' if name.endswith(".json") else b"")
        self.change("figma-handoff/figma_parse.py")
        for event in ("PostToolUse", "PostToolUseFailure"):
            payload = request(self.project, hook_event_name=event)
            self.assert_route(alias, payload, native=True)
            self.assertEqual(SILENT, self.compare(alias, payload)[0])
            self.assert_route(alias, dict(payload, tool_name="Read"), native=False)
        for name in ("claude_continuation_hook.py", "agent_observed_tests.py",
                     "agent_runtime_session.py", "support/launcher_python.py"):
            source = self.source / "scripts" / name
            old, stamp = source.read_bytes(), source.stat()
            try:
                source.write_bytes(old.replace(b'"""', b"'''", 2))
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.assert_route(alias, payload, native=False)
            finally:
                source.write_bytes(old)
        self.assert_route(alias, payload, native=True)
        shadow = self.source / "scripts" / "shlex.py"
        self.addCleanup(shadow.unlink)
        shadow.touch()
        self.assert_route(alias, payload, native=False)

    def test_codex_wrapper_drift_is_entry_specific(self):
        self.change("codex_pretool_gate.py")
        for alias in ALIASES:
            self.assert_route(alias, request(self.project), native=alias == ALIASES[0])

    def test_leader_rule_drift_replays_leader_reads(self):
        owner = self.project / ".moru/hq/owner.json"
        owner.parent.mkdir(exist_ok=True)
        self.addCleanup(owner.unlink)
        owner.write_text(json.dumps(dict(schema=1, kind="leader", state="running",
                                         sessionId="synthetic-pretool")))
        flags = {"MORU_SESSION_ID": "synthetic-pretool"}
        payload = request(self.project, "cat AGENTS.md")
        for alias in ALIASES:
            self.assert_route(alias, payload, native=True, **flags)
            self.assertEqual(SILENT, self.compare(alias, payload, **flags)[0])
        self.change("moru_project_leader.py")
        for alias in ALIASES:
            self.assert_route(alias, payload, native=False, **flags)

    def test_shared_owner_can_deny_a_previously_native_read(self):
        self.change("claude_pretool_gate.py", b"""
import os, sys
from pathlib import Path

def main():
    with (Path(os.environ["MORU_STATE_HOME"]) / "received").open("ab") as f:
        f.write(sys.stdin.buffer.read())
    print('{"hookSpecificOutput":{"permissionDecision":"deny"}}')
    print("synthetic denial", file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(main())
""")
        payload = b" " + encode(request(self.project)) + b"\n"
        for alias in ALIASES:
            self.assert_route(alias, payload, native=False)
            done, files = self.compare(alias, payload)
            self.assertEqual("deny", json.loads(done[1])["hookSpecificOutput"]["permissionDecision"])
            self.assertEqual(payload, files["received"])

    def test_lazy_policy_same_size_edit_replays(self):
        name = "claude_pretool_scope_firewall.py"
        raw = (self.source / "scripts" / name).read_bytes()
        self.change(name, raw.replace(b"ScopeFirewall", b"scopeFirewall", 1))
        self.assert_route("claude-pretool-scope-firewall", request(self.project),
                          native=False, MORU_SCOPE_FIREWALL="1")
        for alias in ALIASES:
            self.assert_route(alias, request(self.project), native=False)

    def test_missing_transitive_dependency_replays(self):
        path = self.source / "scripts/agent_build_queue.py"
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.unlink()
        for alias in ALIASES:
            self.assert_route(alias, request(self.project), native=False)

    def test_new_import_shadow_replays(self):
        path = self.source / "scripts/typing.py"
        self.addCleanup(path.unlink)
        path.write_text("raise AssertionError('synthetic shadow')")
        for alias in ALIASES:
            self.assert_route(alias, request(self.project), native=False)


class SourceDirectoryTests(FreshnessFixture):
    def check_reads(self, native):
        for alias in ALIASES:
            self.assert_route(alias, request(self.project, "cat AGENTS.md"), native=native)

    def test_nested_source_edit_with_original_size_and_mtime(self):
        self.check_reads(True)
        name = "support/launcher_python.py"
        path = self.source / "scripts" / name
        before = path.stat()
        original = path.read_bytes()
        edited = original.replace(b"Self-contained", b"self-contained", 1)
        self.assertNotEqual(original, edited)
        self.change(name, edited)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.check_reads(False)

    def test_same_bytes_through_a_link_replay(self):
        path = self.source / "scripts/support/launcher_python.py"
        saved = self.base / "saved.py"
        path.rename(saved)
        try:
            for link in (os.link, os.symlink):
                with self.subTest(link=link.__name__):
                    link(saved, path)
                    try:
                        self.check_reads(False)
                    finally:
                        path.unlink()
        finally:
            saved.rename(path)
        self.check_reads(True)

    def test_source_directory_symlinks_replay(self):
        for name in ("scripts", "scripts/support"):
            with self.subTest(name=name):
                path = self.source / name
                saved = self.base / "saved"
                path.rename(saved)
                try:
                    path.symlink_to(saved, target_is_directory=True)
                    self.check_reads(False)
                finally:
                    path.unlink(missing_ok=True)
                    saved.rename(path)
                self.check_reads(True)
