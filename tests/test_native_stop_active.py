"""Active Stop callbacks through the generated launcher, with isolated Git and HOME."""
import argparse
import fcntl
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import resource
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_exhaustive_scope import create_manifest
from agent_run_interruption import record_turn_boundary
from native_mailbox_support import snapshot, warm
from native_pretool_support import encode, environment, result
from native_stop_support import invoke, markers, prepare_stop
from test_agent_run_interruption import Run

SILENT = (0, b"", b"")
RUNTIMES = ("claude", "codex")


class ActiveStopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="stop-active-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.launcher, _ = prepare_stop(self.base)
        isolated = patch.dict(os.environ, environment(self.base), clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.trap = self.base / "trap"
        self.trap.mkdir()
        (self.trap / "git").symlink_to(shutil.which("git"))
        python = self.trap / "python3"
        python.write_text('#!/bin/sh\necho "$2" >> "$HOME/calls"\n/bin/cat\nexit 91\n')
        python.chmod(0o700)
        self.calls = self.base / "home/calls"

    def start_run(self, runtime, phase="acting"):
        directory = Path(tempfile.mkdtemp(dir=self.base))
        self.run_data = Run(str(directory), runtime, packet=True, writable=True)
        self.project = self.run_data.project
        self.runtime = runtime
        self.payload = dict(cwd=str(self.project), session_id="bound-session",
                            hook_event_name="Stop", stop_reason="end_turn", stop_hook_active=False)
        self.registry = self.project / ".moru/run-registry.json"
        self.packet = self.run_data.evidence.with_name("continuation.json")
        self.run_data.checkpoint(phase)
        warm(self.launcher, self.base, self.project, runtime)

    def call(self, backend="auto", trapped=False, data=None):
        return result(invoke(self.launcher, self.base, self.project, self.runtime, backend=backend,
                             payload=self.payload if data is None else data,
                             **({"PATH": str(self.trap)} if trapped else {})))

    def assert_replays(self, data=None):
        before = snapshot(self.base, self.project)
        raw = encode(self.payload if data is None else data) + b"\r\n"
        self.calls.write_text("")
        self.assertEqual((91, raw, b""), self.call(trapped=True, data=raw))
        self.assertEqual([self.runtime + "-stop-gate"], self.calls.read_text().splitlines())
        self.assertEqual(before, snapshot(self.base, self.project))

    def assert_interrupted(self):
        # Compare the complete tree, including the unchanged checkpoint. Only
        # the newly sampled UTC instant can differ between two real callbacks.
        before = snapshot(self.base, self.project)
        path = str(self.registry.relative_to(self.base))
        original = self.registry.read_bytes()
        self.calls.write_text("")
        for backend in ("python", "auto"):
            self.registry.write_bytes(original)
            start = datetime.now(timezone.utc)
            self.assertEqual(SILENT, self.call(backend, trapped=backend == "auto"))
            after = self.registry.read_bytes()
            row = json.loads(after)["runs"][-1]
            self.assertEqual("interrupted", row["state"])
            instant = datetime.fromisoformat(row["updated_at"])
            self.assertLessEqual(start, instant)
            self.assertLessEqual(instant, datetime.now(timezone.utc))
            self.assertEqual(instant.astimezone(timezone.utc).isoformat(), row["updated_at"])
            self.assertEqual(0o600, self.registry.stat().st_mode & 0o777)
            expected = json.loads(original)
            expected["runs"][-1].update(state="interrupted", updated_at=row["updated_at"])
            self.assertEqual((json.dumps(expected, indent=2, sort_keys=True) + "\n").encode(), after)
            self.assertEqual({**before, path: ("file", after)}, snapshot(self.base, self.project))
        self.assertEqual("", self.calls.read_text())
        # Run the Python writer at the exact same instant for a raw byte comparison.
        self.registry.write_bytes(original)
        with patch("agent_run_interruption.datetime") as clock:
            clock.now.return_value = instant
            self.assertTrue(record_turn_boundary(self.project, **self.run_data.session))
        self.assertEqual(after, self.registry.read_bytes())
        self.registry.write_bytes(original)

    def add_retired_run(self):
        registry = json.loads(self.registry.read_bytes())
        ident = "f" * 32
        relative = f".moru/runs/{ident}/preflight.json"
        row = dict(registry["runs"][-1], state="completed", run_id=ident,
                   evidence_key=hashlib.sha256(relative.encode()).hexdigest())
        registry["runs"].insert(0, row)
        self.registry.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n")
        return self.project / relative

    def test_retired_history_does_not_hide_the_active_claim(self):
        for runtime in RUNTIMES:
            self.start_run(runtime)
            old = self.add_retired_run()
            self.assert_interrupted()
            before = snapshot(self.base, self.project)
            for backend in ("python", "auto"):
                self.assertEqual(SILENT, self.call(backend, trapped=backend == "auto",
                                                   data=dict(self.payload, session_id="other")))
                self.assertEqual(before, snapshot(self.base, self.project))
            old.parent.symlink_to("absent")
            self.assert_replays()
            old.parent.unlink()
            old.parent.mkdir()
            self.assert_replays()
            old.write_bytes(b"{")
            self.assert_replays()

    def test_short_registry_write_never_replays(self):
        # Limit only the child. The temporary sibling accepts a prefix before
        # EFBIG. Neither implementation may publish it or retry the callback.
        limit = ("import os,resource,signal,sys; "
                 "signal.signal(signal.SIGXFSZ, signal.SIG_IGN); "
                 "resource.setrlimit(resource.RLIMIT_FSIZE, (256, 256)); "
                 "os.execv(sys.argv[1], sys.argv[1:])")
        for runtime in RUNTIMES:
            self.start_run(runtime)
            from test_native_stop_history import historical, save
            from test_native_stop_interrupted import interrupted
            historical(self, "running", active_run=True)
            foreign = json.loads(self.registry.read_bytes())["runs"][0]
            interrupted(self, "missing", active=True)
            save(self.registry, [foreign, *json.loads(self.registry.read_bytes())["runs"]])
            self.add_retired_run()
            self.assertGreater(self.registry.stat().st_size, 256)
            before = snapshot(self.base, self.project)
            self.calls.write_text("")
            for backend in ("python", "auto"):
                env = dict(environment(self.base), MORU_LAUNCHER_BACKEND=backend)
                if backend == "auto":
                    env["PATH"] = str(self.trap)
                done = subprocess.run([sys.executable, "-c", limit, self.launcher, runtime + "-stop-gate"],
                                      input=encode(self.payload), capture_output=True, cwd=self.project,
                                      env=env, timeout=30)
                self.assertEqual(SILENT, result(done))
                self.assertEqual(before, snapshot(self.base, self.project))
                self.assertEqual("", self.calls.read_text())

    def test_retired_history_without_python_or_registry_writes(self):
        (self.trap / "python3").unlink()
        for runtime in RUNTIMES:
            self.start_run(runtime)
            self.add_retired_run()
            registry = json.loads(self.registry.read_bytes())
            registry["runs"].pop()
            self.registry.write_text(json.dumps(registry))
            before = snapshot(self.base, self.project)
            self.assertEqual(SILENT, self.call("python"))
            self.assertEqual(before, snapshot(self.base, self.project))
            self.assertEqual(SILENT, self.call(trapped=True))
            self.assertEqual(before, snapshot(self.base, self.project))

    def test_single_running_claim_stops_without_python(self):
        for runtime in RUNTIMES:
            for phase in ("scoped", "acting", "verifying", "reviewing"):
                with self.subTest(runtime=runtime, phase=phase):
                    self.start_run(runtime, phase)
                    self.assert_interrupted()

    def test_reminders_never_become_native_allows(self):
        for runtime in RUNTIMES:
            for case in ("edits", "exhaustive", "scope", "remaining"):
                with self.subTest(runtime=runtime, case=case):
                    self.start_run(runtime)
                    if case == "edits":
                        markers(self.project, "bound-session", closed=False)
                    elif case == "exhaustive":
                        create_manifest(self.run_data.evidence, kind="route_pages", items=["pending"])
                    else:
                        packet = json.loads(self.packet.read_bytes())
                        if case == "scope":
                            packet["work"]["objective"] = "task workflow"
                        else:
                            packet["work"]["remaining_work"] = [{"checkpoint": "verify", "action": "Verify fixture"}]
                        self.packet.write_text(json.dumps(packet, sort_keys=True, separators=(",", ":")))
                    self.assert_replays()
                    before = snapshot(self.base, self.project)
                    expected = self.call("python")
                    self.assertEqual("block", json.loads(expected[1])["decision"])
                    if case in ("scope", "remaining"):
                        # Forced Python disables the existing progress advisor.
                        # With a standalone launcher outside HOME neither
                        # backend has that optional per-user helper.
                        home = self.project.parent / "standalone"
                        (home / ".moru").mkdir(parents=True)
                        for backend in ("python", "auto"):
                            standalone = invoke(self.launcher, self.base, self.project, runtime,
                                                backend=backend, payload=self.payload, HOME=str(home))
                            self.assertEqual(expected, result(standalone))
                            self.assertEqual(before, snapshot(self.base, self.project))
                        # Also invoke the Python entry directly in the same
                        # environment as replay so we can compare its counter
                        # and lock byte for byte without changing Stop policy.
                        self.assertEqual(before, snapshot(self.base, self.project))
                        direct = subprocess.run(
                            [sys.executable, str(self.launcher), runtime + "-stop-gate"],
                            input=encode(self.payload), capture_output=True, cwd=self.project,
                            env=environment(self.base), timeout=45)
                        self.assertEqual(expected, result(direct))
                        self.assertTrue(list(self.packet.parent.glob("completion-progress-*.json")))
                    after = snapshot(self.base, self.project)
                    # Reset new markers and any progress counters for the first
                    # reminder. Existing fixture files must remain untouched.
                    for path in after.keys() - before.keys():
                        self.assertEqual("file", after[path][0])
                        (self.base / path).unlink()
                    self.assertEqual(before, snapshot(self.base, self.project))
                    self.assertEqual(expected, self.call())
                    self.assertEqual(after, snapshot(self.base, self.project))
                    self.assertEqual("running", self.run_data.state())

    def test_uncertain_inputs_and_drift_replay_untouched(self):
        for runtime in RUNTIMES:
            self.start_run(runtime)
            before = snapshot(self.base, self.project)
            for data in (b"{", b"[]"):
                self.assert_replays(data)
                self.assertEqual(self.call("python", data=data), self.call(data=data))
                self.assertEqual(before, snapshot(self.base, self.project))
            for data in (dict(self.payload, approval_pending=True),
                         dict(self.payload, user_interrupted=True), dict(self.payload, session_id="")):
                self.assert_replays(data)
            original = self.registry.read_bytes()
            registry = json.loads(original)
            registry["runs"].append(registry["runs"][0])
            self.registry.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n")
            self.assert_replays()
            self.registry.write_bytes(original)
            for path in (self.registry.with_name(".run-registry.json.lock"),
                         self.packet.with_name(".checkpoint-transaction.lock")):
                with path.open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    self.assert_replays()
            packet = self.packet.read_bytes()
            self.packet.write_bytes(b"{")
            self.assert_replays()
            for field, value in (("mutation_pending", {}), ("requirements", {}), ("blockers", ["waiting"])):
                modified = json.loads(packet)
                modified["checkpoint" if field == "mutation_pending" else "work"][field] = value
                self.packet.write_text(json.dumps(modified, sort_keys=True, separators=(",", ":")))
                self.assert_replays()
            self.packet.write_bytes(packet)
            self.run_data.evidence.with_name("pending-publication.json").write_text("{}")
            self.assert_replays()
            self.run_data.evidence.with_name("pending-publication.json").unlink()
            (self.project / "source.txt").write_text("changed\n")
            self.assert_replays()
            self.assertEqual(SILENT, self.call())
            self.assertEqual(json.loads(packet)["generation"] + 1, json.loads(self.packet.read_bytes())["generation"])

    def test_expanded_scans_never_truncate_peers_or_approvals(self):
        self.start_run("claude")
        populate(self, 96, 1024)
        self.assert_interrupted()
        last = self.project.parent / "peer-95/.moru/.run-registry.json.lock"
        with last.open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assert_replays()
        reviews = self.base / "state/codex-operator-review"
        extra = reviews / "extra.lock"
        extra.touch()
        self.assert_replays()
        extra.unlink()
        approval = reviews / "127.json"
        approval.write_text('{"session_id":"bound-session","status":"pending","expires_at":4102444800}')
        self.assert_replays()
        approval.write_text('{"session_id":"other","status":"consumed"}')
        (reviews / "128.lock").rename(reviews / "128.json")
        (reviews / "128.json").write_bytes(approval.read_bytes())
        self.assert_replays()
        (reviews / "128.json").rename(reviews / "128.lock")
        subprocess.run(["git", "-C", self.project, "worktree", "add", "--detach", "-q",
                        self.project.parent / "peer-96"], check=True, capture_output=True, timeout=10)
        self.assert_replays()

    def test_peer_claim_rejects_links_and_nonregular_files(self):
        self.start_run("codex")
        populate(self, 1, 0)
        self.assert_interrupted()
        runs = self.project.parent / "peer-0/.moru/runs"
        evidence = next(runs.glob("*/preflight.json"))
        for path in (runs, evidence.parent, evidence):
            with self.subTest(path=path.name):
                saved = path.rename(path.with_name("original"))
                path.symlink_to(saved)
                self.assert_replays()
                path.unlink()
                saved.rename(path)
        evidence.unlink()
        os.mkfifo(evidence)
        self.assert_replays()

    def test_git_checks_bracket_diff_and_failure_replays(self):
        self.start_run("claude")
        history = self.base / "home/git-reads"
        git = self.trap / "git"
        git.unlink()
        git.write_text(
            '#!/bin/sh\n'
            'op=$1\n'
            'if [ "$op" = -C ]; then op=$3; fi\n'
            'echo "$op" >> "$HOME/git-reads"\n'
            'if [ "$op" = status ]; then\n'
            '  if [ -f "$HOME/seen" ] && [ -f "$HOME/bad-status" ]; then exit 1; fi\n'
            '  : > "$HOME/seen"\n'
            'fi\n'
            'if [ "$op" = diff ] && [ -f "$HOME/bad-diff" ]; then exit 1; fi\n'
            'if [ "$2" = --show-toplevel ] && [ -f "$HOME/bad-root" ]; then\n'
            '  echo /; echo 0000000000000000000000000000000000000000; exit 0\n'
            'fi\n'
            'if [ "$2" = --verify ] && [ -f "$HOME/bad-head" ]; then\n'
            '  echo 0000000000000000000000000000000000000000; exit 0\n'
            'fi\n'
            f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
        git.chmod(0o700)
        self.assert_interrupted()
        self.assertEqual(["check-ignore", "rev-parse", "status", "diff", "status", "rev-parse"],
                         history.read_text().splitlines())
        for failure in ("root", "diff", "status", "head"):
            with self.subTest(failure=failure):
                (history.parent / "seen").unlink(missing_ok=True)
                flag = history.parent / ("bad-" + failure)
                flag.touch()
                self.assert_replays()
                flag.unlink()

    def test_ignored_head_path_still_makes_git_diff_ambiguous(self):
        self.start_run("claude")
        with (self.project / ".git/info/exclude").open("a") as ignore:
            ignore.write("\n/HEAD\n")
        # A dangling link is invisible to exists() and the status snapshot.
        # The original Git diff refuses both forms of ambiguous HEAD.
        path = self.project / "HEAD"
        path.symlink_to("missing")
        self.assert_replays()
        path.unlink()
        path.touch()
        self.assert_replays()


def populate(case, peers, entries):
    """Each synthetic Git worktree owns eight completed claims and the two locks."""
    for n in range(peers):
        peer = case.project.parent / f"peer-{n}"
        subprocess.run(["git", "-C", case.project, "worktree", "add", "--detach", "-q", peer],
                       check=True, capture_output=True, timeout=10)
        local = peer / ".moru"
        local.mkdir()
        for lock in (".state.lock.lock", ".run-registry.json.lock"):
            (local / lock).touch()
        rows = []
        for i in range(8):
            ident = f"{8*n + i:032x}"
            relative = f".moru/runs/{ident}/preflight.json"
            path = peer / relative
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"runtime_session": {"runtime": case.runtime, "session_id": "other"}}))
            rows.append(dict(state="completed", run_id=ident, evidence_name=path.name,
                             evidence_key=hashlib.sha256(relative.encode()).hexdigest(), resume_generation=0))
        (local / "run-registry.json").write_text(json.dumps(dict(schema_version=1, runs=rows)))
    # Python's independent policy cap is 128 JSON records. The larger scan
    # budget includes lock files and other non-JSON directory entries.
    reviews = case.base / "state/codex-operator-review"
    reviews.mkdir()
    for i in range(entries):
        if i < 128:
            (reviews / f"{i}.json").write_text('{"session_id":"other","status":"consumed"}')
        else:
            (reviews / f"{i}.lock").touch()


def benchmark():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", choices=RUNTIMES, default="claude")
    parser.add_argument("--peers", type=int, choices=(0, 20, 60, 64, 90, 96), default=0)
    parser.add_argument("--entries", type=int, choices=(0, 512, 1024), default=0)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--first", type=int, choices=range(10), default=0)
    args = parser.parse_args(sys.argv[2:])

    def cpu_ms():
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        return (usage.ru_utime + usage.ru_stime) * 1000

    case = ActiveStopTests()
    try:
        case.setUp()
        case.start_run(args.runtime)
        populate(case, args.peers, args.entries)
        sibling = case.launcher.with_name("moru-hook-native")
        current = sibling.resolve(strict=True)
        variants = {"baseline": args.baseline.resolve(strict=True)} if args.baseline else {}
        variants.update(native=current, python=None)
        original = case.registry.read_bytes()
        samples = {name: [] for name in variants}
        deadline = time.monotonic() + 48
        for i in range(args.first, 10):
            for name in (variants if i % 2 == 0 else reversed(variants)):
                binary = variants[name]
                if binary:
                    sibling.unlink()
                    sibling.symlink_to(binary)
                case.registry.write_bytes(original)
                if binary and not samples[name]:
                    case.calls.write_text("")
                    case.assertEqual(SILENT, case.call(trapped=True))
                    case.assertEqual("", case.calls.read_text())
                    case.assertEqual("interrupted", case.run_data.state())
                    case.registry.write_bytes(original)
                cpu = cpu_ms()
                start = time.perf_counter_ns()
                outcome = case.call("auto" if binary else "python")
                wall = (time.perf_counter_ns() - start) / 1e6
                used = cpu_ms() - cpu
                case.assertEqual(SILENT, outcome)
                case.assertEqual("interrupted", case.run_data.state())
                samples[name].append((wall, used))
                print(i, name, round(wall, 3), round(used, 3), flush=True)
            if time.monotonic() >= deadline:
                break
        print(args.runtime, args.peers, args.entries, "rounds", i + 1 - args.first,
              "median wall and CPU ms", {name: [round(statistics.median(c), 3) for c in zip(*values)]
                                         for name, values in samples.items()})
    finally:
        case.doCleanups()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
