"""`start --create-project` unblocks an approved new repository without widening any refusal."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "agent-hook.py"


def _start(project: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HOOK), "start", "--project", str(project), "--rules", str(ROOT),
         "--command", "small-change", "--request", "create the approved repo", *extra],
        capture_output=True, text=True, check=False,
    )


class CreateProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def test_approved_write_creates_and_initialises_a_new_child_directory(self):
        project = self.base / "moru-lens"
        done = _start(project, "--create-project", "--approved-effect", "local_write")
        self.assertNotIn("expected a directory", done.stderr)
        self.assertTrue((project / ".git").exists())

    def test_requested_effect_alone_also_counts_as_a_write_request(self):
        project = self.base / "requested"
        _start(project, "--create-project", "--requested-effect", "local_write")
        self.assertTrue(project.is_dir())

    def test_refusals_stay_and_create_nothing(self):
        cases = {
            "no_flag": ("no_flag", ["--approved-effect", "local_write"]),
            "read_only": ("read_only", ["--create-project", "--read-only", "--approved-effect", "local_write"]),
            "no_effect": ("no_effect", ["--create-project"]),
            "read_effect": ("read_effect", ["--create-project", "--approved-effect", "read"]),
            "prohibited": ("prohibited", ["--create-project", "--approved-effect", "local_write",
                                           "--prohibited-effect", "local_write"]),
        }
        for name, (child, extra) in cases.items():
            with self.subTest(name):
                done = _start(self.base / child, *extra)
                self.assertNotEqual(0, done.returncode)
                self.assertIn("expected a directory", done.stderr)
                self.assertFalse((self.base / child).exists())

    def test_missing_parent_is_never_created(self):
        done = _start(self.base / "no-parent" / "child", "--create-project", "--approved-effect", "local_write")
        self.assertNotEqual(0, done.returncode)
        self.assertFalse((self.base / "no-parent").exists())

    def test_other_hooks_never_create_a_project(self):
        project = self.base / "review-target"
        done = subprocess.run(
            [sys.executable, str(HOOK), "review", "--project", str(project), "--rules", str(ROOT),
             "--create-project", "--approved-effect", "local_write"],
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(0, done.returncode)
        self.assertFalse(project.exists())


if __name__ == "__main__":
    unittest.main()
