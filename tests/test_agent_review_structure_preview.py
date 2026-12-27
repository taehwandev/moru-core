"""gate-batch previews the structure review that the review hook will run."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_structure_preview as preview
from agent_review_structure_preview import structure_review_preview
from support.lifecycle_probes import LifecycleProbe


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


class GatePreviewBaselineTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        trace = patch.dict(os.environ)
        trace.start()
        self.addCleanup(trace.stop)
        for key in list(os.environ):
            if key.startswith("GIT_TRACE"):
                del os.environ[key]
        self.root = Path(scratch.name).resolve()
        _git(self.root, "init", "-q")
        _git(self.root, "config", "user.email", "t@example.com")
        _git(self.root, "config", "user.name", "t")
        self.long = self.root / "long.py"
        self.other = self.root / "second file.py"
        self.long.write_bytes(b"def old():\r\n" + b"    pass\r\n" * 129)
        self.other.write_text("def new(): pass\n")
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-qm", "fixture")
        self.long.write_bytes(b"# edited\n" + self.long.read_bytes())
        self.other.write_text("def new():\n" + "    pass\n" * 130)

    def preview(self, hook):
        commands = []
        launch = subprocess.Popen.__init__

        def count(process, argv, *args, **kwargs):
            if argv[:2] in (["git", "cat-file"], ["git", "show"]):
                commands.append(argv)
            launch(process, argv, *args, **kwargs)

        with LifecycleProbe.scope(hook), patch.object(subprocess.Popen, "__init__", count):
            lines = structure_review_preview(self.root)
        return lines, commands

    def test_one_git_batch_preserves_inherited_and_new_block_findings(self):
        for hook in ("gate", "gate-batch"):
            lines, commands = self.preview(hook)
            self.assertTrue(any("will fail" in line and self.other.name in line for line in lines), lines)
            self.assertTrue(any("require --structure-review-evidence" in line and "long.py" in line
                                for line in lines), lines)
            self.assertEqual([["git", "cat-file", "--batch"]], [c for c in commands if c[1] == "cat-file"])
            self.assertFalse([c for c in commands if c[1] == "show" and c[2].endswith(".py")])

    def test_next_preview_rereads_head_and_never_exempts_a_growing_block(self):
        self.assertTrue(any("will fail" in line and self.other.name in line for line in self.preview("gate")[0]))
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-qm", "new baseline")
        self.long.write_text(self.long.read_text() + "    pass\n")
        self.other.write_text("# change\n" + self.other.read_text())
        lines, _ = self.preview("gate-batch")
        failures = [line for line in lines if "will fail" in line]
        self.assertEqual(1, len(failures))
        self.assertIn(self.long.name, failures[0])
        self.assertNotIn(self.other.name, failures[0])

    def test_partial_batch_never_hides_the_new_violation(self):
        expected, _ = self.preview("gate")
        # One complete but misleading baseline, then a truncated frame.
        body = self.other.read_bytes()
        first = b"a" * 40 + b" blob " + str(len(body)).encode() + b"\n" + body + b"\n"
        with patch.object(preview, "_read_head_batch", return_value=first + first[:-1]):
            actual, commands = self.preview("gate")
        self.assertEqual(expected, actual)
        for path in (self.long, self.other):
            self.assertIn(["git", "show", "HEAD:" + path.name], commands)

    def test_read_failure_uses_original_checks(self):
        expected, _ = self.preview("gate")
        with patch.object(preview, "_read_head_batch", side_effect=OSError):
            actual, commands = self.preview("gate")
        self.assertEqual(expected, actual)
        self.assertIn(["git", "show", "HEAD:" + self.other.name], commands)

    def test_over_limit_batch_keeps_both_findings(self):
        expected, _ = self.preview("gate")
        with patch.object(preview, "_BATCH_LIMIT", 16):
            actual, commands = self.preview("gate")
        self.assertEqual(expected, actual)
        self.assertIn(["git", "cat-file", "--batch"], commands)
        self.assertIn(["git", "show", "HEAD:" + self.long.name], commands)
        self.assertIn(["git", "show", "HEAD:" + self.other.name], commands)

    def test_tracing_keeps_individual_git_reads(self):
        with patch.dict(os.environ, GIT_TRACE="0"):
            lines, commands = self.preview("gate")
        self.assertTrue(any("will fail" in line for line in lines))
        self.assertNotIn(["git", "cat-file", "--batch"], commands)
        self.assertIn(["git", "show", "HEAD:" + self.other.name], commands)


class PreviewBatchInputTests(unittest.TestCase):
    def test_ambiguous_or_unrepresentable_queries_stay_on_git_show(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(preview, "_read_head_batch") as read:
            root = Path(directory)
            names = ["a\nb.py", "a\rb.py", "../a.py", "x" * 4096]
            if os.name == "posix":
                (root / "HEAD:collision.py").touch()
                names.append("collision.py")
            for name in names:
                paths = [Path(name), Path("second.py")]
                metadata = {str(p): {"status": "M"} for p in paths}
                self.assertEqual({}, preview._preview_baselines(root, paths, metadata))
            read.assert_not_called()

    def test_git_show_text_semantics_and_strict_framing(self):
        paths = [Path("one.py"), Path("two.py")]
        blob = b"\x1b[31mred\x1b[0m\r\nline\r"
        raw = b"a" * 40 + b" blob " + str(len(blob)).encode() + b"\n" + blob + b"\n"
        empty = b"b" * 64 + b" blob 0\n\n"
        self.assertEqual({paths[0]: "red\nline\n", paths[1]: ""}, preview._decode_head_batch(paths, raw + empty))
        for other in (b"", b"HEAD:two.py missing\n", empty[:-1], empty + b"x",
                      empty.replace(b"blob", b"tree"), empty.replace(b" 0", b" -1")):
            self.assertEqual({}, preview._decode_head_batch(paths, raw + other))


if __name__ == "__main__":
    unittest.main()
