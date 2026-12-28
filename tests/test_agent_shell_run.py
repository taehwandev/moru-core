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
import time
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

    def test_xcode_cwd_and_project_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            project = home / ".moru/worktrees/test project"
            project.mkdir(parents=True)
            fake = home / "xcodebuild"
            fake.write_text(
                "#!/bin/sh\n"
                'printf "%s\\n" "$PWD" "$MORU_SHELL_RUN_DIR" "$@"\n'
                'pwd -P\nexit "$FAKE_EXIT"\n')
            fake.chmod(0o700)
            inputs = ["-project", str(project / "App.xcodeproj"), "-derivedDataPath", str(home / "Data $dir")]
            for action, code, options in (("run", 0, []), ("start", 9, ["--cwd", "/"]),
                                          ("run", 0, ["--cwd", "/", "--project", str(project.relative_to(home))])):
                with self.subTest(action=action, options=options):
                    command = [sys.executable, runner.__file__, action, "--name", "fixture", *options,
                               "--", str(fake), *inputs]
                    env = dict(os.environ, HOME=str(home), FAKE_EXIT=str(code), MORU_HQ_ATTEMPT_RUN_ID="hq-test")
                    result = subprocess.run(command, cwd=project if action == "start" or not options else home,
                                            env=env, capture_output=True, text=True, timeout=20, check=True)
                    folder = Path(result.stdout.strip().split(" · ")[1])
                    self.assertEqual(project / ".moru/shell-runs", folder.parent)
                    summary, actual = runner.wait_run(project, folder.name, timeout=15)
                    self.assertEqual(("failed" if code else "done", code), (summary["state"], actual))
                    cwd = "/" if options else str(project)
                    self.assertEqual([cwd, str(folder), *inputs, cwd], (folder / "output.log").read_text().splitlines())
                    record = json.loads((folder / "status.json").read_text())
                    self.assertEqual("hq-test", record["hqRunId"])
                    if options:
                        self.assertEqual(("/", folder.name), (record["executionCwd"], record["shellRunId"]))
                    else:
                        self.assertNotIn("executionCwd", record)

    def test_only_root_is_accepted_before_dispatch(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(runner, "execute_native") as native, \
                patch.object(runner.subprocess, "Popen") as launch, patch("sys.stderr", io.StringIO()):
            link = Path(directory) / "link"
            link.symlink_to("/")
            for options in (["--cwd", "."], ["--cwd", directory], ["--cwd", str(link)], ["--cwd", "/tmp/.."]):
                argv = ["runner", "start", "--name", "unsafe", *options, "--", "true"]
                with self.subTest(options=options), patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as err:
                    runner.main()
                self.assertEqual(2, err.exception.code)
            native.assert_not_called()
            launch.assert_not_called()

    def test_cwd_bypasses_native_v1_without_rewriting_shell_text(self):
        command = ["sh", "-c", 'printf "%s" "./a b"']
        with patch.dict(os.environ, MORU_HQ_ATTEMPT_RUN_ID=""), patch.object(runner, "execute_native") as native, \
                patch.object(runner, "run", return_value=0) as foreground, \
                patch.object(runner, "start_detached", return_value=0) as background:
            for action, dispatch in (("run", foreground), ("start", background)):
                argv = ["runner", action, "--name", "probe"]
                with patch.object(sys, "argv", [*argv, "--cwd", "/", "--", *command]):
                    runner.main()
                    native.assert_not_called()
                    if action == "run":
                        self.assertEqual(command, dispatch.call_args.args[0].command)
                    else:
                        dispatch.assert_called_once_with()
                with patch.object(sys, "argv", [*argv, "--", *command]):
                    runner.main()
                    native.assert_called_once()
                    native.reset_mock()

    def test_late_launch_does_not_restore_a_retired_checkout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "execute") as execute:
            project = Path(tmp) / "gone"
            with self.assertRaises(FileNotFoundError):
                runner.run(argparse.Namespace(project=project, name="late"))
            self.assertFalse(project.exists())
            execute.assert_not_called()

    def test_failed_receipt_or_admission_settles_starting(self):
        for target, error in (("print", BrokenPipeError()), ("execute", PermissionError())):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                args = argparse.Namespace(project=project, name="failure")
                with patch.object(runner, "execute") as execute, patch("builtins.print") as receipt:
                    (receipt if target == "print" else execute).side_effect = error
                    with self.assertRaises(type(error)) as raised:
                        runner.run(args)
                    self.assertIs(raised.exception, error)
                    if target == "print":
                        execute.assert_not_called()
                status, = project.glob(".moru/shell-runs/*/status.json")
                record = json.loads(status.read_text())
                self.assertEqual(("failed", 1), (record["state"], record["exitCode"]))

    def test_detached_passthrough_cannot_wait_for_child_output(self):
        with patch.object(sys, "argv", ["agent_shell_run.py", "start", "--passthrough",
                                       "--name", "silent", "--", "true"]), \
                patch.object(runner, "start_detached") as start, patch("sys.stderr", io.StringIO()), \
                self.assertRaises(SystemExit) as error:
            runner.main()
        self.assertEqual(2, error.exception.code)
        start.assert_not_called()

    def test_retired_worktree_stays_gone_during_shell_updates(self):
        for phase in ("before_lock", "after_read", "stop"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve() / "work"
                path = root / ".moru/shell-runs" / ("a" * 32) / "status.json"
                sub._write_atomic(path, {"state": "running", "controlSupported": True,
                                         "hqRunId": runner._current_hq_run_id()})
                retired = root.with_name("retired")
                if phase == "before_lock":
                    root.rename(retired)

                def read_then_retire(target):
                    record = sub._read(target)
                    root.rename(retired)
                    return record

                with patch.object(runner, "_read", side_effect=read_then_retire), self.assertRaises(FileNotFoundError):
                    if phase == "stop":
                        runner.stop_run(root, "a" * 32, wait=0)
                    else:
                        runner.update(path, phase="heartbeat")
                self.assertFalse(root.exists())
                archived = retired / path.relative_to(root)
                self.assertNotIn("phase", sub._read(archived))
                self.assertFalse(archived.with_name("control.json").exists())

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
                      patch.object(runner, "_native_root", return_value=str(source)),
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

    def _wait(self, project, shell_id, *extra):
        result = subprocess.run([sys.executable, runner.__file__, "wait", "--project", str(project),
                                 "--id", shell_id, *extra], capture_output=True, text=True, timeout=30)
        return result.returncode, json.loads(result.stdout) if result.stdout else result.stderr

    def test_wait_blocks_until_the_run_ends_and_returns_its_result(self):
        for code, state in ((0, "done"), (7, "failed")):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as tmp:
                started = subprocess.run(
                    [sys.executable, runner.__file__, "start", "--project", tmp, "--name", "probe", "--",
                     sys.executable, "-c", f"import time; time.sleep(1.5); print('last line'); raise SystemExit({code})"],
                    capture_output=True, text=True, timeout=30)
                shell_id = Path(started.stdout.strip().split(" · ")[-1]).name
                got, summary = self._wait(tmp, shell_id)
                self.assertEqual((code, state, code), (got, summary["state"], summary["exitCode"]))
                self.assertIn("last line", summary["outputTail"])

    def test_wait_reports_unfinished_and_lost_runs_without_touching_them(self):
        with subprocess.Popen([sys.executable, "-c", ""]) as ended:
            ended.wait()
        for owner, state, expected in ((os.getpid(), "running", 124), (ended.pid, "lost", 1)):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp).resolve() / ".moru/shell-runs" / ("a" * 32) / "status.json"
                sub._write_atomic(path, {"name": "probe", "state": "running", "ownerPid": owner})
                before = path.read_bytes()
                got, summary = self._wait(tmp, "a" * 32, "--timeout", "0")
                self.assertEqual((expected, state), (got, summary["state"]))
                self.assertEqual(before, path.read_bytes())
                self.assertEqual(["status.json"], [p.name for p in path.parent.iterdir()])
                self.assertNotEqual(0, self._wait(tmp, "../" + "a" * 29)[0])

    def test_native_wait_only_wakes_the_reader_and_cannot_supply_a_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            folder = project / ".moru/shell-runs" / ("b" * 32)
            path = folder / "status.json"
            sub._write_atomic(path, {"state": "running", "ownerPid": os.getpid(), "name": "wait-name-canary"})

            def wake(argv, **options):
                self.assertEqual(["wait-active", str(folder), str(os.getpid()), "10000"], argv[-4:])
                self.assertEqual(10, options["timeout"])
                self.assertEqual(subprocess.DEVNULL, options["stdout"])
                self.assertNotIn("wait-name-canary", repr(argv))
                sub._write_atomic(path, {"state": "failed", "exitCode": 7})
                (folder / "output.log").write_text("  tail\n")
                return subprocess.CompletedProcess([], 0, stdout=b'{"state":"done"}')

            with (patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
                  patch.object(runner.time, "monotonic", return_value=3),
                  patch.object(runner.time, "sleep", side_effect=AssertionError),
                  patch.object(subprocess, "run", side_effect=wake) as child):
                self.assertEqual(({"state": "failed", "exitCode": 7, "outputTail": "tail"}, 7),
                                 runner.wait_run(project, folder.name, timeout=10))
                self.assertEqual(7, runner.wait_run(project, folder.name)[1])
                child.assert_called_once()

    def test_decline_and_timeout_neither_repeat_nor_extend_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            path = project / ".moru/shell-runs" / ("c" * 32) / "status.json"
            sub._write_atomic(path, {"state": "running", "ownerPid": os.getpid()})
            before = path.read_bytes()
            for reply in (subprocess.CompletedProcess([], 125), subprocess.TimeoutExpired([], 4), OSError()):
                with (self.subTest(reply=reply),
                      patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
                      patch.object(runner.time, "monotonic", side_effect=[0, 0, 0, 3.75, 3.75, 4]),
                      patch.object(runner.time, "sleep") as sleep,
                      patch.object(subprocess, "run", side_effect=[reply]) as child):
                    result, code = runner.wait_run(project, path.parent.name, timeout=4)
                    child.assert_called_once()
                    sleep.assert_called_once_with(0.25)
                    self.assertEqual((124, "running"), (code, result["state"]))
                    self.assertEqual(before, path.read_bytes())

    def test_native_wait_rechecks_folder_after_wake_and_respects_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            folder = project / ".moru/shell-runs" / ("d" * 32)
            sub._write_atomic(folder / "status.json", {"state": "running", "ownerPid": os.getpid()})
            with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), patch.object(subprocess, "run") as child:
                self.assertFalse(runner._native_active_wait(folder, os.getpid(), time.monotonic() + 10))
                child.assert_not_called()

            def replace_folder(*args, **kwargs):
                old = folder.rename(folder.with_name("old"))
                folder.symlink_to(old)

            with (patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
                  patch.object(subprocess, "run", side_effect=replace_folder)):
                with self.assertRaisesRegex(ValueError, "escapes project"):
                    runner.wait_run(project, folder.name, timeout=10)

    def test_replaced_run_cannot_supply_another_jobs_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            folder = project / ".moru/shell-runs" / ("e" * 32)
            sub._write_atomic(folder / "status.json", {"state": "running", "ownerPid": os.getpid()})

            def replace_folder(*args, **kwargs):
                folder.rename(folder.with_name("original"))
                sub._write_atomic(folder / "status.json", {"state": "done", "exitCode": 0})

            with (patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
                  patch.object(subprocess, "run", side_effect=replace_folder)):
                with self.assertRaisesRegex(ValueError, "path changed"):
                    runner.wait_run(project, folder.name, timeout=10)

    def test_native_source_pointer_is_regular_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pointer"
            root.write_text(str(SCRIPTS.parent) + "\n")
            self.assertEqual(str(SCRIPTS.parent), runner._native_root(root))
            root.write_text("x" * 4097)
            self.assertIsNone(runner._native_root(root))
            pipe = Path(tmp) / "pipe"
            os.mkfifo(pipe)
            self.assertIsNone(runner._native_root(pipe))
            self.assertIsNone(runner._wait_record(pipe))

    def test_only_wait_is_a_read_for_the_hooks(self):
        import claude_bash_readonly as readonly
        kind = lambda *args: readonly.simple_command_kind(["python3", runner.__file__, *args])
        self.assertEqual("read_only", kind("wait", "--id", "a" * 32))
        for args in (("stop", "--id", "a" * 32), ("run", "--name", "wait", "--", "true")):
            self.assertNotEqual("read_only", kind(*args))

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

    def test_long_runs_distinguishes_hq_history_without_following_continuations(self):
        show = runpy.run_path(str(SCRIPTS / "agent-os-status.py"))["show_long_runs"]
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            cases = (
                ("replaced", {"state": "superseded", "ownerPid": 12345}, "교체됨"),
                ("paused", {"state": "paused", "usagePause": True}, "사용량 일시 중지"),
                ("manual", {"state": "paused", "usagePause": "leader"}, "확인 필요"),
                ("numeric", {"state": "paused", "usagePause": 1}, "확인 필요"),
                ("unmarked", {"state": "paused"}, "확인 필요"),
            )
            documents = {}
            for root in ("hq/runs", "shell-runs"):
                for name, fields, _ in cases:
                    path = project / ".moru" / root / name / "status.json"
                    path.parent.mkdir(parents=True)
                    documents[path] = json.dumps({**fields, "updatedAt": "2020-01-01T09:00:00.123+09:00",
                                                   "lastStep": "private", "continuedBy": "private-next"})
                    path.write_text(documents[path])
            with patch.object(sub, "_read", wraps=sub._read) as read, redirect_stdout(io.StringIO()) as out:
                show(project)
            self.assertCountEqual(list(documents), [call.args[0] for call in read.call_args_list])
            self.assertEqual(documents, {path: path.read_text() for path in documents})
            text = out.getvalue()
            self.assertNotIn("private", text)
            self.assertNotIn("12345", text)
            for name, _, label in cases:
                self.assertIn(f"HQ\t{label}\t{name}\t—\t2020-01-01T00:00:00+00:00\t", text)
                self.assertIn(f"셸\t확인 필요\t{name}\t", text)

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

    def _stop_case(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        project = Path(temp.name).resolve()
        path = project / ".moru/shell-runs" / ("a" * 32) / "status.json"
        row = {"state": "running", "ownerPid": os.getpid(), "hqRunId": "owned-hq",
               "controlSupported": True}
        sub._write_atomic(path, row)
        return project, path, row

    def test_stop_observes_once_and_uses_only_the_owned_final_status(self):
        project, path, row = self._stop_case()

        def wake(argv, **options):
            self.assertEqual(["wait-stop-active", str(path.parent), str(os.getpid()), "10000"], argv[-4:])
            self.assertEqual(10, options["timeout"])
            self.assertEqual(subprocess.DEVNULL, options["stdout"])
            self.assertNotIn(row["hqRunId"], repr(argv))
            self.assertEqual("stop", sub._read(path.with_name("control.json"))["action"])
            sub._write_atomic(path, {**row, "state": "stopped", "exitCode": 130})
            return subprocess.CompletedProcess([], 0, stdout=b'{"state":"done"}')

        with (patch.object(runner, "_current_hq_run_id", return_value=row["hqRunId"]),
              patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
              patch.object(runner, "_wait_record", wraps=runner._wait_record) as reads,
              patch.object(runner, "_write_atomic", wraps=sub._write_atomic) as writes,
              patch.object(runner.time, "monotonic", return_value=3),
              patch.object(runner.time, "sleep", side_effect=AssertionError),
              patch.object(subprocess, "run", side_effect=wake) as child):
            self.assertEqual({"id": path.parent.name, "state": "stopped", "exitCode": 130,
                              "stopRequested": True}, runner.stop_run(project, path.parent.name))
            self.assertEqual(2, reads.call_count)
            self.assertTrue(runner.stop_run(project, path.parent.name)["alreadyFinished"])
            child.assert_called_once()
            writes.assert_called_once()

    def test_stop_observer_declines_without_retry_or_deadline_extension(self):
        project, path, row = self._stop_case()
        for reply in (subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 125),
                      subprocess.TimeoutExpired([], 2), OSError()):
            with (self.subTest(reply=reply), patch.object(runner, "_current_hq_run_id", return_value=row["hqRunId"]),
                  patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
                  patch.object(runner, "_write_atomic", wraps=sub._write_atomic) as writes,
                  patch.object(runner.time, "monotonic", side_effect=[0, 0, 0, 1.9375, 2]),
                  patch.object(runner.time, "sleep") as sleep, patch.object(subprocess, "run", side_effect=[reply]) as child):
                with self.assertRaisesRegex(ValueError, "timed out"):
                    runner.stop_run(project, path.parent.name, wait=2)
                writes.assert_called_once()
                child.assert_called_once()
                sleep.assert_called_once_with(0.0625)

    def test_stop_observer_rejects_replaced_directory_and_foreign_receipts(self):
        for change in ("folder", "owner", "hq"):
            project, path, row = self._stop_case()

            def wake(*args, **kwargs):
                terminal = {**row, "state": "stopped", "exitCode": 130}
                if change == "folder":
                    path.parent.rename(path.parent.with_name("old"))
                elif change == "owner":
                    terminal["ownerPid"] += 1
                else:
                    terminal["hqRunId"] = "foreign"
                sub._write_atomic(path, terminal)

            with (self.subTest(change=change), patch.object(runner, "_current_hq_run_id", return_value=row["hqRunId"]),
                  patch.object(runner, "_native_command", return_value=["local", "--shell-run-v1"]),
                  patch.object(subprocess, "run", side_effect=wake) as child,
                  self.assertRaisesRegex(ValueError, "path changed|ownership changed")):
                runner.stop_run(project, path.parent.name)
            child.assert_called_once()

    def test_stop_observer_skips_zero_short_unbounded_unowned_and_legacy_waits(self):
        project, path, row = self._stop_case()
        with (patch.object(runner, "_current_hq_run_id", return_value="foreign"),
              patch.object(subprocess, "run") as child):
            with self.assertRaisesRegex(ValueError, "different HQ"):
                runner.stop_run(project, path.parent.name)
            self.assertFalse(path.with_name("control.json").exists())
            child.assert_not_called()
        with (patch.object(runner, "_current_hq_run_id", return_value=row["hqRunId"]),
              patch.object(runner, "_native_command", return_value=None) as launcher,
              patch.object(subprocess, "run") as child):
            self.assertTrue(runner.stop_run(project, path.parent.name, wait=0)["stopRequested"])
            launcher.assert_not_called()
            for wait, owner in ((0.1, os.getpid()), (float("inf"), os.getpid()), (2, None), (2, os.getpid())):
                current = {**row, "ownerPid": owner}
                sub._write_atomic(path, current)
                with (self.subTest(wait=wait, owner=owner), patch.object(runner.time, "sleep",
                      side_effect=lambda _: sub._write_atomic(path, {**current, "state": "stopped"}))):
                    self.assertEqual("stopped", runner.stop_run(project, path.parent.name, wait=wait)["state"])
            launcher.assert_called_once()
            child.assert_not_called()

    def test_stop_cli_records_child_metadata_terminates_gracefully_and_enforces_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            project = base / "project"
            project.mkdir()
            marker = base / "sigterm-received"
            child_script = (
                "import pathlib, signal, sys, time; "
                f"signal.signal(signal.SIGTERM, lambda *_: (pathlib.Path({str(marker)!r}).write_text('term'), sys.exit(0))); "
                "time.sleep(30)"
            )
            env_own = {**os.environ, "MORU_HQ_ATTEMPT_RUN_ID": "hq-own", "MORU_LAUNCHER_BACKEND": "python"}
            argv = [sys.executable, runner.__file__, "run", "--project", str(project),
                    "--name", "graceful", "--", sys.executable, "-c", child_script]
            with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, env=env_own) as worker:
                try:
                    folder = Path(worker.stdout.readline().split(" · ", 1)[1].strip())
                    status_path = folder / "status.json"
                    status = {}
                    for _ in range(50):
                        status = json.loads(status_path.read_text(encoding="utf-8"))
                        if status.get("state") == "running" and "childPid" in status:
                            break
                        time.sleep(0.05)
                    self.assertEqual("running", status["state"])
                    self.assertIsInstance(status["childPid"], int)
                    self.assertGreater(status["childPid"], 0)
                    self.assertEqual(status["childPid"], status["pgid"])
                    self.assertIs(True, status["controlSupported"])
                    self.assertEqual("hq-own", status["hqRunId"])

                    # Negative control 1: raw PID is rejected.
                    raw_pid = subprocess.run(
                        [sys.executable, runner.__file__, "stop", "--project", str(project),
                         "--id", str(status["childPid"])],
                        capture_output=True, text=True, env=env_own, timeout=10,
                    )
                    self.assertNotEqual(0, raw_pid.returncode)
                    self.assertFalse((folder / "control.json").exists())

                    # Negative control 2: different or missing MORU_HQ_ATTEMPT_RUN_ID is rejected.
                    for bad_env in (
                        {**env_own, "MORU_HQ_ATTEMPT_RUN_ID": "hq-other"},
                        {k: v for k, v in env_own.items() if k != "MORU_HQ_ATTEMPT_RUN_ID"},
                    ):
                        wrong = subprocess.run(
                            [sys.executable, runner.__file__, "stop", "--project", str(project),
                             "--id", folder.name, "--wait", "2"],
                            capture_output=True, text=True, env=bad_env, timeout=10,
                        )
                        self.assertNotEqual(0, wrong.returncode)
                        self.assertFalse((folder / "control.json").exists())

                    # Negative control 3: symlink escape under .moru/shell-runs/ is rejected.
                    escaped = base / "escaped"
                    escaped.mkdir()
                    (escaped / "status.json").write_text(json.dumps({
                        "state": "running", "hqRunId": "hq-own", "controlSupported": True,
                    }), encoding="utf-8")
                    link_id = "f" * 32
                    os.symlink(escaped, project / ".moru" / "shell-runs" / link_id)
                    sym = subprocess.run(
                        [sys.executable, runner.__file__, "stop", "--project", str(project),
                         "--id", link_id, "--wait", "1"],
                        capture_output=True, text=True, env=env_own, timeout=10,
                    )
                    self.assertNotEqual(0, sym.returncode)
                    self.assertFalse((escaped / "control.json").exists())

                    # Authorized stop succeeds gracefully via SIGTERM.
                    stopped = subprocess.run(
                        [sys.executable, runner.__file__, "stop", "--project", str(project),
                         "--id", folder.name, "--wait", "5"],
                        capture_output=True, text=True, env=env_own, timeout=10,
                    )
                    self.assertEqual(0, stopped.returncode, stopped.stderr)
                    payload = json.loads(stopped.stdout)
                    self.assertEqual("stopped", payload["state"])
                    self.assertTrue(payload["stopRequested"])
                    self.assertEqual(130, worker.wait(timeout=10))
                    self.assertEqual("term", marker.read_text(encoding="utf-8"))
                    final = json.loads(status_path.read_text(encoding="utf-8"))
                    self.assertEqual("stopped", final["state"])
                    self.assertEqual(130, final["exitCode"])
                finally:
                    if worker.poll() is None:
                        worker.kill()

    def test_stop_falls_back_to_sigkill_when_child_ignores_sigterm(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            child_script = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
            env = {**os.environ, "MORU_HQ_ATTEMPT_RUN_ID": "hq-stubborn", "MORU_LAUNCHER_BACKEND": "python"}
            argv = [sys.executable, runner.__file__, "run", "--project", str(project),
                    "--name", "stubborn", "--", sys.executable, "-c", child_script]
            with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, env=env) as worker:
                try:
                    folder = Path(worker.stdout.readline().split(" · ", 1)[1].strip())
                    status_path = folder / "status.json"
                    for _ in range(50):
                        if json.loads(status_path.read_text(encoding="utf-8")).get("state") == "running":
                            break
                        time.sleep(0.05)
                    stopped = subprocess.run(
                        [sys.executable, runner.__file__, "stop", "--project", str(project),
                         "--id", folder.name, "--wait", "8"],
                        capture_output=True, text=True, env=env, timeout=15,
                    )
                    self.assertEqual(0, stopped.returncode, stopped.stderr)
                    self.assertEqual("stopped", json.loads(stopped.stdout)["state"])
                    self.assertEqual(130, worker.wait(timeout=10))
                finally:
                    if worker.poll() is None:
                        worker.kill()

    def test_stop_ends_a_descendant_that_ignores_sigterm_after_its_leader_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            pid_file = project / "descendant"
            grandchild = (
                "import os, pathlib, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(30)"
            )
            leader = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {grandchild!r}])"
            env = {**os.environ, "MORU_HQ_ATTEMPT_RUN_ID": "hq-tree", "MORU_LAUNCHER_BACKEND": "python"}
            argv = [sys.executable, runner.__file__, "run", "--project", str(project),
                    "--name", "tree", "--", sys.executable, "-c", leader]
            with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, env=env) as worker:
                try:
                    folder = Path(worker.stdout.readline().split(" · ", 1)[1].strip())
                    deadline = time.monotonic() + 20
                    while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
                        time.sleep(0.05)
                    descendant = int(pid_file.read_text())
                    stopped = subprocess.run(
                        [sys.executable, runner.__file__, "stop", "--project", str(project),
                         "--id", folder.name, "--wait", "15"],
                        capture_output=True, text=True, env=env, timeout=30,
                    )
                    self.assertEqual(0, stopped.returncode, stopped.stderr)
                    deadline = time.monotonic() + 5
                    alive = True
                    while alive and time.monotonic() < deadline:
                        try:
                            os.kill(descendant, 0)
                            time.sleep(0.05)
                        except ProcessLookupError:
                            alive = False
                    self.assertFalse(alive, "descendant outlived the stopped run")
                finally:
                    if worker.poll() is None:
                        worker.kill()
