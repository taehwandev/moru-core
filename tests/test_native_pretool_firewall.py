"""Compare the generated standalone firewall with its unmodified Python entry."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_launcher_support import require_launcher_binary
from native_pretool_support import PROJECT, encode, environment, invoke, prepare, result
from support.stable_launcher import _launcher_script_text

ALIAS = "claude-pretool-scope-firewall"


class NativeFirewall(unittest.TestCase):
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
        self.rules = self.base / "rules"
        self.rules.mkdir()
        (self.project / "escape").symlink_to("../rules/missing")
        (self.project / "link").symlink_to("inside/missing")
        self.empty = self.base / "empty"
        self.empty.mkdir()

    def snapshot(self):
        return {p.relative_to(self.base): os.readlink(p) if p.is_symlink()
                else p.read_bytes() if p.is_file() else None for p in self.base.rglob("*")}

    def check(self, payload, reason="", *, native=True, **options):
        flags = {"MORU_SCOPE_FIREWALL": "1", **options}
        before = self.snapshot()
        reference = subprocess.run([sys.executable, str(PROJECT / "scripts/claude_pretool_scope_firewall.py")],
                                   input=encode(payload), cwd=self.project, capture_output=True,
                                   env={**environment(self.base), **flags}, timeout=10)
        self.assertEqual(before, self.snapshot())
        args = self.entry, self.base, self.project, ALIAS, payload
        trapped = invoke(*args, PATH=str(self.empty), **flags)
        if not native:
            self.assertEqual(127, trapped.returncode)
            trapped = invoke(*args, **flags)
        self.assertEqual(result(reference), result(trapped), payload)
        self.assertEqual(before, self.snapshot())
        self.assertEqual((0, b""), (trapped.returncode, trapped.stderr))
        if reason:
            denial = json.loads(trapped.stdout)["hookSpecificOutput"]
            self.assertEqual("deny", denial["permissionDecision"])
            self.assertIn(reason, denial["permissionDecisionReason"])
        else:
            self.assertEqual(b"", trapped.stdout)

    def test_ingress(self):
        for flag in ("0", " 1 ", ""):
            self.check(b"{", MORU_SCOPE_FIREWALL=flag)
        for data in (b"", b"{", b"{} trailing"):
            self.check(data, "malformed")
        for data in (b"[]", b"null", b'"text"', b"1"):
            self.check(data, "non-object")
        self.check({"tool_name": "Read", "tool_input": []})
        self.check({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": ".env"}})
        self.check({"tool_name": "Read", "tool_input": {"path": 42}}, native=False)
        self.check(b' {"tool_name":"Read","tool_input":{"path":".env"},"x":NaN}\n',
                   "secret env", native=False)

    def test_paths(self):
        for tool, path, reason in (
            ("Read", "escape/../new", "escapes"), ("Read", "escape/../new.md", ""),
            ("Grep", "../rules/.env.local", "escapes"), ("Glob", "../rules/.ENV.dev.sample", ""),
            ("Edit", "../rules/new", "escapes"), ("Write", "link/../.ENV.한글", "inside/.ENV.한글"),
            ("MultiEdit", "src/새\n파일", "forbidden"), ("NotebookEdit", ".env", "secret env"),
            ("Read", "x\0y", "invalid"), ("Read", "a/../.env.dist", ""),
            ("Write", "미소🙂", "outside worker"), ("Read", "link/../../..", "escapes"),
        ):
            with self.subTest(tool=tool, path=path):
                self.check(dict(tool_name=tool, tool_input=dict(file_path="", path=path)), reason,
                           MORU_RULES_ROOT="" if path.endswith("/new") else str(self.rules),
                           MORU_FORBIDDEN_SCOPE=" .github, ./src/, .env ", MORU_OWNED_SCOPE="lib")
        self.check(dict(tool_name="Read", tool_input=dict(path="../rules/new")),
                   MORU_PROJECT_ROOT=str(self.rules))

    def test_patterns(self):
        for pattern, path, allow in (
            (" , ./lib, /src/*.[ch] ", "src/a/b.c", True), ("Src/*", "src/a", False),
            ("a[!0-9]?", "a한글", True), ("a[!0-9]?", "a1b", False),
            ("././src/", "src/sub/a", True), ("src/", "src", False),
            ("a[]-]", "a]", True), ("a[", "a[", True), ("./", "a", False),
            ("*x*y", "b/x/dy", True), ("[A-Z]*", "alpha", False),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.check(dict(tool_name="Write", tool_input=dict(path=path)),
                           "" if allow else "owned_scope", MORU_OWNED_SCOPE=pattern)

    def test_bash(self):
        for command in (".env", "cat 'a/.env.local'", "cat .env.examples", "x\x1c.env.dev",
                        'cat ".env.sample_1"', "cat .env.example .env.local"):
            self.check(dict(tool_name="Bash", tool_input=dict(command=command)), "secret .env")
        for command in ("cat .env.example-dev", "cat .env.sample.extra", "cat .env.", ".env;",
                        "x.env", ".ENV", "cat .env.schema", "cat .env.dev/path", "cat .env.한국"):
            self.check(dict(tool_name="Bash", tool_input=dict(command=command)))
