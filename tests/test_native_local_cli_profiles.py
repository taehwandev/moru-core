"""Ordinary local read-only command paths through the source-bound launcher."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from native_launcher_support import NATIVE
from native_pretool_support import environment, prepare, result


@unittest.skipUnless(NATIVE.is_file(), "source-bound native fixture unavailable")
class LocalCliProfiles(unittest.TestCase):
    def test_ordinary_help_and_read_only_inputs_need_no_python(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            launcher, project = prepare(base)
            empty = base / "empty"
            empty.mkdir()
            reference_path = base / "reference-python"
            reference_path.mkdir()
            (reference_path / "python3").symlink_to(sys.executable)
            (project / "lesson-state/lessons/inbox").mkdir(parents=True)
            env = environment(base)
            env.pop("FORCE_COLOR", None)
            env.pop("LANGUAGE", None)
            env.pop("LC_MESSAGES", None)
            env.update(LANG="C", LC_ALL="C", COLUMNS="80", NO_COLOR="1")
            cases = (
                ["runs-prune", "--help"],
                ["pending-publication", "-h"],
                ["runs-prune", "--project", "missing checkout"],
                ["lessons-compact", "--state-home", "lesson-state"],
            )
            for args in cases:
                with self.subTest(args=args):
                    reference = subprocess.run(
                        [str(launcher), *args], cwd=project,
                        env={**env, "PATH": str(reference_path) + os.pathsep + env.get("PATH", ""),
                             "MORU_LAUNCHER_BACKEND": "python"},
                        capture_output=True, timeout=10,
                    )
                    native = subprocess.run(
                        [str(launcher), *args], cwd=project,
                        env={**env, "PATH": str(empty)}, capture_output=True, timeout=10,
                    )
                    self.assertEqual(0, reference.returncode, reference.stderr)
                    self.assertEqual(result(reference), result(native))
            self.assertEqual([], list((project / "lesson-state/lessons/inbox").iterdir()))
