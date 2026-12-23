import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from agent_build_queue import LEASE_SECONDS, heavy
import agent_build_queue as queue
import agent_build_memory as memory
from agent_disk_headroom import GB, disk_headroom
import agent_shell_run as runner

RUN = [sys.executable, str(SCRIPTS / "agent_shell_run.py"), "run", "--heavy", "--name", "test"]


class QueueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)

    def start(self, name, command, *flags):
        project = self.home / name
        project.mkdir()
        (project / "build.sh").write_text('exec "$@"\n')
        child = subprocess.Popen([*RUN, *flags, "--", *command], cwd=project,
                                 env=dict(os.environ, HOME=str(self.home), MORU_BUILD_SLOTS="1",
                                          MORU_DISK_BUILD_HOLD_FREE_GB="0", MORU_DISK_EMERGENCY_FREE_GB="0"),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.communicate, timeout=20)
        receipt = child.stdout.readline()
        self.assertTrue(receipt)
        return child, Path(receipt.split(" · ")[1].strip())

    def test_lanes(self):
        self.assertIsNone(queue.lane(["sh", "-c", "node -v"], True))
        self.assertEqual("build", queue.lane(["sh", "-c", "node -v && swift build"], True))
        self.assertEqual("check", queue.lane(["bash", "-lc", "node --test x.js"], True))
        for cmd in ("node -v", "python3 --version", "diff -qr a b", "node --check a.js",
                    "bash -n script.sh", "python3 -m py_compile a.py"):
            self.assertIsNone(queue.lane(cmd.split(), True), cmd)
        for cmd in ("node --test a.js", "python3 -m unittest tests.one", "capture.sh"):
            self.assertEqual("check", queue.lane(cmd.split(), True), cmd)
        for cmd in ("swift test", "xcodebuild", "./gradlew assemble", "next build",
                    "node --test", "node --test a.js b.js", "python3 -m unittest discover",
                    "python3 -m unittest a b", "./build.sh"):
            self.assertEqual("build", queue.lane(cmd.split(), True), cmd)

    def test_detection(self):
        for command in ("swift test", "swift build", "npm run build", "next build",
                        "./gradlew :app:testDebug", "cargo test"):
            self.assertTrue(heavy(command.split()))
        # What agents actually start: a repository's own build script, a release build, and pipelines.
        for command in ("sh macos/scripts/build.sh test -j 2 --filter HostJournal",
                        "env CARGO_BUILD_JOBS=2 sh macos/scripts/build.sh test",
                        "python3 macos/scripts/package-release.py --version 26.52.9"):
            self.assertTrue(heavy(command.split()), command)
        self.assertTrue(heavy(["zsh", "-lc", "cd macos && MORU_CLI_BIN=none swift test --filter A | tail -3"]))
        self.assertFalse(heavy(["zsh", "-c", "echo swift test; git status"]))
        self.assertFalse(heavy(["sh", "-c", "echo 'unclosed"]))
        self.assertFalse(heavy(["sh", "scripts/status.sh", "test"]))
        self.assertFalse(heavy(["python3", "scripts/report.py", "build"]))
        self.assertFalse(heavy(["echo", "build"]))
        self.assertFalse(heavy(["swift", "--version"]))

    def test_node_options_stop_at_script(self):
        for cmd in ("node --test a.ts", "node --test-concurrency=3 a.ts",
                    "node --import tsx --test --test-timeout=0 a.ts", "tsx --test",
                    "npx tsx --test a.ts", "tsc --noEmit", "npx tsc -b", "npm run typecheck",
                    "node node_modules/.bin/next build"):
            self.assertTrue(heavy(cmd.split()), cmd)
        for cmd in ("node server.js", "node script.js --test", "node app.js test build",
                    "node -e --test", "node --version", "tsx app.ts", "tsc --help"):
            self.assertFalse(heavy(cmd.split()), cmd)

    def test_default_and_disable(self):
        with patch.object(sys, "platform", "darwin"), patch.dict(os.environ, {}, clear=True):
            with patch.object(subprocess, "check_output", return_value=str(24 << 30).encode()):
                self.assertEqual(9 << 30, memory.limit_bytes())
                self.assertEqual(6 << 30, memory.limit_bytes(test=True))
            os.environ["MORU_BUILD_MEMORY_MIB"] = "0"
            self.assertEqual(0, memory.limit_bytes())
            with patch.object(memory.ctypes, "CDLL", side_effect=OSError):
                self.assertIsNone(memory.sample_group(os.getpid()))

    @unittest.skipUnless(sys.platform == "darwin", "Darwin physical footprint")
    def test_only_owned_group_fails_on_large_child(self):
        script = ("import signal,time,os; data=bytearray(16*1024*1024); "
                  "data[::4096]=b'x'*4096; "
                  "signal.signal(signal.SIGTERM,lambda *_:print('term',flush=True)); "
                  "print(os.getpid(),flush=True); time.sleep(40)")
        with patch.dict(os.environ, MORU_BUILD_MEMORY_MIB="12"):
            worker, folder = self.start("memory", ["/bin/sh", "-c", '"$1" -c "$2" & wait',
                                                    "fixture", sys.executable, script])
        self.assertEqual(137, worker.wait(timeout=60))
        status = json.loads((folder / "status.json").read_text())
        output = (folder / "output.log").read_text()
        self.assertEqual("failed", status["state"])
        self.assertIn("memory limit exceeded", status["failureReason"])
        self.assertIn(status["failureReason"], output)
        self.assertIn("term", output)
        self.assertEqual(int(output.splitlines()[0]), status["memory"]["largestPid"])
        self.assertGreater(status["memory"]["footprintBytes"], status["memory"]["largestBytes"])

    def test_missing_sample_keeps_command_result(self):
        from argparse import Namespace

        args = Namespace(project=self.home, name="probe", heavy=True, timeout=10,
                         command=["/bin/sh", "-c", "sleep 1; exit 7"], quota_exit_code=None)
        with patch.dict(os.environ, HOME=str(self.home), MORU_BUILD_SLOTS="1"), \
                patch.object(memory, "limit_bytes", return_value=1), \
                patch.object(memory, "SAMPLE_SECONDS", 0), \
                patch.object(memory, "sample_group", return_value=None) as sample:
            self.assertEqual(7, runner.run(args))
            self.assertTrue(sample.called)

    def test_fifo_crash_timeout_and_output(self):
        # Original layout and lock protocol, independent of the new implementation.
        script = ("import fcntl, pathlib\n"
                  "root = pathlib.Path.home() / '.moru/build-queue'\n"
                  "root.mkdir(parents=True)\n"
                  "with (root / '00000000000000000001-old.ticket').open('wb') as ticket:\n"
                  "    fcntl.flock(ticket, fcntl.LOCK_EX)\n"
                  "    ticket.write(b'1'); ticket.flush()\n"
                  "    print('ready', flush=True)\n"
                  "    input()")
        holder = subprocess.Popen([sys.executable, "-c", script], cwd=SCRIPTS,
                                  env=dict(os.environ, HOME=str(self.home), MORU_BUILD_SLOTS="1"),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.communicate, timeout=30)
        self.assertEqual("ready", holder.stdout.readline().strip())
        second, folder = self.start("b", ["sh", "build.sh", "/bin/sh", "-c", "echo ok; exit 17"], "--timeout", "3")
        self.assertIn("queue #1", second.stderr.readline())
        interrupted, _ = self.start("interrupted", ["sh", "build.sh", "/usr/bin/false"])
        self.assertIn("queue #2", interrupted.stderr.readline())
        interrupted.terminate()
        interrupted.wait(timeout=5)
        # A dead waiter must not consume a position even after abrupt termination.
        third, _ = self.start("c", ["sh", "build.sh", "/usr/bin/true"])
        self.assertIn("queue #2", third.stderr.readline())
        check, _ = self.start("check", [sys.executable, "-c", "exit(9)"])
        self.assertEqual(9, check.wait(timeout=5))
        probe, _ = self.start("probe", [sys.executable, "--version"])
        self.assertEqual(0, probe.wait(timeout=5))
        time.sleep(3.1)
        self.assertEqual("starting", json.loads((folder / "status.json").read_text())["state"])
        holder.kill()
        holder.wait(timeout=5)
        self.assertEqual(17, second.wait(timeout=30))
        self.assertEqual("ok\n", (folder / "output.log").read_text())
        self.assertEqual(0, third.wait(timeout=30))
        self.assertTrue(list((self.home / ".moru/build-queue").glob("*-old.ticket")))

    def test_pressure_recovery_and_missing_measurement(self):
        with patch.dict(os.environ, HOME=str(self.home)), patch.object(sys, "platform", "darwin"), \
                patch.object(subprocess, "check_output", return_value=b"12 25769803776"), \
                patch.object(queue, "disk_headroom", return_value={"status": "ok"}), \
                patch.object(subprocess, "run") as query:
            self.assertEqual(6, queue.capacity(True))
            for check in (True, False):
                query.return_value.stdout = "System-wide memory free percentage: 4%"
                with queue.admission(lambda *_: False, check) as token:
                    self.assertIsNone(token)
                query.return_value.stdout = "System-wide memory free percentage: 20%"
                with queue.admission(lambda *_: False, check) as token:
                    self.assertTrue(token)
            query.side_effect = OSError
            with queue.admission(lambda *_: False, True) as token:
                self.assertTrue(token)

    def test_disk_threshold_boundaries_and_overrides(self):
        configs = (
            ({}, (25, 15, 8)),
            ({"MORU_DISK_WARN_FREE_GB": "40", "MORU_DISK_BUILD_HOLD_FREE_GB": "20",
              "MORU_DISK_EMERGENCY_FREE_GB": "10"}, (40, 20, 10)),
            ({"MORU_DISK_WARN_FREE_GB": "-1", "MORU_DISK_BUILD_HOLD_FREE_GB": "bad"}, (25, 15, 8)),
        )
        tiers = ("ok", "disk_warning", "disk_low", "disk_emergency")
        for env, thresholds in configs:
            with patch.dict(os.environ, env, clear=True):
                for index, threshold in enumerate(thresholds):
                    for free, tier in ((threshold * GB, tiers[index]), (threshold * GB - 1, tiers[index + 1])):
                        with self.subTest(env=env, free=free):
                            stats = SimpleNamespace(f_bavail=free, f_bfree=100 * GB, f_frsize=1)
                            status = disk_headroom(self.home, statvfs=lambda _: stats)
                            self.assertEqual(tier, status["status"])
                            self.assertEqual(free, status["freeBytes"])
                            self.assertEqual(tier != "ok", status["cleanupRecommended"])
        with patch("agent_disk_headroom.os.statvfs", side_effect=OSError):
            self.assertEqual("unknown", disk_headroom(self.home)["status"])

    def test_disk_holds_heavy_build_until_recovery(self):
        args = SimpleNamespace(project=self.home, name="probe", heavy=True, command=["make", "build"])
        samples = [SimpleNamespace(f_bavail=free, f_frsize=GB) for free in (7, 14, 15)]
        with patch.dict(os.environ, {"HOME": str(self.home), "MORU_BUILD_SLOTS": "1"}, clear=True), \
                patch("agent_disk_headroom.os.statvfs", side_effect=samples) as statvfs, \
                patch.object(queue, "memory_low", return_value=False), \
                patch.object(runner, "_launch", return_value=("done", 0)) as launch, \
                patch.object(runner, "update", wraps=runner.update) as update:
            self.assertEqual(0, runner.run(args))
            self.assertEqual(3, statvfs.call_count)
            launch.assert_called_once()
        waits = [call.kwargs for call in update.call_args_list if call.kwargs.get("waitReason")]
        self.assertEqual(["disk_low", "disk_low"], [wait["waitReason"] for wait in waits])
        self.assertEqual(["disk_emergency", "disk_low"], [wait["diskHeadroom"]["status"] for wait in waits])
        log = next(self.home.glob(".moru/shell-runs/*/output.log")).read_text()
        self.assertIn("disk_emergency", log)
        self.assertIn("disk_low", log)

    def test_disk_does_not_hold_recovery_or_lightweight_commands(self):
        commands = [["make", "clean"], ["git", "status"], ["git", "clean", "-n"],
                    ["python3", "-m", "unittest", "test_example"], ["lightweight-check"]]
        for free in (7, 14):
            stats = SimpleNamespace(f_bavail=free, f_frsize=GB)
            with self.subTest(free=free), \
                    patch.dict(os.environ, {"HOME": str(self.home)}, clear=True), \
                    patch("agent_disk_headroom.os.statvfs", return_value=stats) as statvfs, \
                    patch.object(queue, "memory_low", return_value=False), \
                    patch.object(runner, "_launch", return_value=("done", 0)) as launch:
                for command in commands:
                    args = SimpleNamespace(project=self.home, name="probe", heavy=True, command=command)
                    self.assertEqual(0, runner.run(args), command)
                self.assertEqual(len(commands), launch.call_count)
                statvfs.assert_not_called()

    def test_concurrent_check_limit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        ready = Barrier(6)
        def submit(_):
            with queue.admission(lambda *_: False, True) as token:
                ready.wait(timeout=5)
                return bool(token)

        with patch.dict(os.environ, HOME=str(self.home)), patch.object(queue, "capacity", return_value=2), \
                patch.object(queue, "memory_low", return_value=False), ThreadPoolExecutor(6) as pool:
            self.assertEqual(2, sum(pool.map(submit, range(6))))

    def test_a_job_past_its_lease_keeps_running_but_frees_its_slot(self):
        first, folder = self.start("stuck", ["sh", "build.sh", sys.executable, "-c", "import time; time.sleep(15)"])
        status = folder / "status.json"
        deadline = time.monotonic() + 10
        while json.loads(status.read_text())["state"] != "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        second, _ = self.start("next", ["sh", "build.sh", "/usr/bin/true"])
        self.assertIn("queue #1", second.stderr.readline())
        ticket = min((self.home / ".moru/build-queue").glob("*.ticket"))
        started = time.time() - LEASE_SECONDS
        os.utime(ticket, (started + 30, started + 30))
        time.sleep(0.6)
        self.assertIsNone(second.poll(), "a job inside its lease keeps its slot")
        os.utime(ticket, (started - 1, started - 1))
        self.assertEqual(0, second.wait(timeout=10))
        self.assertIsNone(first.poll(), "the stuck job itself is not stopped")

    def test_nested(self):
        outer, _ = self.start("nested", [*RUN, "--", sys.executable, "-c", "exit(23)"], "--timeout", "10")
        self.assertEqual(23, outer.wait(timeout=15))
