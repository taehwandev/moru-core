"""Exercise smoke and unittest receipt entry points with disposable local inputs."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from native_launcher_support import NATIVE, PROJECT
from native_pretool_support import environment
from test_run_smoke_checks import WEAK_GATE_SHIM


class SmokeNativeExecutionTests(unittest.TestCase):
    def setUp(self):
        binary = Path(os.environ.get("MORU_SMOKE_TEST_BINARY", NATIVE))
        if not binary.is_file():
            self.skipTest("native test artifact unavailable")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.env = environment(self.base, PROJECT)
        home = Path(self.env["HOME"])
        self.entry = home / ".moru/bin/moru-hook"
        self.entry.parent.mkdir(parents=True, exist_ok=True)
        self.entry.parent.parent.joinpath("moru-root").write_text(str(PROJECT))
        self.native = self.entry.with_name("moru-hook-native")
        shutil.copyfile(binary, self.native)
        self.native.chmod(0o755)
        self.env.update(TMPDIR=str(self.base), GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1", MORU_LAUNCHER_BACKEND="auto")

    def invoke(self, args, **overrides):
        return subprocess.run(args, cwd=self.base, env={**self.env, **overrides},
                              capture_output=True, timeout=20)

    def test_smoke_fallback_profiles(self):
        bindir = self.base / "bin"
        bindir.mkdir()
        shim = bindir / "python3"
        shim.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\nfrom pathlib import Path\n"
            "stage = sys.argv[2]\n"
            "if stage == 'start':\n"
            "    state = Path(sys.argv[sys.argv.index('--project') + 1]) / '.moru'\n"
            "    state.mkdir()\n"
            "    (state / 'preflight.json').touch()\n"
            f"{WEAK_GATE_SHIM}"
            "if stage == 'gate-batch':\n"
            "    for record in json.loads(Path(sys.argv[-1]).read_text()): print(record['gate'])\n"
            "if stage == 'query': print('TRIAGE')\n"
        )
        shim.chmod(0o755)
        scratch = self.base / "scratch"
        scratch.mkdir()
        prefix = [str(self.native), str(self.entry)]
        script = PROJECT / "scripts/run_smoke_checks.py"
        direct = ("import runpy,sys,tempfile; suite=runpy.run_path(sys.argv[1]); "
                  "sys.executable=sys.argv[2]; tempfile.TemporaryDirectory=lambda: sys.exit(87); "
                  "sys.exit(suite['main']([]))")
        for name, args, overrides in (
            ("relative PATH", [*prefix, "smoke-checks"],
             {"PATH": f"bin:{self.env['PATH']}"}),
            ("relative TMPDIR", [*prefix, "--smoke-hook-suite", str(shim)],
             {"TMPDIR": "scratch"}),
            ("explicit default", [sys.executable, "-c", direct, str(script), str(shim)], {}),
        ):
            with self.subTest(name):
                done = self.invoke(args, **overrides)
                self.assertEqual(done.returncode, 0, (done.stdout, done.stderr))
                self.assertIn(b"All E2E smoke checks passed", done.stdout)
                self.assertFalse(list(scratch.iterdir()))
                self.assertFalse(list(self.base.glob("tmp*")))

    def test_unittest_receipt_evidence(self):
        binary = self.native.with_name("real-native")
        self.native.rename(binary)
        self.native.write_text(
            '#!/bin/sh\n"$(dirname "$0")/real-native" "$@"\n'
            'status=$?\n'
            'if [ "$2" = "--smoke-hook-suite" ] && [ "$3" = "--unittest-report" ]; then\n'
            '    printf "%s\\n" "$status" >> "$PWD/probe-status"\n'
            'fi\nexit "$status"\n'
        )
        self.native.chmod(0o755)
        suite = self.base / "test_local.py"
        suite.write_text(
            "import unittest\n"
            "class Local(unittest.TestCase):\n"
            "    @unittest.skip('fixture')\n"
            "    def test_skip(self): pass\n"
            "    def test_pass(self): pass\n"
            "    def test_large(self): pass\n"
            "    def id(self):\n"
            "        return super().id() + ('.' + 'é' * 256 if self._testMethodName == 'test_large' else '')\n"
        )
        runner = PROJECT / "scripts/agent_unittest_result.py"
        for name, selector, expected in (
            ("receipt verdict", "test_local.Local.test_skip", {"successful": False}),
            ("ID budget", "test_local.Local.test_large", {"ids_complete": False, "passed_ids": []}),
            ("selector attribution", "test_local.Local.test_pass",
             {"passed_selectors": ["test_local.Local.test_pass"]}),
        ):
            with self.subTest(name):
                pattern = "@selectors:" + json.dumps([selector])
                results = []
                for backend in ("python", "auto"):
                    receipt = self.base / f"{backend}.json"
                    done = self.invoke([sys.executable, str(runner), str(self.base),
                                        str(self.base), pattern, str(receipt)],
                                       MORU_LAUNCHER_BACKEND=backend)
                    self.assertEqual(done.returncode, 0, (done.stdout, done.stderr))
                    results.append(json.loads(receipt.read_text()))
                self.assertEqual(results[0], results[1])
                self.assertEqual({key: results[1][key] for key in expected}, expected)
        self.assertEqual((self.base / "probe-status").read_text().splitlines(), ["0"] * 3)
