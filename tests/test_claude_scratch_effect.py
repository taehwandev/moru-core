"""A write that only reaches temp is judged by what the command does besides."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_pretool_gate as gate  # noqa: E402
from claude_bash_syntax import scratch_write_target  # noqa: E402
from claude_scratch_effect import effect_beyond_scratch  # noqa: E402
from support import global_state  # noqa: E402


class ScratchEffectTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name).resolve() / "work"
        self.scratch.mkdir()
        self.project = Path(temp.name).resolve() / "project"
        (self.project / ".git").mkdir(parents=True)

    def effect(self, command: str) -> "str | None":
        found = effect_beyond_scratch(
            command.replace("@S", str(self.scratch)).replace("@P", str(self.project)), self.project
        )
        return found[0] if found else None

    def test_scratch_writes_leave_the_rest_to_decide(self) -> None:
        self.assertEqual("read_only", self.effect("rm -f @S/a; git status --short"))
        self.assertEqual("read_only", self.effect("mkdir -p @S/a && ls @S"))
        self.assertEqual("unknown", self.effect("cat > @S/a.py <<'E'\nx = 1 > 0\nE\npython3 @S/a.py"))
        self.assertEqual("unknown", self.effect("python3 - <<'E'\nprint(2 > 1)\nE"))

    def test_any_project_write_keeps_the_verdict(self) -> None:
        for command in (
            "rm -f @S/a; rm -f @P/a",
            "rm -rf @S/../project",
            "cat > @P/a.py <<'E'\nx\nE",
            "cat > @S/a <<'E'\nx\nE\ngit commit -m x",
            "mkdir -p @S/a && cp @S/a b",
            "cd @P && rm -f a",
            "rm -f @S/a $OTHER",
            "rm --no-preserve-root @S/a",
            "echo x > a",
            "python3 - <<'E'\nimport shutil\nshutil.rmtree('x' if 2 > 1 else 'y')\nE",
            "python3 - <<'E'\nimport subprocess\nsubprocess.run(['git', 'push']) if 2 > 1 else 0\nE",
            "bash <<'E'\necho x > a\nE",
            "cat > @S/a.py <<'E'\nrun(['git', 'push'])\nE\npython3 @S/a.py",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.effect(command))

    def test_the_gate_reads_the_text_as_typed(self) -> None:
        def kind(command: str) -> str:
            payload = {"tool_name": "Bash", "cwd": str(self.project),
                       "tool_input": {"command": command.replace("@S", str(self.scratch))}}
            return gate._call_scope(payload, "Bash", self.project)[0]

        self.assertEqual("unknown", kind("cat > @S/a.py <<'E'\nprint(1)\nE\npython3 @S/a.py"))
        self.assertEqual(
            "mutating", kind("cat > @S/a.py <<'E'\nrun(['git', 'push'])\nE\npython3 @S/a.py")
        )

    def test_a_link_from_scratch_into_a_project_is_a_project_write(self) -> None:
        (self.scratch / "link").symlink_to(self.project)
        self.assertIsNone(self.effect("rm -f @S/link/a"))


class SharedTempRootTests(unittest.TestCase):
    def test_only_the_machine_temp_root_itself_is_exempt(self) -> None:
        for root in ("/tmp", "/private/tmp"):
            self.assertTrue(global_state.in_shared_temp_root(Path(root) / ".moru"))
            self.assertFalse(global_state.in_shared_temp_root(Path(root) / "app" / ".moru"))

    def test_a_project_below_temp_keeps_its_state_directory(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            self.assertTrue(scratch_write_target(f"{tmp}/note.md", None))
            (Path(tmp) / ".moru").mkdir()
            self.assertTrue(global_state.is_project_state_dir(Path(tmp) / ".moru"))
            self.assertFalse(scratch_write_target(f"{tmp}/note.md", None))


if __name__ == "__main__":
    unittest.main()
