"""Real pretool ingress and replay with disposable source, HOME and project."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import PROJECT, encode, invoke, prepare, request, result
from support.stable_launcher import _launcher_script_text
from support.native_source_inputs import pretool_contract

ALIASES = ("claude-pretool-gate", "codex-pretool-gate")
SILENT = (0, b"", b"")


class CallbackCost(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="callback-cost-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.source = self.base / "source"
        sources, directories = pretool_contract(PROJECT)
        for name in directories:
            (self.source / name).mkdir(parents=True, exist_ok=True)
        for name in [*sources, "AGENTS.md", "index.md"]:
            shutil.copyfile(PROJECT / name, self.source / name)
        self.entry, self.project = prepare(self.base, self.source)
        self.entry.write_text(_launcher_script_text(native=True))
        binary = Path(os.environ.get("CARGO_TARGET_DIR", PROJECT / ".moru/cargo")) / "debug/moru-native-launcher"
        self.assertTrue(binary.is_file(), "build the debug launcher before running this module")
        self.native = self.entry.with_name("moru-hook-native")
        if self.native.exists():
            self.native.rename(self.base / "unused")
        self.native.write_text(
            '#!/bin/sh\ncase "$2" in *-pretool-gate) ;; *) printf x >> "$HOME/nested"; exit 125;; esac\n'
            'exec ' + shlex.quote(str(binary.resolve())) + ' "$@"\n')
        self.native.chmod(0o700)
        self.home = self.base / "home"
        self.state = self.base / "state"
        self.spy = self.base / "python3"
        self.spy.write_text('#!/bin/sh\nprintf x >> "$HOME/../calls"\n/bin/cat\nexit 91\n')
        self.spy.chmod(0o700)

    def call(self, alias, raw, **overrides):
        return result(invoke(self.entry, self.base, self.project, alias, raw, source=self.source, **overrides))

    def snapshot(self):
        files = {}
        for root in (self.home, self.state, self.project):
            for p in root.rglob("*"):
                data = p.read_bytes() if p.is_file() else None
                if self.state in p.parents and p.suffix == ".json":
                    doc = json.loads(data)
                    for key in ("created_at", "first_seen_at", "last_seen_at", "updated_at"):
                        if key in doc:
                            self.assertIsInstance(doc[key], str)
                            doc[key] = "<clock>"
                    data = doc
                files[str(p.relative_to(self.base))] = p.lstat().st_mode, data
        return files

    def route(self, alias, raw, native):
        before = self.snapshot()
        marker = self.base / "calls"
        self.assertEqual(SILENT if native else (91, raw, b""), self.call(alias, raw, PATH=str(self.base)))
        self.assertEqual(before, self.snapshot())
        if native:
            self.assertFalse(marker.exists())
        else:
            self.assertEqual(b"x", marker.read_bytes())
            marker.unlink()

    def test_only_unlinked_current_sources_admit_a_native_read(self):
        raw = b" \t" + encode(request(self.project)) + b"\r\n"

        def check(native):
            for alias in ALIASES:
                self.route(alias, raw, native)

        check(True)
        path = self.source / "scripts/claude_pretool_gate.py"
        original = path.read_bytes()
        stamp = path.stat()
        path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(stamp.st_mtime_ns, path.stat().st_mtime_ns)
        check(False)
        path.write_bytes(original)
        check(True)
        saved = self.base / "saved"
        path.rename(saved)
        check(False)
        path.symlink_to(saved)
        check(False)
        path.unlink()
        os.link(saved, path)
        check(False)
        saved.unlink()
        shadow = path.with_name("new_policy.py")
        shadow.write_bytes(b"")
        check(False)
        shadow.unlink()
        check(True)

    def test_replay_rejects_stale_timestamp_and_hash_bytecode(self):
        scripts = self.source / "scripts"
        gate = scripts / "claude_pretool_gate.py"
        policy = scripts / "support/example_policy.py"
        gate.write_text(
            "import sys\n"
            "def audit(event, args):\n"
            "    if event == 'compile' and str(args[1]).endswith('example_policy.py'):\n"
            "        print('compile')\n"
            "sys.addaudithook(audit)\n"
            "from support.example_policy import verdict\n"
            "def main(): print(verdict + '1')\n"
            "if __name__ == '__main__': raise SystemExit(main())\n")
        raw = encode(request(self.project))
        for alias in ALIASES:
            cache = self.base / alias
            env = dict(PYTHONPYCACHEPREFIX=str(cache), PYTHONDONTWRITEBYTECODE="")
            policy.write_text("verdict = 'allow'\n")
            stamp = policy.stat()
            # Seed the legacy, timestamp-based cache in the interpreter used
            # by the launcher. The new file keeps both of its validation keys.
            subprocess.run(["python3", "-c", "import py_compile,sys; py_compile.compile("
                            "sys.argv[1], doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)",
                            str(policy)], check=True, env={"HOME": str(self.home), "PATH": os.environ["PATH"], **env})
            pyc, = cache.rglob("example_policy.*.pyc")
            self.assertEqual(0, int.from_bytes(pyc.read_bytes()[4:8], "little"))
            for verdict in ("deny!", "block"):
                policy.write_text(f"verdict = '{verdict}'\n")
                os.utime(policy, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.assertEqual(policy.stat().st_size, stamp.st_size)
                self.assertEqual(policy.stat().st_mtime_ns, stamp.st_mtime_ns)
                expected = (verdict + "1\n").encode()
                self.assertEqual((0, b"compile\n" + expected, b""), self.call(alias, raw, **env))
                self.assertEqual(3, int.from_bytes(pyc.read_bytes()[4:8], "little"))
                self.assertEqual((0, expected, b""), self.call(alias, raw, backend="python", **env))
            gate_pyc, = cache.rglob("claude_pretool_gate.*.pyc")
            self.assertEqual(3, int.from_bytes(gate_pyc.read_bytes()[4:8], "little"))
            # Codex reaches the same gate via runpy. Both routes must use new
            # source even with a warm cache and cache writes disabled.
            stamp = gate.stat()
            body = gate.read_bytes()
            gate.write_bytes(body.replace(b"'1'", b"'2'"))
            os.utime(gate, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            cached = gate_pyc.read_bytes()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            self.assertEqual((0, b"block2\n", b""), self.call(alias, raw, **env))
            self.assertEqual(cached, gate_pyc.read_bytes())
            gate.write_bytes(body)

    def test_pretool_decline_is_one_python_process_with_no_native_retry(self):
        for alias in ALIASES:
            for cmd, native in (("git status --short", True), ("printf example > result.txt", False),
                                ("printf " + "a" * 70000 + " > result.txt", False)):
                raw = b" \t" + encode(request(self.project, cmd)) + b"\r\n"
                self.route(alias, raw, native)
                with tempfile.TemporaryDirectory(dir=self.base) as tmp:
                    roots = self.home, self.project, self.state
                    for root in roots:
                        if root.exists():
                            shutil.copytree(root, Path(tmp) / root.name)
                    expected = self.call(alias, raw, backend="python")
                    files = self.snapshot()
                    for root in roots:
                        if root.exists():
                            shutil.rmtree(root)
                        saved = Path(tmp) / root.name
                        if saved.exists():
                            saved.rename(root)
                if not native:
                    self.assertEqual("deny", json.loads(expected[1])["hookSpecificOutput"]["permissionDecision"])
                self.assertEqual(expected, self.call(alias, raw))
                self.assertFalse((self.home / "nested").exists())
                self.assertEqual(files, self.snapshot())
            self.route(alias, b" \t{malformed\r\n", False)
