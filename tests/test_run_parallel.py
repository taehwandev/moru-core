from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import run_parallel

PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"


class ParallelSuiteTests(unittest.TestCase):
    def _run(self, **modules: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as directory:
            for name, source in modules.items():
                (Path(directory) / f"{name}.py").write_text(source)
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                code = run_parallel.main(["--directory", directory, "--jobs", "2"])
        return code, output.getvalue()

    def test_all_passing_modules_are_counted(self) -> None:
        code, output = self._run(test_one=PASSING, test_two=PASSING)
        self.assertEqual(0, code)
        self.assertIn("OK: 2 tests, 2 modules", output)

    def test_a_failure_an_import_error_or_no_modules_fails_the_run(self) -> None:
        failing = PASSING.replace("pass", "self.fail('boom')")
        for broken in (failing, "import not_a_real_module\n"):
            with self.subTest(broken=broken[:20]):
                code, output = self._run(test_ok=PASSING, test_broken=broken)
                self.assertEqual(1, code)
                self.assertIn("--- FAIL test_broken", output)
        self.assertEqual(1, self._run()[0])


if __name__ == "__main__":
    unittest.main()
