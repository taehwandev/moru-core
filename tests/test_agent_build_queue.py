import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from agent_build_queue import LEASE_SECONDS, heavy
import agent_build_memory as memory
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
        child = subprocess.Popen([*RUN, *flags, "--", *command], cwd=project,
                                 env=dict(os.environ, HOME=str(self.home), MORU_BUILD_SLOTS="1"),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.communicate, timeout=20)
        receipt = child.stdout.readline()
        self.assertTrue(receipt)
        return child, Path(receipt.split(" · ")[1].strip())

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
                self.assertEqual(18 << 30, memory.limit_bytes())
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
        script = ("from agent_build_queue import admission\n"
                  "with admission(lambda *_: True):\n"
                  "    print('ready', flush=True)\n"
                  "    input()")
        holder = subprocess.Popen([sys.executable, "-c", script], cwd=SCRIPTS,
                                  env=dict(os.environ, HOME=str(self.home), MORU_BUILD_SLOTS="1"),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.communicate, timeout=30)
        self.assertEqual("ready", holder.stdout.readline().strip())
        second, folder = self.start("b", ["/bin/sh", "-c", "echo ok; exit 17"], "--timeout", "3")
        self.assertIn("queue #1", second.stderr.readline())
        third, _ = self.start("c", ["/usr/bin/true"])
        self.assertIn("queue #2", third.stderr.readline())
        time.sleep(3.1)
        self.assertEqual("starting", json.loads((folder / "status.json").read_text())["state"])
        holder.kill()
        holder.wait(timeout=5)
        self.assertEqual(17, second.wait(timeout=30))
        self.assertEqual("ok\n", (folder / "output.log").read_text())
        self.assertEqual(0, third.wait(timeout=30))

    def test_a_job_past_its_lease_keeps_running_but_frees_its_slot(self):
        first, folder = self.start("stuck", [sys.executable, "-c", "import time; time.sleep(15)"])
        status = folder / "status.json"
        deadline = time.monotonic() + 10
        while json.loads(status.read_text())["state"] != "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        second, _ = self.start("next", ["/usr/bin/true"])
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
