"""Verify the real Figma validator after the native file reader declines."""

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from native_pretool_support import PROJECT, environment, prepare


class FigmaValidateLoaded(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="figma-validate-loaded-")
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        prepare(self.base)
        scripts = str(PROJECT / "scripts/figma-handoff")
        with patch.object(sys, "path", [scripts, *sys.path]):
            import figma_validate
        self.validator = figma_validate
        self.fixture = b'{"screens":[{}],"components":[{"componentId":"C","usageCount":3}]}'

    def invoke(self, path, backend):
        stdout, stderr = io.StringIO(), io.StringIO()
        env = {**environment(self.base), "MORU_LAUNCHER_BACKEND": backend}
        with patch.dict(os.environ, env, clear=True), redirect_stdout(stdout), redirect_stderr(stderr):
            code = self.validator.main(["figma_validate.py", str(path)])
        return code, stdout.getvalue(), stderr.getvalue()

    def native(self, path):
        with patch.object(self.validator, "_validate_summary_reference",
                          side_effect=AssertionError("Python schema ran")), patch.object(
                              self.validator, "coverage_report",
                              side_effect=AssertionError("Python coverage ran")), patch.object(
                                  self.validator, "format_report",
                                  side_effect=AssertionError("Python report ran")), patch.object(
                                      self.validator, "_native_report",
                                      wraps=self.validator._native_report) as file_probe:
            actual = self.invoke(path, "auto")
        file_probe.assert_called_once_with(str(path))
        return actual

    def test_fifo(self):
        path = self.base / "summary.fifo"
        os.mkfifo(path)
        results = []
        for invoke in (lambda: self.invoke(path, "python"), lambda: self.native(path)):
            with subprocess.Popen(
                [sys.executable, "-c", "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())", str(path)],
                stdin=subprocess.PIPE,
            ) as writer:
                writer.stdin.write(self.fixture)
                writer.stdin.close()
                results.append(invoke())
                self.assertEqual(0, writer.wait(timeout=5))
        self.assertEqual(1, results[0][0])
        self.assertEqual(*results)

    def test_inherited_descriptor_at_current_offset(self):
        path = self.base / "summary.fd"
        prefix = b"unreadable prefix\n"
        path.write_bytes(prefix + self.fixture)
        with path.open("rb") as source:
            descriptor = f"/dev/fd/{source.fileno()}"
            source.seek(len(prefix))
            expected = self.invoke(descriptor, "python")
            source.seek(len(prefix))
            actual = self.native(descriptor)
        self.assertEqual(1, expected[0])
        self.assertEqual(expected, actual)

    def test_oversized_regular_file_with_small_summary(self):
        path = self.base / "summary.json"
        with path.open("wb") as output:
            output.write(self.fixture)
            padding = b" " * (1024 * 1024)
            for _ in range(64):
                output.write(padding)
        expected = self.invoke(path, "python")
        self.assertEqual(1, expected[0])
        self.assertEqual(expected, self.native(path))
