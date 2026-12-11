"""Resume selects recorded task identity without renaming or guessing a session."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_work_card_resume as resume
import agent_work_cards as cards
import test_agent_work_cards as fixtures
from support.native_probe_transport import NativeProbe, _process_environment

WORK_A, WORK_B = fixtures.WORK_A, fixtures.WORK_B

SESSION = "01a0f571-0366-7863-ba96-0a9aa4ddf9fc"
OTHER_SESSION = "01a0f571-0366-7863-ba96-0a9aa4ddf9fd"


class WorkCardResumeTests(unittest.TestCase):
    setUp = fixtures.WorkCardTests.setUp
    _git = fixtures.WorkCardTests._git

    def test_native_menu_uses_one_repository_snapshot_and_keeps_the_explicit_choice(self):
        menu = [["1. 새 작업 [active, 2026-11-11]", OTHER_SESSION], ["2. old [done, 2026-11-01]", SESSION]]
        with mock.patch.object(NativeProbe, "available", return_value=True), \
                mock.patch.object(NativeProbe, "request", return_value={"menu": menu}) as probe, \
                mock.patch.object(resume, "list_cards", side_effect=AssertionError("list replay")), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as output, \
                mock.patch("builtins.input", return_value="2") as question, \
                mock.patch.object(resume, "require_moru_launcher", return_value="/opt/bin/moru"), \
                mock.patch.object(resume, "_run") as launch:
            launch.return_value.returncode = 7
            self.assertEqual(7, cards._main(["--project", str(self.project), "resume"]))
        probe.assert_called_once_with("--cards-probe", "resume-menu", {"repo": cards.repository_key(self.project)})
        self.assertEqual([row[0] for row in menu], output.getvalue().splitlines()[1:])
        question.assert_called_once_with("> ")
        launch.assert_called_once_with(
            ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION],
            cwd=self.project.resolve(), check=False,
        )

    def test_empty_native_menu_and_cancel_never_launch_or_replay(self):
        with mock.patch.object(NativeProbe, "available", return_value=True), \
                mock.patch.object(NativeProbe, "request", return_value={"menu": []}) as probe, \
                mock.patch.object(resume, "list_cards", side_effect=AssertionError("list replay")), \
                mock.patch("sys.stdout"), mock.patch("builtins.input", return_value="") as question, \
                mock.patch.object(resume, "_run") as launch:
            with self.assertRaisesRegex(ValueError, "no tasks"):
                resume.resume_task(self.project)
            question.assert_not_called()
            probe.return_value = {"menu": [["1. old [done, 2026-11-01]", SESSION]]}
            self.assertEqual(0, resume.resume_task(self.project))
            question.assert_called_once()
            launch.assert_not_called()

    def test_bad_native_menu_declines_the_entire_snapshot_before_display(self):
        first = ["1. stale [done, 2026-11-01]", OTHER_SESSION]
        line = "2. stale [active, 2026-11-11]"
        current = dict(runtime="codex", session_id=SESSION, summary="current", state="done", updated_at="2026")
        for reply in (None, {"menu": [], "extra": 1}, {"menu": {}},
                      {"menu": [first, ["2. invalid"]]}, {"menu": [first, first]},
                      {"menu": [first, [line, "--last"]]}, {"menu": [first, [line, SESSION.upper()]]}):
            with self.subTest(reply=reply), mock.patch.object(NativeProbe, "available", return_value=True), \
                    mock.patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    mock.patch.object(resume, "list_cards", return_value=[current]) as read, \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output, \
                    mock.patch("builtins.input", return_value="1") as question, \
                    mock.patch.object(resume, "require_moru_launcher", return_value="/opt/bin/moru"), \
                    mock.patch.object(resume, "_run") as launch:
                resume.resume_task(self.project)
                probe.assert_called_once()
                read.assert_called_once_with(self.project, include_settled=True)
                self.assertEqual(["1. current [done, 2026]"], output.getvalue().splitlines()[1:])
                question.assert_called_once()
                self.assertEqual(SESSION, launch.call_args.args[0][-1])

    def test_resume_menu_transport_retains_store_but_not_ambient_variables(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root), "MORU_STATE_HOME": str(self.project),
                                         "UNRELATED": "unused"}, clear=True):
            env = _process_environment("--cards-probe", "resume-menu")
            self.assertEqual(str(self.project), env["MORU_STATE_HOME"])
            self.assertNotIn("UNRELATED", env)
            os.environ["PYTHONPATH"] = "custom"
            self.assertIsNone(_process_environment("--cards-probe", "resume-menu"))

    def test_selection_uses_displayed_snapshot_and_returns_native_exit_status(self) -> None:
        cards.open_card(self.project, WORK_A, summary="portfolio image", command="bugfix",
                        runtime="codex", session_id=SESSION)
        cards.settle_card(self.project, WORK_A, "done")
        cards.open_card(self.project, WORK_B, summary="top bar", command="feature",
                        runtime="codex", session_id=OTHER_SESSION)
        output = io.StringIO()
        with mock.patch("sys.stdout", output), mock.patch("builtins.input", return_value="2"), \
                mock.patch.object(resume, "require_moru_launcher", return_value="/opt/bin/moru"), \
                mock.patch.object(resume, "_run") as launch:
            launch.return_value.returncode = 7
            self.assertEqual(7, cards._main(["--project", str(self.project), "resume"]))
        self.assertIn("1. top bar", output.getvalue())
        self.assertIn("2. portfolio image [done", output.getvalue())
        launch.assert_called_once_with(
            ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION],
            cwd=self.project.resolve(),
            check=False,
        )

    def test_missing_launcher_refuses_without_spawning(self) -> None:
        cards.open_card(self.project, WORK_A, summary="portfolio image", command="bugfix",
                        runtime="codex", session_id=SESSION)
        with mock.patch("sys.stdout"), mock.patch("builtins.input", return_value="1"), \
                mock.patch.object(resume, "require_moru_launcher", side_effect=FileNotFoundError("Install moru")), \
                mock.patch.object(resume, "_run") as launch:
            with self.assertRaises(FileNotFoundError) as raised:
                resume.resume_task(self.project)
        self.assertIn("Install moru", str(raised.exception))
        launch.assert_not_called()

    def test_cancel_invalid_and_eof_never_launch_a_session(self) -> None:
        cards.open_card(self.project, WORK_A, summary="work", command="task", runtime="codex", session_id=SESSION)
        with mock.patch("sys.stdout"), mock.patch.object(resume, "_run") as launch:
            for answer in ("0", "2", "-1", "latest", "١"):
                with mock.patch("builtins.input", return_value=answer), self.assertRaises(ValueError):
                    resume.resume_task(self.project)
            with mock.patch("builtins.input", return_value=""):
                self.assertEqual(0, resume.resume_task(self.project))
            for interrupt in (EOFError, KeyboardInterrupt):
                with mock.patch("builtins.input", side_effect=interrupt):
                    self.assertEqual(0, resume.resume_task(self.project))
            launch.assert_not_called()

    def test_removed_worktree_still_resumes_in_the_selected_repository(self) -> None:
        worktree = self.root / "linked"
        self._git("worktree", "add", "-q", str(worktree), "-b", "resume")
        cards.open_card(worktree, WORK_A, summary="work", command="task", runtime="codex", session_id=SESSION)
        self._git("worktree", "remove", str(worktree))
        with mock.patch("sys.stdout"), mock.patch("builtins.input", return_value="1"), \
                mock.patch.object(resume, "require_moru_launcher", return_value="/opt/bin/moru"), \
                mock.patch.object(resume, "_run") as launch:
            resume.resume_task(self.project)
        launch.assert_called_once_with(
            ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION],
            cwd=self.project,
            check=False,
        )

    def test_legacy_binding_requires_evidence_for_that_exact_work(self) -> None:
        cards.open_card(self.project, WORK_A, summary="old", command="task")
        [card] = cards.list_cards(self.project)
        path = self.project / ".moru" / "runs" / WORK_A / "preflight.json"
        path.parent.mkdir(parents=True)
        for work, runtime, expected in ((WORK_B, "codex", ""), (WORK_A, "claude", ""),
                                         (WORK_A, "codex", SESSION)):
            path.write_text(json.dumps({"work": {"id": work},
                                        "runtime_session": {"runtime": runtime, "session_id": SESSION}}))
            self.assertEqual(expected, resume._session_id(card))
        for runtime, session in (("codex", "--last"), ("claude", SESSION), ("codex", "")):
            self.assertEqual("", resume._session_id({**card, "runtime": runtime, "session_id": session}))

    def test_empty_or_unbound_board_never_opens_a_picker_or_creates_state(self) -> None:
        with mock.patch("builtins.input") as question, self.assertRaises(ValueError):
            resume.resume_task(self.project)
        question.assert_not_called()
        self.assertFalse((self.root / "state-home").exists())
        cards.open_card(self.project, WORK_A, summary="unbound", command="task")
        with self.assertRaises(ValueError):
            resume.resume_task(self.project)

    def test_default_project_is_the_current_directory(self) -> None:
        with mock.patch.object(cards.Path, "cwd", return_value=self.project), \
                mock.patch.object(resume, "resume_task", return_value=0) as picker:
            self.assertEqual(0, cards._main(["resume"]))
        picker.assert_called_once_with(self.project.resolve())

    def test_real_cli_selects_the_recorded_session_without_changing_work_state(self) -> None:
        cards.open_card(self.project, WORK_A, summary="portfolio image", command="bugfix",
                        runtime="codex", session_id=SESSION)
        executable = self.root / "bin" / "moru"
        executable.parent.mkdir()
        executable.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                              "print(json.dumps({'args': sys.argv[1:], 'cwd': os.getcwd()}))\n")
        executable.chmod(0o700)
        environment = {
            **os.environ,
            "MORU_CLI_BIN": "",
            "HOME": str(self.root / "no-home"),
            "PATH": str(executable.parent) + os.pathsep + os.environ["PATH"],
        }
        result = subprocess.run([sys.executable, str(Path(cards.__file__)), "resume"],
                                cwd=self.project, env=environment, input="1\n", text=True,
                                capture_output=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("1. portfolio image", result.stdout)
        self.assertIn(
            json.dumps({"args": ["codex", "--harness", "--", "resume", SESSION], "cwd": str(self.project.resolve())}),
            result.stdout,
        )
        self.assertEqual("active", cards.list_cards(self.project)[0]["state"])

    def test_real_cli_refuses_when_moru_launcher_missing(self) -> None:
        cards.open_card(self.project, WORK_A, summary="portfolio image", command="bugfix",
                        runtime="codex", session_id=SESSION)
        empty_bin = self.root / "empty-bin"
        empty_bin.mkdir()
        git_bin = os.path.realpath(subprocess.check_output(["which", "git"], text=True).strip())
        (empty_bin / "git").symlink_to(git_bin)
        environment = {
            **os.environ,
            "MORU_CLI_BIN": "",
            "HOME": str(self.root / "no-home"),
            "PATH": str(empty_bin),
        }
        result = subprocess.run([sys.executable, str(Path(cards.__file__)), "resume"],
                                cwd=self.project, env=environment, input="1\n", text=True,
                                capture_output=True, check=False)
        self.assertEqual(2, result.returncode)
        self.assertIn("Install moru", result.stderr)
