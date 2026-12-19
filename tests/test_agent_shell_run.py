import argparse
import io
import json
import os
import re
import runpy
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import agent_shell_run as runner
import agent_sub_run as sub


def assert_no_direct_notifications(source):
    if re.search(r"osascript|display notification|terminal-notifier|NSUserNotification|UNUserNotificationCenter", source):
        raise AssertionError("shell runners must not issue system notifications")


class ShellRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fail before launching any real child, even if the old path returns.
        assert_no_direct_notifications(Path(runner.__file__).read_text())
        assert_no_direct_notifications((SCRIPTS.parent / "native/checkout-identity/src/shell_run_process.rs").read_text())

    def test_hq_stop_only_signals_the_supervisors_live_child(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            worktree = project / ".moru/worktrees/hq-work"
            worktree.mkdir(parents=True)
            hq = project / ".moru/hq"
            sub._write_atomic(hq / "runs/hq-1/status.json",
                              {"runId": "hq-1", "parentSessionId": "leader"})
            sub._write_atomic(hq / "sub-requests/subreq-1.processed.json",
                              {"runId": "hq-1", "workDir": str(worktree)})
            with patch.dict(os.environ, {"MORU_HQ_ATTEMPT_RUN_ID": "hq-1", "MORU_SESSION_ID": "leader"}):
                argv = [sys.executable, runner.__file__, "run", "--project", str(worktree),
                        "--name", "probe", "--", sys.executable, "-c", "import time; time.sleep(30)"]
                with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) as worker, \
                        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) as foreign:
                    try:
                        folder = Path(worker.stdout.readline().split(" · ", 1)[1].strip())
                        with self.assertRaisesRegex(ValueError, "invalid tracked shell run id"):
                            sub.stop_shell_run(project, "hq-1", str(foreign.pid))
                        with patch.dict(os.environ, {"MORU_SESSION_ID": "other"}), self.assertRaises(ValueError):
                            sub.stop_shell_run(project, "hq-1", folder.name)
                        self.assertFalse((folder / "control.json").exists())
                        sub.stop_shell_run(project, "hq-1", folder.name)
                        self.assertEqual(130, worker.wait(timeout=10))
                        self.assertIsNone(foreign.poll())
                        self.assertEqual("stopped", json.loads((folder / "status.json").read_text())["state"])
                    finally:
                        foreign.terminate()
                        if worker.poll() is None:
                            worker.terminate()

    def test_native_exec_requires_matching_source_and_action_capability(self):
        for action in ("step", "start", "run"):
            for source, token in ((SCRIPTS.parent, b"shell-run-v1\n"),
                                  (SCRIPTS.parent, b""), (Path("/other"), b"shell-run-v1\n")):
                argv = [action, "/local/run", "a literal argument"]
                probe = subprocess.CompletedProcess([], 0, token, b"")
                with (self.subTest(action=action, source=source, token=token),
                      patch.dict("os.environ", {"MORU_LAUNCHER_BACKEND": "auto"}),
                      patch.object(Path, "is_file", return_value=True),
                      patch.object(Path, "read_text", return_value=str(source)),
                      patch.object(subprocess, "run", return_value=probe) as check,
                      patch.object(os, "execv") as execute):
                    runner.execute_native(argv)
                    if source != SCRIPTS.parent:
                        check.assert_not_called()
                    else:
                        self.assertEqual(["--shell-run-v1", f"{action}-capability"], check.call_args.args[0][-2:])
                    if source == SCRIPTS.parent and token:
                        self.assertEqual(argv, execute.call_args.args[1][-3:])
                    else:
                        execute.assert_not_called()

    def test_long_runs_uses_native_status_when_the_probe_handles_it(self):
        script = runpy.run_path(str(SCRIPTS / "agent-os-status.py"))
        main = script["main"]
        with patch.object(sys, "argv", ["agent-os-status.py", "--long-runs"]), \
                patch.dict(main.__globals__, {"_native_cli": lambda argv: 0,
                                              "show_long_runs": self.fail}):
            self.assertEqual(0, main())

    def test_child_phase_survives_exit_and_notification_failure_preserves_result(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            command = [sys.executable, str(SCRIPTS / "agent_shell_run.py"), "step", "measuring"]
            child = "import subprocess,sys; subprocess.run(sys.argv[1:-1],check=True); sys.exit(77)"
            args = argparse.Namespace(project=project, name="comparison", timeout=None,
                                      quota_exit_code=77, command=[sys.executable, "-c", child, *command, "argv-canary"])
            with patch.dict(os.environ, {"CI": "", "MORU_LAUNCHER_BACKEND": "python"}), \
                    patch.object(subprocess, "run", side_effect=AssertionError("unexpected subprocess")), \
                    redirect_stdout(io.StringIO()):
                receipts = []
                def unavailable(path):
                    receipts.append(json.loads(path.read_bytes()))
                    raise OSError("app unavailable")
                self.assertEqual(77, runner.run(args, notifier=unavailable))
            self.assertEqual("quota_limited", receipts[0]["state"])
            path, = project.glob(".moru/shell-runs/*/status.json")
            state = json.loads(path.read_bytes())
            self.assertEqual(("quota_limited", "measuring", 77), (state["state"], state["phase"], state["exitCode"]))
            self.assertNotIn("argv-canary", path.read_text())
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertEqual(0o600, (path.parent / state["log"]).stat().st_mode & 0o777)

    def test_ci_suppresses_injected_notifier(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"CI": "true"}):
            args = argparse.Namespace(project=Path(folder), name="probe", timeout=None,
                                      quota_exit_code=None, command=[sys.executable, "-c", "pass"])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(0, runner.run(args, notifier=lambda _: self.fail("notification in CI")))

    def test_shell_runners_have_no_direct_os_notification_path(self):
        # Negative control: the former command would fail before a child starts.
        with self.assertRaises(AssertionError):
            assert_no_direct_notifications('Command::new("/usr/bin/osascript")')

    def test_long_run_timestamp_truthiness_precedes_iso_parsing(self):
        show = runpy.run_path(str(SCRIPTS / "agent-os-status.py"))["show_long_runs"]
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            path = project / ".moru/hq/runs/local/status.json"
            path.parent.mkdir(parents=True)
            for value in (False, 0, [], {}, True, [1], float("nan")):
                path.write_text(json.dumps({"state": "done", "startedAt": "2020-01-01T00:00:00Z",
                                            "updatedAt": value, "lastStep": "private"}))
                with redirect_stdout(io.StringIO()) as out:
                    show(project)
                line = out.getvalue().splitlines()[-1]
                self.assertEqual("—" if value else "2020-01-01T00:00:00+00:00", line.split("\t")[4])
                self.assertIn("\t완료\t", line)
                self.assertNotIn("private", line)

    def test_list_reads_existing_hq_records_and_never_finalizes_stale_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / ".moru/hq/runs"
            records = {"limited": {"state": "failed", "quotaLimited": True}, "failed": {"state": "failed"},
                       "old": {"state": "running"}, "finished": {"state": "done"}}
            for name, fields in records.items():
                path = root / name / "status.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({**fields, "updatedAt": "2020-01-01T00:00:00Z", "lastStep": "private text"}))
            link = root / "alias"
            os.symlink(root / "old", link)
            before = (root / "old/status.json").read_bytes()
            result = subprocess.run([sys.executable, SCRIPTS / "agent-os-status.py", "--project", folder, "--long-runs"],
                                    capture_output=True, text=True, check=True)
            for name, label in {"limited": "사용 한도 중단", "old": "확인 필요", "failed": "실패", "finished": "완료"}.items():
                self.assertIn(f"HQ\t{label}\t{name}\t", result.stdout)
            self.assertNotIn("alias", result.stdout)
            self.assertNotIn("private text", result.stdout)
            self.assertEqual(before, (root / "old/status.json").read_bytes())
