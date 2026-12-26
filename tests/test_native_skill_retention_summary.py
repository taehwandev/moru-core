"""Exercise the operator report through the actual read-only native transport."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_global_lessons import lesson_summary
import agent_skill_retention as retention
from native_launcher_support import NATIVE
from native_pretool_support import PROJECT, environment


class NativeSkillRetentionSummaryTests(unittest.TestCase):
    def test_report_matches_python_and_leaves_fixture_unchanged(self):
        binary = os.environ.get("MORU_TEST_SKILL_SUMMARY_BIN") or (NATIVE if NATIVE.is_file() else None)
        if not binary:
            self.skipTest("requires a local native build or MORU_TEST_SKILL_SUMMARY_BIN")
        with tempfile.TemporaryDirectory() as name:
            base = Path(name).resolve()
            env = environment(base)
            home = Path(env["HOME"]) / ".moru"
            (home / "bin").mkdir(parents=True)
            (home / "moru-root").write_text(str(PROJECT), encoding="utf-8")
            (home / "bin/moru-hook-native").symlink_to(Path(binary).resolve(strict=True))
            state = Path(env["MORU_STATE_HOME"])
            root = state / "skill-learning"
            observations = root / "observations"
            observations.mkdir(parents=True)
            (observations / ".json").touch()
            (observations / "ignored.JSON").touch()
            (observations / "directory.json").mkdir()
            (observations / "alias.json").symlink_to(".json")
            (observations / "dangling.json").symlink_to("missing")
            (root / "review-queue").mkdir()
            (root / "review-queue/ready.json").touch()
            before = sorted(state.rglob("*"))
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                expected = lesson_summary()["skill_learning"]
            self.assertEqual(
                {"observations": 2, "review_ready": 1, "staged": 0, "completed": 0, "drafts": 0},
                expected,
            )
            with patch.dict(os.environ, env, clear=True), patch.object(
                retention, "_json_count", side_effect=AssertionError("Unexpected Python fallback")
            ):
                self.assertEqual(expected, lesson_summary()["skill_learning"])
            self.assertEqual(before, sorted(state.rglob("*")))

            # Directory aliases are delegated to Python, preserving its glob behavior.
            (root / "drafts").symlink_to("review-queue", target_is_directory=True)
            with patch.dict(os.environ, env, clear=True), patch.object(
                retention, "_json_count", wraps=retention._json_count
            ) as reference:
                self.assertEqual({**expected, "drafts": 1}, lesson_summary()["skill_learning"])
                self.assertEqual(reference.call_count, 5)
