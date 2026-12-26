"""gate-batch previews the structure review that the review hook will run."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from agent_review_structure_preview import structure_review_preview


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


class StructureReviewPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _git(self.root, "init", "-q")
        _git(self.root, "config", "user.email", "t@example.com")
        _git(self.root, "config", "user.name", "t")
        self.source = self.root / "big.py"
        self.source.write_text("".join(f"VALUE_{i} = {i}\n" for i in range(320)), encoding="utf-8")
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_absent_refs_are_batched_but_a_later_preview_sees_new_base(self):
        from support.git_read_scope import git_read_scope
        from agent_structure_rule_config import resolve_structure_config_base_ref

        def preview_calls():
            with patch.object(subprocess, "run", wraps=subprocess.run) as run:
                lines = structure_review_preview(self.root)
            self.assertEqual([], lines)
            return [args.args[0] for args in run.call_args_list]

        _git(self.root, "branch", "-M", "main")
        with git_read_scope():
            first = preview_calls()
            self.assertEqual(1, sum(cmd[:2] == ["git", "show-ref"] for cmd in first))
            self.assertNotIn(["git", "rev-parse", "--verify", "--quiet", "origin/main"], first)
            _git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
            second = preview_calls()
            self.assertIn(["git", "rev-parse", "--verify", "--quiet", "origin/main"], second)
            self.assertEqual("origin/main", resolve_structure_config_base_ref(self.root)[1])

    def test_clean_tree_previews_nothing(self) -> None:
        self.assertEqual([], structure_review_preview(self.root))

    def test_large_changed_file_names_the_evidence_review_will_require(self) -> None:
        with self.source.open("a", encoding="utf-8") as handle:
            handle.write("EXTRA = 1\n")
        lines = structure_review_preview(self.root)
        self.assertEqual(1, len(lines))
        self.assertIn("--structure-review-evidence", lines[0])
        self.assertIn("big.py", lines[0])

    def test_oversized_block_is_previewed_as_a_failure(self) -> None:
        body = "".join(f"    x_{i} = {i}\n" for i in range(130))
        (self.root / "small.py").write_text(f"def long():\n{body}", encoding="utf-8")
        lines = structure_review_preview(self.root)
        self.assertTrue(any("will fail on" in line and "small.py" in line for line in lines), lines)

    def test_changed_path_count_over_default_limit_is_previewed(self) -> None:
        for index in range(27):
            (self.root / f"mod_{index}.py").write_text(f"X = {index}\n", encoding="utf-8")
        lines = structure_review_preview(self.root)
        self.assertTrue(
            any("working tree has 27 changed paths" in line and "--max-changed-paths 27" in line for line in lines),
            lines,
        )


if __name__ == "__main__":
    unittest.main()
