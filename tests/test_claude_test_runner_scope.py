"""Tests running a named second project need that project's admission."""

from __future__ import annotations

import os
import shlex
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_claude_temp_checkout_scratch import _Fixture, _git
from test_claude_pretool_gate import _decide, _decision_of, _reason
import claude_bash_readonly as readonly
import claude_pretool_finished_admission as finished
import claude_pretool_gate as gate


class NamedProjectTestRuns(_Fixture):
    def _queued_bash(self, command: str, cwd: Path, *, single: bool = False) -> str:
        code, output = _decide({
            "tool_name": "Bash", "session_id": "temp-checkout-scratch",
            "cwd": str(cwd), "tool_input": {"command": command},
        })
        self.assertEqual(0, code)
        self.assertEqual("deny", _decision_of(output))
        action = "run --passthrough" if single else "start"
        self.assertIn(f"agent_shell_run.py {action}", _reason(output))
        self.assertIn(shlex.quote(command), _reason(output))
        with patch.dict(os.environ, MORU_SHELL_RUN_DIR=str(self.base / "runner")):
            return self._bash(command, cwd=cwd)

    def _assert_protected(self, command: str) -> None:
        # A protected checkout stays denied even after queue admission.
        self.assertEqual("deny", self._bash(command, cwd=self.bench))
        with patch.dict(os.environ, MORU_SHELL_RUN_DIR=str(self.base / "runner")):
            self.assertEqual("deny", self._bash(command, cwd=self.bench))

    def _kind(self, command: str, cwd: Path) -> str:
        payload = {"tool_input": {"command": command}}
        effective, tokens, simple = readonly.bash_invocation(payload, cwd)
        return readonly.bash_command_kind(tokens, simple, effective)

    def test_unittest_discovery_of_real_project_is_not_scratch(self) -> None:
        command = f"python3 -m unittest discover -s {self.project}"
        self.assertEqual("mutating", self._kind(command, self.bench))
        self.assertIn(self.project, gate._call_scope(
            {"tool_name": "Bash", "tool_input": {"command": command}},
            "Bash", self.bench,
        ).roots)
        self._assert_protected(command)

    def test_a_compound_test_run_cannot_hide_its_target(self) -> None:
        for command in (
            f"echo $(python3 -m unittest discover -s {self.project})",
            f"python3 -m unittest discover -s {self.project} | tail -1",
            f"pytest {self.project} && echo done",
            f"echo ready && cd {self.bench} && python3 -m unittest discover -s {self.project}",
            f"echo ready && cd {self.project} && pytest",
            f"echo ready && cd {self.bench} && env pytest {self.project}",
            'echo ready && cd "$MORU_HOME" && pytest',
        ):
            with self.subTest(command=command):
                # The compound line cannot be read, so it defers, never approves.
                self.assertEqual("defer", self._queued_bash(command, cwd=self.bench))

    def test_compound_local_test_runs_still_work(self) -> None:
        (self.project / "docs").mkdir()
        for command in (
            f"echo ready && cd {self.bench} && pytest docs",
            f"echo ready && cd {self.bench / 'docs'} && python3 -m unittest discover -s .",
        ):
            with self.subTest(command=command):
                self.assertEqual("allow", self._queued_bash(command, cwd=self.bench))
        self.assertEqual("allow", self._queued_bash(
            f"echo ready && cd {self.project / 'docs'} && pytest .",
            cwd=self.project,
        ))

    def test_compound_relative_targets_and_repeated_cd_are_governed(self) -> None:
        (self.bench / "docs" / "real").symlink_to(self.project, target_is_directory=True)
        for command in (
            f"echo ready && cd {self.bench / 'docs'} && pytest real",
            f"echo ready && cd {self.bench / 'docs'} && cd real && pytest",
            f"echo ready && cd {self.bench} && cd {self.project} && pytest",
        ):
            with self.subTest(command=command):
                self.assertEqual("defer", self._queued_bash(command, cwd=self.bench))

    def test_pytest_and_option_paths_into_real_project_are_governed(self) -> None:
        (self.bench / "real").symlink_to(self.project, target_is_directory=True)
        for command in (
            f"pytest {self.project}",
            f"python3 -m pytest --rootdir={self.project}",
            f"pytest --override-ini=cache_dir={self.project}",
            f"pytest -c {self.project / 'pytest.ini'}",
            f"pytest {self.project / 'test_x.py'}::TestX",
            "python3 -m unittest discover -s real",
            f"python3 -m unittest discover -s {self.bench / 'real'}",
            f"python3 -m unittest discover -s {os.path.relpath(self.project, self.bench)}",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", self._kind(command, self.bench))
                self._assert_protected(command)

    def test_pytest_addopts_cannot_hide_another_projects_output(self) -> None:
        for command in (
            f"python3 -m pytest -o addopts=--junitxml={self.project / 'report.xml'} -q",
            f"python3 -m pytest --override-ini=addopts='--junitxml {self.project / 'report.xml'}' -q",
            f"python3 -m pytest -o addopts='--basetemp {self.project / 'temp'}' -q",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", self._kind(command, self.bench))
                self._assert_protected(command)

        local = f"python3 -m pytest -o addopts='-q --junitxml={self.bench / 'report.xml'}'"
        self.assertEqual("read_only", self._kind(local, self.bench))
        self.assertEqual("allow", self._queued_bash(local, cwd=self.bench))

    def test_own_and_temp_test_targets_stay_run_free(self) -> None:
        for command in (
            "python3 -m unittest discover -s docs",
            "python3 -m unittest tests.test_x",
            "pytest docs -q",
            "python3 -m pytest docs",
            "pytest",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", self._kind(command, self.bench))
                self.assertEqual("allow", self._queued_bash(
                    command, cwd=self.bench, single=command == "python3 -m unittest tests.test_x",
                ))
        self.assertEqual("read_only", self._kind(
            "python3 -m unittest discover -s .", self.project,
        ))

    def test_a_named_projects_existing_run_admits_its_tests(self) -> None:
        from test_claude_pretool_gate import _write_preflight

        origin = self.base / "home" / "other-origin"
        origin.mkdir(parents=True)
        (origin / "AGENTS.md").write_text("Uses moru-hook.\n")
        (origin / ".gitignore").write_text(".moru/\n")
        _git("init", "-q", "-b", "main", cwd=origin)
        _git("add", ".", cwd=origin)
        _git("commit", "-q", "-m", "init", cwd=origin)
        # Its linked worktree: a governed main checkout now meets the default
        # isolation, and only a workflow start should stand in the way here.
        other = self.base / "home" / "other"
        _git("worktree", "add", "-q", "-b", "work", str(other), cwd=origin)
        command = f"python3 -m unittest discover -s {other}"
        self.assertEqual("defer", self._queued_bash(command, cwd=self.bench))
        _write_preflight(other, "temp-checkout-scratch")
        _write_preflight(self.bench, "temp-checkout-scratch")
        self.assertEqual("allow", self._queued_bash(command, cwd=self.bench))

    def test_finish_does_not_admit_a_chained_external_test_run(self) -> None:
        def published(_root, _session, segment, _runs, _cwd):
            return segment[:2] == ["git", "push"]

        with patch.object(finished, "publishes_finished_work", side_effect=published):
            self.assertFalse(finished.publishes_finished_command(
                self.bench, "temp-checkout-scratch",
                f"git push && python3 -m unittest discover -s {self.project}",
                self.bench, None,
            ))
            self.assertTrue(finished.publishes_finished_command(
                self.bench, "temp-checkout-scratch",
                "git push && python3 -m unittest discover -s docs",
                self.bench, None,
            ))


class TestPatternsAreNotPaths(_Fixture):
    """File patterns and expressions name tests, not places the run goes."""

    def setUp(self) -> None:
        super().setUp()
        (self.project / "tests").mkdir()
        self.other = self.base / "home" / "other"
        self.other.mkdir(parents=True)
        _git("init", "-q", "-b", "work", cwd=self.other)

    def _kind(self, command: str) -> str:
        payload = {"tool_input": {"command": command}}
        effective, tokens, simple = readonly.bash_invocation(payload, self.project)
        return readonly.bash_command_kind(tokens, simple, effective)

    def test_patterns_expressions_and_local_paths_stay_read_only(self) -> None:
        tests = self.project / "tests"
        for command in (
            'python3 -m unittest discover -s tests -p "test_*.py"',
            "/opt/homebrew/bin/python3.14 -W ignore -m unittest discover -q -b"
            f' -s {tests} -t {tests} -p "test_*.py"',
            "python3 -m unittest discover -s tests --pattern=test_*.py",
            "python3 -m unittest -k test_*_fast tests.test_x",
            "python3 -m unittest discover -s tests",
            "pytest tests/x.py::A::b",
            "pytest tests/x.py::test_case[a-b]",
            'pytest -k "not slow" tests',
            'pytest -k "a or b" tests',
            "pytest -m 'slow and not net' -p no:cacheprovider tests",
            "pytest -x -q",
            "pytest --maxfail=1 tests",
            "pytest --tb=short -n 4 --durations 10 tests",
            "pytest tests/test_*.py",
            "pytest test_*.py",
            "pytest -o python_files=test_*.py tests",
            f"python3 -m unittest discover -s {self.temp / 'x'}",
            f"pytest --junitxml={self.temp / 'x.xml'} tests",
            f"pytest --basetemp {self.temp / 'bt'} tests",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", self._kind(command))

    def test_paths_into_another_project_stay_governed(self) -> None:
        for command in (
            f"python3 -m unittest discover -s {self.other / 'web'}",
            f"pytest {self.other / 'tests'}",
            f"pytest {self.other}/tests/test_*.py",
            f'python3 -m unittest discover -s {self.other} -p "test_*.py"',
            f"pytest --junitxml={self.other / 'x.xml'} tests",
            f"pytest --rootdir {self.other} tests",
            f"pytest -c {self.other / 'pytest.ini'} tests",
            f"pytest --basetemp={self.other / 'bt'} tests",
            f"pytest -k slow {self.other}",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", self._kind(command))


if __name__ == "__main__":
    unittest.main()
