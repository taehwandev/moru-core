"""Process contract for the documented isolated overhead report invocation."""

import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_launcher_support import NATIVE
from native_pretool_support import environment

ROOT = Path(__file__).resolve().parents[1]
BINARY = os.environ.get("MORU_TEST_NATIVE_LAUNCHER") or (str(NATIVE) if NATIVE.is_file() else None)


@unittest.skipUnless(BINARY, "requires a local native build or MORU_TEST_NATIVE_LAUNCHER")
class NativeOverheadDirectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.env = environment(self.base)
        self.env.update(NATIVE_BINARY=BINARY, NATIVE_STATUS=str(self.base / "status"), PATH="")
        launcher = self.base / "home/.moru/bin/moru-hook-native"
        launcher.parent.mkdir(parents=True)
        self.pointer = launcher.parent.parent / "moru-root"
        self.pointer.write_text(str(ROOT))
        launcher.write_text(
            '#!/bin/sh\n"$NATIVE_BINARY" "$@"\ncode=$?\n'
            'if [ "$3" = stdout ]; then printf "%s" "$code" > "$NATIVE_STATUS"; fi\n'
            'exit "$code"\n'
        )
        launcher.chmod(0o755)
        self.args = [
            "--projects-dir", str(self.base / "projects"),
            "--timings", str(self.base / "timings.jsonl"),
            "--since", "2026-10-01T00:00:00Z", "--until", "2026-11-01T00:00:00Z",
        ]
        (self.base / "timings.jsonl").write_text(
            '{"hook":"start","timings":{"hook_total":2.675}}\n'
        )

    def invoke(self, *extra, **overrides):
        return subprocess.run(
            [sys.executable, "-I", str(ROOT / "scripts/moru_overhead_report.py"), *self.args, *extra],
            cwd=self.base, env={**self.env, **overrides}, capture_output=True, timeout=12,
        )

    def test_direct_report_uses_rust_with_empty_path(self):
        reference = self.invoke(MORU_LAUNCHER_BACKEND="python")
        status = self.base / "status"
        self.assertFalse(status.exists())
        native = self.invoke(MORU_HOME=str(self.base / "wrong-root"))
        self.assertEqual((0, b""), (native.returncode, native.stderr))
        self.assertEqual((0, b""), (reference.returncode, reference.stderr))
        self.assertEqual("0", status.read_text())
        expected_stamp = json.loads(reference.stdout)["generated_at"]
        native_stamp = json.loads(native.stdout)["generated_at"]
        dt.datetime.fromisoformat(native_stamp)
        self.assertEqual(reference.stdout, native.stdout.replace(
            native_stamp.encode(), expected_stamp.encode(), 1
        ))

    def test_stdout_with_empty_destinations_and_superseded_days_stays_native(self):
        status = self.base / "status"
        for options in (("--out=", "--md="), ("--out=unused", "--out", ""),
                        ("--days=9223372036854775808",),
                        ("--days=-9223372036854775809", "--since=", "--days=1")):
            with self.subTest(options=options):
                status.unlink(missing_ok=True)
                reference = self.invoke(*options, MORU_LAUNCHER_BACKEND="python")
                native = self.invoke(*options)
                self.assertEqual((0, b""), (reference.returncode, reference.stderr))
                self.assertEqual((0, b""), (native.returncode, native.stderr))
                self.assertEqual("0", status.read_text())
                expected, actual = json.loads(reference.stdout), json.loads(native.stdout)
                actual["generated_at"] = expected["generated_at"]
                self.assertEqual(expected, actual)
                self.assertFalse((self.base / "unused").exists())

    def test_file_output_declines_before_python_writes(self):
        output = self.base / "report.json"
        result = self.invoke("--ou", str(output))
        self.assertEqual((0, b"", b""), (result.returncode, result.stdout, result.stderr))
        self.assertEqual("125", (self.base / "status").read_text())
        self.assertIn("generated_at", json.loads(output.read_bytes()))

    def test_source_mismatch_falls_back(self):
        self.pointer.write_text(str(self.base))
        result = self.invoke()
        self.assertEqual((0, b""), (result.returncode, result.stderr))
        self.assertEqual("125", (self.base / "status").read_text())
        self.assertIn("generated_at", json.loads(result.stdout))
