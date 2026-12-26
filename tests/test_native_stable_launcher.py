"""Test the generated stable entrypoint with real compiled native execution."""

from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from checkout_identity_support import PROJECT, PYTHON, CheckoutFixtures, invoke, request, rows
from native_launcher_support import NATIVE, copied_build_root, fixture_root, install, run_launcher
from native_pretool_support import environment as pretool_environment
from support.native_launcher_install import artifact_plan
from support.native_source_inputs import pretool_contract
from support.stable_launcher import _launcher_script_text
from support.stable_launcher import stable_launcher_path
import claude_worktree_gate as gate


class NativeStableLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not NATIVE.is_file():
            raise AssertionError("build the actual native runtime before testing")
        cls.shared = tempfile.TemporaryDirectory(prefix="native-ingress-git-")
        cls.git = CheckoutFixtures(cls.shared.name)

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="native-ingress-")
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.home = self.base / "home space 한글"
        self.launcher = self.home / ".moru/bin/moru-hook"
        install(self.home)
        self.assertTrue(self.launcher.read_text().startswith("#!/bin/sh\n"))
        self.assertTrue((self.launcher.parent / "moru-hook-native").is_file())

    def run_cli(self, *args, **kwargs):
        return run_launcher(self.launcher, self.home, *args, **kwargs)

    def test_completed_worker_status_matches_ordered_python_bytes_without_writes(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        run = "bgw-012345abcdef"
        args = ("worker", "status", "--run", run)
        for state, answer in (("done", "한글\n🙂"), ("failed", "")):
            home = self.base / "작업" if state == "done" else self.home / ".moru/lab-workers"
            folder = home / "bg" / run
            folder.mkdir(parents=True)
            row = {"schema": 1, "mode": "background", "runId": run, "state": state,
                   "denials": [{"tool": "read", "count": 1}], "once": False, "model": None}
            if state == "failed":
                row = {"reply": "obsolete", **row}
            (folder / "status.json").write_text(json.dumps(row, indent=2))
            (folder / "final.json").write_text(json.dumps({"answer": answer}, ensure_ascii=False), encoding="utf-8")

            def snapshot():
                return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()}

            before = snapshot()
            env = pretool_environment(self.base)
            if state == "done":
                env["MORU_LAB_WORKER_HOME"] = str(home)
            with patch.dict(os.environ, env, clear=True):
                expected = self.run_cli(*args, backend="python")
                actual = self.run_cli(*args, path=empty)
            self.assertEqual((0, b""), (expected.returncode, expected.stderr))
            self.assertEqual((0, expected.stdout, b""), (actual.returncode, actual.stdout, actual.stderr))
            self.assertEqual(before, snapshot())

    def test_completed_worker_wait_matches_python_answer_and_denial_bytes(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        run = "bgw-012345abcdef"
        args = ("worker", "wait", "--run", run)
        folder = self.home / ".moru/lab-workers/bg" / run
        folder.mkdir(parents=True)
        row = {"schema": 1, "runId": run, "mode": "background", "state": "done", "summary": "요약"}
        for answer, denials in (("한글\n🙂\n", []), ("", [None]), (" ", [{"tool_name": "Bash"}]),
                                ("done", [{"tool_name": "쓰기"}, {"tool_name": "Bash"}, {}, None,
                                          {"tool_name": ""}, {"tool_name": "Bash", "tool_input": "private"}])):
            (folder / "status.json").write_text(json.dumps({**row, "denials": denials}))
            (folder / "final.json").write_text(json.dumps({"answer": answer}))
            with patch.dict(os.environ, pretool_environment(self.base), clear=True):
                expected = self.run_cli(*args, backend="python")
                actual = self.run_cli(*args, path=empty)
            self.assertEqual((0, b""), (expected.returncode, expected.stderr))
            self.assertEqual((0, expected.stdout, b""), (actual.returncode, actual.stdout, actual.stderr))

    def test_failed_worker_reports_match_python_without_replaying_answers(self):
        empty = self.base / "empty"
        empty.mkdir()
        run = "bgw-012345abcdef"
        folder = self.home / ".moru/lab-workers/bg" / run
        folder.mkdir(parents=True)
        status = folder / "status.json"
        final = folder / "final.json"
        finished = "2026-12-23T03:00:00Z"
        row = {"schema": 1, "mode": "background", "runId": run, "runtime": "codex",
               "state": "failed", "summary": "Unable to start background worker runner",
               "lastStep": "Failed to start", "turn": 1, "pid": None,
               "updatedAt": finished, "finishedAt": finished, "denials": [{"tool_name": "Write"}]}
        launch_errors = [
            {"runtime": runtime, "summary": f"Unable to start {runtime}: 실행 실패", "pid": 42,
             "conversationId": "saved" if runtime == "codex" else None, "turn": 2 if runtime == "codex" else 1}
            for runtime in ("claude", "codex", "agy", "grok")
        ]
        exits = [
            {"runtime": "grok", "summary": "Exited with code -9", "lastStep": "Exited with code -9",
             "pid": 42, "launcher": None, "sessionId": None, "conversationId": None, "denials": []},
            {"runtime": "claude", "summary": "한도 초과 다시 시도", "lastStep": "한도 초과 다시 시도",
             "pid": 42, "launcher": "/mock/moru", "sessionId": "saved", "conversationId": "saved", "turn": 2},
            {"runtime": "agy", "summary": "🧪" * 497 + "...", "lastStep": "🧪" * 117 + "...",
             "pid": 42, "launcher": "/mock/moru", "sessionId": None, "conversationId": None},
        ]
        for changes in ({}, {"conversationId": "saved", "turn": 2}, *launch_errors, *exits,
                        {"lastStep": "Failure", "summary": "오류\n다시 시도", "pid": 42}):
            record = {**row, **changes}
            status.write_text(json.dumps(record))
            if record["lastStep"] == "Failure":
                final.write_text(json.dumps({"answer": "private"}))
            before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()}
            with patch.dict(os.environ, pretool_environment(self.base), clear=True):
                for action in (("wait",) if final.exists() else ("status", "wait", "open")):
                    args = ("worker", action, "--run", run)
                    expected = self.run_cli(*args, backend="python", MORU_CLI_BIN=str(self.launcher))
                    actual = self.run_cli(*args, path=empty, MORU_CLI_BIN=str(self.launcher))
                    if action == "wait":
                        self.assertEqual((1, b"", f"moru-hook worker: {record['summary']}\n".encode()),
                                         (expected.returncode, expected.stdout, expected.stderr))
                    else:
                        self.assertEqual((0, b""), (expected.returncode, expected.stderr))
                    self.assertEqual((expected.returncode, expected.stdout, expected.stderr),
                                     (actual.returncode, actual.stdout, actual.stderr))
            self.assertEqual(before, {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()})

    def test_completed_worker_open_matches_python_with_current_launcher_and_quoted_ids(self):
        run = "bgw-012345abcdef"
        args = ("worker", "open", "--run", run)
        folder = self.home / ".moru/lab-workers/bg" / run
        folder.mkdir(parents=True)
        (folder / "final.json").write_text('{"answer":"private"}')
        empty = self.base / "empty"
        empty.mkdir()
        tool = self.base / "tools/moru"
        local = self.home / ".local/bin/moru"
        for binary in (tool, local):
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_text('#!/bin/sh\necho invoked > "$HOME/unexpected"\n')
            binary.chmod(0o755 if binary == tool else 0o644)
        for source, runtime, cid in (("none", "claude", "a:b_1"), ("explicit", "codex", "a'b $(echo x)"),
                                     ("path", "agy", "한글"), ("none", "grok", None), ("local", "grok", "g-2")):
            if source == "local":
                local.chmod(0o755)
            row = {"schema": 1, "mode": "background", "runId": run, "runtime": runtime, "folder": "/한 글",
                   "state": "failed" if source == "local" else "done", "launcher": "ignored",
                   "conversationId": "" if source == "explicit" else cid, "sessionId": cid}
            (folder / "status.json").write_text(json.dumps(row))
            env = pretool_environment(self.base)
            env.update(HOME=str(self.home), PATH=str(tool.parent if source == "path" else empty),
                       MORU_CLI_BIN=f" {tool} " if source == "explicit" else "")
            expected = subprocess.run([sys.executable, str(self.launcher), *args], env=env,
                                      capture_output=True, timeout=8)
            actual = subprocess.run([str(self.launcher), *args], env=env, capture_output=True, timeout=8)
            self.assertEqual((0, b""), (expected.returncode, expected.stderr))
            self.assertEqual((0, expected.stdout, b""), (actual.returncode, actual.stdout, actual.stderr))
            self.assertNotIn(b"private", actual.stdout)
            self.assertFalse((self.home / "unexpected").exists())

    def test_worker_without_answer_matches_python_only_for_stable_absent_final(self):
        empty = self.base / "empty"
        empty.mkdir()
        run = "bgw-012345abcdef"
        folder = self.home / ".moru/lab-workers/bg" / run
        folder.mkdir(parents=True)
        finished = "2026-12-23T03:00:00Z"
        row = {"schema": 1, "mode": "background", "runId": run, "runtime": "codex", "state": "done",
               "summary": "Finished", "lastStep": "Finished", "updatedAt": finished, "finishedAt": finished,
               "denials": [{"tool_name": "Write"}]}
        status = folder / "status.json"
        status.write_text(json.dumps(row))
        before = status.stat().st_mtime_ns
        with patch.dict(os.environ, pretool_environment(self.base), clear=True):
            for action in ("status", "wait", "open"):
                args = ("worker", action, "--run", run)
                expected = self.run_cli(*args, backend="python")
                actual = self.run_cli(*args, path=empty)
                self.assertEqual((0, b""), (expected.returncode, expected.stderr))
                self.assertEqual((0, expected.stdout, b""), (actual.returncode, actual.stdout, actual.stderr))
        self.assertEqual([status], list(folder.iterdir()))
        self.assertEqual(before, status.stat().st_mtime_ns)

    def test_worker_status_defers_uncertain_and_active_records_to_python(self):
        root = self.base / "workers"
        run = "bgw-012345abcdef"
        folder = root / "bg" / run
        folder.mkdir(parents=True)
        row = {"schema": 1, "mode": "background", "runId": run, "state": "done", "runtime": "codex"}
        status = folder / "status.json"
        final = folder / "final.json"
        stub = self.base / "python3"
        stub.write_text('#!/bin/sh\nshift\necho "$*"\nexit 7\n')
        stub.chmod(0o755)

        def deferred(*args, **overrides):
            env = {"MORU_LAB_WORKER_HOME": str(root), **overrides}
            result = self.run_cli("worker", *args, path=self.base, backend="rust", **env)
            self.assertEqual((7, ("worker " + " ".join(args) + "\n").encode(), b""),
                             (result.returncode, result.stdout, result.stderr))

        args = ("status", "--run", run)
        with patch.dict(os.environ, pretool_environment(self.base), clear=True):
            deferred(*args)
            status.write_text(json.dumps(row))
            deferred(*args)
            deferred("wait", "--run", run)
            deferred("open", "--run", run)
            finished = "2026-12-23T03:00:00Z"
            no_answer = {**row, "summary": "Finished", "lastStep": "Finished",
                         "updatedAt": finished, "finishedAt": finished}
            for changes in ({"state": "failed"}, {"summary": "other"}, {"lastStep": "running"},
                            {"reply": None}, {"finishedAt": ""}, {"updatedAt": "changed"}):
                status.write_text(json.dumps({**no_answer, **changes}))
                deferred(*args)
            status.write_text(json.dumps(no_answer))
            final.symlink_to("missing")
            deferred(*args)
            final.unlink()
            spawn = {**no_answer, "state": "failed", "summary": "Unable to start background worker runner",
                     "lastStep": "Failed to start", "pid": None, "turn": 2}
            for changes in ({"pid": 9}, {"turn": 0}, {"turn": True}, {"lastStep": "Resuming"},
                            {"state": "starting"}, {"summary": "other"}, {"updatedAt": "changed"}, {"reply": None}):
                status.write_text(json.dumps({**spawn, **changes}))
                deferred("wait", "--run", run)
            runtime_error = {**spawn, "pid": 42, "summary": "Unable to start codex: missing"}
            for changes in ({"pid": None}, {"pid": 0}, {"pid": -1}, {"pid": True}, {"pid": "42"},
                            {"pid": 42.0}, {"pid": 2 ** 31}, {"turn": False}, {"turn": 0},
                            {"summary": "Unable to start codex: "}, {"summary": "Unable to start codex: \x1f"},
                            {"summary": "Unable to start agy: missing"}, {"summary": "Unable to start codex:missing"},
                            {"runtime": "unknown", "summary": "Unable to start unknown: missing"},
                            {"lastStep": "Running codex"}, {"updatedAt": "later"}, {"reply": "stale"}):
                status.write_text(json.dumps({**runtime_error, **changes}))
                deferred("status", "--run", run)
            exited = {**spawn, "pid": 42, "summary": "Exited with code 9", "lastStep": "Exited with code 9",
                      "denials": [], "launcher": None, "sessionId": "saved", "conversationId": "saved"}
            for changes in ({"pid": None}, {"pid": True}, {"turn": 0}, {"launcher": "relative"},
                            {"sessionId": "other"}, {"denials": [None]}, {"denials": [{}] * 21},
                            {"summary": "x\x1fy", "lastStep": "x\x1fy"}, {"lastStep": "Running codex"},
                            {"summary": "x" * 501, "lastStep": "x" * 117 + "..."},
                            {"summary": "Unable to start codex: x", "lastStep": "Unable to start codex: x"},
                            {"state": "running"}, {"reply": "stale"}, {"updatedAt": "changed"}):
                status.write_text(json.dumps({**exited, **changes}))
                deferred("wait", "--run", run)
            status.write_text(json.dumps(exited))
            final.symlink_to("missing")
            deferred("open", "--run", run)
            final.unlink()
            status.write_text(json.dumps(runtime_error))
            final.symlink_to("missing")
            deferred("wait", "--run", run)
            final.unlink()
            final.write_text('{"answer":"stale"}')
            for failed in (spawn, runtime_error, {**runtime_error, "lastStep": "other"}):
                status.write_text(json.dumps(failed))
                for action in ("wait", "status", "open"):
                    deferred(action, "--run", run)
            status.write_text(json.dumps(no_answer))
            for raw in (b"{", b'{"answer":null}', b"\xff", b'{"answer":"x"}'.ljust((1 << 20) + 1)):
                final.write_bytes(raw)
                deferred(*args)
            final.write_text('{"answer":"old"}')
            for changes in ({"state": "running", "pid": 123}, {"state": "starting"}, {"schema": True},
                            {"runId": "other"}, {"mode": "visible"}, {"state": "unknown"}):
                status.write_text(json.dumps({**row, **changes}))
                deferred(*args)
                deferred("wait", "--run", run)
                deferred("open", "--run", run)
            for changes in ({"runtime": "other"}, {"runtime": "codex", "conversationId": "bad\nid"},
                            {"runtime": "grok", "conversationId": 7}):
                status.write_text(json.dumps({**row, **changes}))
                deferred("open", "--run", run)
            status.write_text(json.dumps({**row, "runtime": "agy", "conversationId": "s-1"}))
            os.mkfifo(self.base / "moru", mode=0o700)
            deferred("open", "--run", run)
            for changes in ({"state": "failed"}, {"denials": [{"tool_name": 7}]}, {"denials": "bad"}):
                status.write_text(json.dumps({**row, **changes}))
                deferred("wait", "--run", run)
            status.write_text(json.dumps(row))
            deferred(*args, PYTHONIOENCODING="latin-1")
            deferred(*args, MORU_LAB_WORKER_HOME="workers")
            deferred("send", "--run", run)
            deferred("wait", "--run", run, "--timeout", "0")

    def _isolate_context_budget(self):
        # The native guard defers to Python when the test runner's PYTHONPATH leaks in.
        clean = patch.dict(os.environ, pretool_environment(self.base), clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def test_context_budget_native_bytes_and_python_fallback(self):
        self._isolate_context_budget()
        empty = self.base / "empty-path"
        empty.mkdir()
        for name in ("-", "-42", "-.5", "-1.25", "-１２"):
            path = self.base / name
            path.write_bytes(b"ok\r\n")
            expected = self.run_cli("context-budget", name, backend="python", cwd=self.base)
            actual = self.run_cli("context-budget", name, path=empty, cwd=self.base)
            self.assertEqual(expected.returncode, 0, expected.stderr)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout, expected.stdout)
            self.assertEqual(path.read_bytes(), b"ok\r\n")
        source = self.base / "-한 글.txt"
        for data in (b"", b"\r\r\n", "\ufeff🙂한\r\n".encode(), b"x" * (1 << 20)):
            source.write_bytes(data)
            args = ("context-budget", "--", source.name)
            expected = self.run_cli(*args, backend="python", cwd=self.base)
            actual = self.run_cli(*args, path=empty, cwd=self.base)
            self.assertEqual(expected.returncode, 0, expected.stderr)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout, expected.stdout)
            self.assertEqual(source.read_bytes(), data)
        source.write_bytes(b"\xff")
        result = self.run_cli("context-budget", str(source))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"UnicodeDecodeError", result.stderr)

    def test_context_budget_streams_through_limit_and_defers_unsafe_inputs(self):
        self._isolate_context_budget()
        empty = self.base / "empty-path"
        empty.mkdir()
        source = self.base / "context.txt"
        alias = self.base / "alias"
        alias.symlink_to(source.name)
        data = bytearray(b"x" * (8 << 20))
        boundary = 16 << 10
        for text in ("\r\n", "é", "한", "🙂"):
            token = text.encode()
            for split in range(1, len(token)):
                start = boundary - split
                data[start:start + len(token)] = token
                boundary += 16 << 10
        data[-3:] = b"\r\r\n"
        source.write_bytes(data)
        args = ("context-budget", str(alias))
        expected = self.run_cli(*args, backend="python")
        actual = self.run_cli(*args, path=empty)
        self.assertEqual((0, b""), (expected.returncode, expected.stderr))
        self.assertEqual((0, expected.stdout, b""), (actual.returncode, actual.stdout, actual.stderr))
        self.assertEqual(source.read_bytes(), data)

        stub = self.base / "python3"
        stub.write_text('#!/bin/sh\nshift\necho "$*"\nexit 7\n')
        stub.chmod(0o755)

        def deferred(path):
            result = self.run_cli("context-budget", str(path), backend="rust", path=self.base)
            self.assertEqual((7, f"context-budget {path}\n".encode(), b""),
                             (result.returncode, result.stdout, result.stderr))

        # The cap applies before newline conversion, even when normalized text fits.
        source.write_bytes(data + b"x")
        deferred(alias)
        for invalid in (b"\xf0\x9f\x99", b"\xf0\x9f\x99\xff"):
            source.write_bytes(b"x" * ((2 << 20) - 1) + invalid)
            deferred(source)
        deferred(self.base)
        deferred(self.base / "missing")
        fifo = self.base / "pipe"
        os.mkfifo(fifo)
        deferred(fifo)

    def test_checkout_fast_path_and_python_rollback_match(self):
        for root in (self.git.main, self.git.linked, self.git.detached):
            with self.subTest(root=root.name):
                payload = request(root)
                expected = rows(invoke(PYTHON, payload, backend="python"))
                self.assertEqual(expected, rows(self.run_cli("checkout-identity", data=payload)))
                self.assertEqual(expected, rows(self.run_cli("checkout-identity", data=payload, backend="python")))
                self.assertEqual(expected, rows(self.run_cli("checkout-identity", data=payload, metadata="python")))

    def test_native_fast_path_has_no_python_or_toolchain_on_path(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        expected = rows(invoke(PYTHON, request(self.git.main), backend="python"))
        self.assertEqual(expected, rows(self.run_cli("checkout-identity", data=request(self.git.main), path=empty)))

    def test_path_claims_record_runs_without_python_and_appends_once(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        project = self.base / "web project"
        project.mkdir()
        log = project / ".moru/live-web/edits.jsonl"
        args = ("path-claims", "record", "--project", str(project))
        with patch.dict(os.environ, pretool_environment(self.base), clear=True):
            result = self.run_cli(
                *args, "--files", "src/../한.tsx", "./index.tsx", path=empty,
                MORU_SESSION_ID="fixture",
            )
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertEqual(log.read_bytes(), result.stdout)
            entry = json.loads(result.stdout)
            self.assertEqual((entry["session"], entry["files"]), ("fixture", ["한.tsx", "index.tsx"]))
            self.assertTrue(entry["time"].endswith("+00:00"))
            rejected = self.run_cli(*args, "--holder", "fixture", "--files", "../outside.tsx", path=empty)
            self.assertEqual(
                (rejected.returncode, rejected.stdout, rejected.stderr),
                (1, b"", b"outside the project: ../outside.tsx\n"),
            )
            self.assertEqual(log.read_bytes(), result.stdout)

    def test_path_claims_status_runs_without_python_and_preserves_cleanup(self):
        from datetime import datetime, timedelta, timezone

        empty = self.base / "empty-path"
        empty.mkdir()
        project = self.base / "web project"
        project.mkdir()
        args = ("path-claims", "status", "--project", str(project))
        with patch.dict(os.environ, pretool_environment(self.base), clear=True):
            result = self.run_cli(*args, "--json", path=empty)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"[]\n", b""))
            claims = project / ".moru/claims"
            claims.mkdir(parents=True)
            path = claims / "header.json"
            now = datetime.now(timezone.utc)
            claim = {
                "path": "src/Header.tsx",
                "holder": "tester",
                "since": now.isoformat(timespec="seconds"),
                "expires": (now + timedelta(minutes=5)).isoformat(timespec="seconds"),
            }
            path.write_text(json.dumps(claim), encoding="utf-8")
            result = self.run_cli(*args, "--json", path=empty)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertEqual(json.loads(result.stdout), [claim])
            result = self.run_cli(*args, path=empty)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertIn(b"held by tester since", result.stdout)
            claim["expires"] = (now - timedelta(minutes=5)).isoformat(timespec="seconds")
            path.write_text(json.dumps(claim), encoding="utf-8")
            result = self.run_cli(*args, "--json")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"[]\n", b""))
            self.assertFalse(path.exists())

    def test_path_claims_release_runs_without_python_and_matches_reference(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        project = self.base / "web project"
        claims = project / ".moru/claims"

        def seed(path, holder, **fields):
            filename = hashlib.sha1(path.encode()).hexdigest() + ".json"
            record = {"path": path, "holder": holder, "since": "2026-01-01T00:00:00+00:00",
                      "expires": "2099-01-01T00:00:00+00:00", **fields}
            return filename, json.dumps(record).encode()

        own = seed("src/한.tsx", "owner")
        other = seed("src/App.tsx", "other", since=None)
        another = seed("src/Other.tsx", "second")
        expired = seed("stale.tsx", "owner", expires="2025-01-01T00:00:00+00:00")
        legacy = seed("src/App.tsx", "other", since=42)
        scenarios = (
            ("selected", [own, other, another], ("--path", "src/./한.tsx", "--path", "src/한.tsx",
                                               "--path", "src/App.tsx", "--path", "src/Other.tsx"),
             3, [other, another], True),
            ("all", [own, other], ("--all",), 0, [other], True),
            ("absent", [], ("--all",), 0, [], True),
            ("outside", [own], ("--path", "src/한.tsx", "--path", "../outside"), 1, [own], True),
            ("expired", [own, expired], ("--all",), 0, [], False),
            ("legacy refusal", [own, legacy], ("--path", "src/한.tsx", "--path", "src/App.tsx"),
             3, [legacy], False),
            ("conflicting flags", [own], ("--path", "src/한.tsx", "--all"), 2, [own], False),
        )
        args = ("path-claims", "release", "--project", str(project))
        with patch.dict(os.environ, pretool_environment(self.base), clear=True):
            for name, initial, options, code, remaining, native in scenarios:
                with self.subTest(name=name):
                    for backend, path in (("python", None), ("auto", empty if native else None)):
                        if claims.exists():
                            for record in claims.iterdir():
                                record.unlink()
                            claims.rmdir()
                        if initial:
                            claims.mkdir(parents=True, exist_ok=True)
                            for filename, raw in initial:
                                (claims / filename).write_bytes(raw)
                        result = self.run_cli(*args, *options, backend=backend, path=path,
                                              MORU_SESSION_ID="owner")
                        actual = (result.returncode, result.stdout, result.stderr)
                        self.assertEqual(result.returncode, code, actual)
                        self.assertEqual({p.name: p.read_bytes() for p in claims.glob("*.json")},
                                         dict(remaining))
                        if backend == "python":
                            expected = actual
                        else:
                            self.assertEqual(actual, expected)

    def test_path_claims_check_runs_without_python(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        project = self.base / "web project"
        log = project / ".moru/live-web/checks.jsonl"
        log.parent.mkdir(parents=True)
        cutoff = "2026-10-15T09:16:12Z"
        clean = {"time": cutoff, "files": ["src/Header.tsx"], "errors": []}
        problem = {"time": cutoff, "files": ["src/App.tsx"], "errors": ["reload error"]}
        log.write_text("\n".join(map(json.dumps, [clean, problem])) + "\n", encoding="utf-8")
        args = ("path-claims", "check", "--project", str(project), "--since", cutoff)
        with patch.dict(os.environ, pretool_environment(self.base), clear=True):
            for filename, code, status, check in (
                ("Header.tsx", 0, "ok", clean),
                ("App.tsx", 4, "problems", problem),
                ("missing.tsx", 5, "none", None),
            ):
                with self.subTest(filename=filename):
                    result = self.run_cli(*args, "--files", filename, "--json", path=empty)
                    self.assertEqual((result.returncode, result.stderr), (code, b""))
                    self.assertEqual(json.loads(result.stdout), {"status": status, "check": check})
            result = self.run_cli(*args, "--files", "Header.tsx", path=empty)
            self.assertIn(b"Header.tsx: no views; errors 0; reload ok", result.stdout)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            result = self.run_cli("path-claims", "check", "--project", str(project), "--files")
            self.assertEqual((result.returncode, result.stdout), (2, b""))
            self.assertIn(b"expected at least one argument", result.stderr)

    def test_microsoft_decision_alias_runs_without_python_and_delegates_execute(self):
        empty = self.base / "empty-path"
        empty.mkdir()
        path = self.base.resolve() / "evidence 한글.json"
        path.write_text(json.dumps({"query": "Research?", "sources": [{
            "id": "한글", "url": "https://example.com", "title": "Fixture", "text": "Fixture content",
        }]}), encoding="utf-8")
        cache = self.base.resolve() / "missing-cache"
        args = ("microsoft-decision", "--input", str(path), "--cache-dir", str(cache))
        env = {**pretool_environment(self.base), "OPENROUTER_API_KEY": ""}
        with patch.dict(os.environ, env, clear=True):
            reference = self.run_cli(*args, backend="python", cwd=self.base)
            native = self.run_cli(*args, path=empty, cwd=self.base)
            self.assertEqual((native.returncode, native.stdout, native.stderr),
                             (0, reference.stdout, b""))
            self.assertEqual(reference.returncode, 0)
            self.assertEqual(json.loads(native.stdout)["results"][0]["reason"], "cache_miss")
            self.assertFalse(cache.exists())
            for flags in (("--help",), ("--execute",), ("--max-calls=-1",)):
                with self.subTest(flags=flags):
                    reference = self.run_cli(*args, *flags, backend="python", cwd=self.base)
                    fallback = self.run_cli(*args, *flags, cwd=self.base)
                    self.assertEqual((fallback.returncode, fallback.stdout, fallback.stderr),
                                     (reference.returncode, reference.stdout, reference.stderr))
            execute = self.run_cli(*args, "--execute", path=empty, cwd=self.base)
        self.assertEqual((execute.returncode, execute.stdout), (127, b""))
        self.assertFalse(cache.exists())

    def test_microsoft_decision_alias_refuses_stale_shared_contract(self):
        root = copied_build_root(self.base / "source-copy")
        _, directories = pretool_contract(PROJECT)
        for relative in directories:
            (root / relative).mkdir(parents=True, exist_ok=True)
        for marker in ("AGENTS.md", "index.md"):
            (root / marker).write_bytes((PROJECT / marker).read_bytes())
        home = self.base / "copied-home"
        install(home, root)
        launcher = home / ".moru/bin/moru-hook"
        empty = self.base / "empty-path"
        empty.mkdir()
        path = self.base.resolve() / "input.json"
        path.write_text('{"query": "Fixture", "sources": []}', encoding="utf-8")
        args = ("microsoft-decision", "--input", str(path))
        env = {"path": empty, "cwd": self.base, "MORU_HOME": str(root), "PYTHONUTF8": "1"}
        with patch.dict(os.environ, pretool_environment(self.base, root), clear=True):
            valid = run_launcher(launcher, home, *args, **env)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(valid.stdout)["network_calls"], 0)
            contract = root / "scripts/research-triage/decision_contract.json"
            contract.write_bytes(contract.read_bytes() + b"\n")
            stale = run_launcher(launcher, home, *args, **env)
        self.assertEqual((stale.returncode, stale.stdout), (127, b""))
        self.assertIn(b"failed to exec python3", stale.stderr)

    def test_legacy_stdio_argv_cwd_env_and_process_parent_are_preserved(self):
        root = fixture_root(self.base / "fixture root", "import json,os,sys\n"
                            "print(json.dumps({'ppid':os.getppid(),'argv':sys.argv,'stdin':sys.stdin.read(),"
                            "'cwd':os.getcwd(),'sentinel':os.environ['INGRESS_SENTINEL']}))\n")
        for backend in ("auto", "rust"):
            result = self.run_cli("workflow", "argument with space", "--flag", data=b"retained stdin\n",
                                  cwd=self.base, backend=backend, MORU_HOME=str(root), INGRESS_SENTINEL="retained")
            report = rows(result)[0]
            self.assertEqual(os.getpid(), report["ppid"])
            self.assertEqual([str(root.resolve() / "scripts/workflow.py"), "argument with space", "--flag"], report["argv"])
            self.assertEqual("retained stdin\n", report["stdin"])
            self.assertEqual(str(self.base.resolve()), report["cwd"])
            self.assertEqual("retained", report["sentinel"])

    def test_legacy_failures_crashes_and_soft_fail_are_preserved(self):
        root = fixture_root(self.base / "fixture", "raise SystemExit(7)\n")
        self.assertEqual(7, self.run_cli("workflow", MORU_HOME=str(root)).returncode)
        self.assertEqual(0, self.run_cli("workflow", MORU_HOME=str(root), soft="1").returncode)
        self.assertEqual(7, self.run_cli("workflow", backend="rust", MORU_HOME=str(root)).returncode)
        self.assertEqual(0, self.run_cli("workflow", backend="rust", MORU_HOME=str(root), soft="1").returncode)
        (root / "scripts/workflow.py").write_text("raise RuntimeError('fixture failure')\n")
        crashed = self.run_cli("workflow", MORU_HOME=str(root))
        self.assertEqual(1, crashed.returncode)
        self.assertIn(b"RuntimeError: fixture failure", crashed.stderr)
        self.assertEqual(0, self.run_cli("workflow", MORU_HOME=str(root), soft="1").returncode)

    def test_legacy_signal_is_not_converted_to_a_successful_exit(self):
        root = fixture_root(self.base / "fixture", "import os,signal\nos.kill(os.getpid(),signal.SIGTERM)\n")
        self.assertEqual(-signal.SIGTERM, self.run_cli("workflow", backend="rust", MORU_HOME=str(root)).returncode)

    def test_help_unknown_alias_and_empty_args_match_python_reference(self):
        for arguments in (("--help",), ("help",), ("missing-alias",), ()):
            with self.subTest(arguments=arguments):
                python = self.run_cli(*arguments, backend="python")
                for backend in ("auto", "rust"):
                    rust = self.run_cli(*arguments, backend=backend)
                    self.assertEqual((python.returncode, python.stdout, python.stderr),
                                     (rust.returncode, rust.stdout, rust.stderr))

    def test_native_usage_backend_validation_and_soft_fail(self):
        self.assertEqual(0, self.run_cli("checkout-identity", "--help").returncode)
        self.assertEqual(2, self.run_cli("checkout-identity", "--bad").returncode)
        self.assertEqual(0, self.run_cli("checkout-identity", "--bad", soft="1").returncode)
        for backend in ("auto", "python", "rust"):
            self.assertEqual(2, self.run_cli("checkout-identity", backend=backend, metadata="invalid").returncode)
        self.assertEqual(2, self.run_cli("--help", backend="invalid").returncode)

    def test_checkout_help_matches_both_python_rollback_paths(self):
        native = self.run_cli("checkout-identity", "--help")
        for options in ({"backend": "python"}, {"metadata": "python"}):
            python = self.run_cli("checkout-identity", "--help", **options)
            self.assertEqual((native.returncode, native.stdout, native.stderr),
                             (python.returncode, python.stdout, python.stderr))

    def test_missing_native_falls_back_and_forced_native_reports_absence(self):
        (self.launcher.parent / "moru-hook-native").unlink()
        expected = rows(invoke(PYTHON, request(self.git.main), backend="python"))
        self.assertEqual(expected, rows(self.run_cli("checkout-identity", data=request(self.git.main))))
        self.assertEqual(127, self.run_cli("checkout-identity", backend="rust").returncode)

    def test_failed_native_execution_is_not_replayed_in_python(self):
        native = self.launcher.parent / "moru-hook-native"
        native.write_text("#!/bin/sh\nread consumed\nexit 23\n")
        native.chmod(0o755)
        result = self.run_cli("checkout-identity", data=request(self.git.main))
        self.assertEqual(23, result.returncode)
        self.assertEqual(b"", result.stdout)

    def test_explicit_python_can_execute_the_polyglot_launcher(self):
        result = subprocess.run([sys.executable, str(self.launcher), "--help"],
                                capture_output=True, timeout=5)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(b"checkout-identity", result.stdout)

    def test_path_lookup_import_does_not_load_installer_or_template(self):
        code = ("import sys; from support.stable_launcher import stable_launcher_path; "
                "assert 'support.native_launcher_install' not in sys.modules; "
                "assert 'support.launcher_python' not in sys.modules")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=PROJECT,
                                env=dict(os.environ, PYTHONPATH=str(PROJECT / "scripts")),
                                capture_output=True, timeout=5)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_native_input_io_failure_preserves_hook_soft_fail(self):
        for soft, expected in (("0", 1), ("1", 0)):
            descriptor = os.open(self.home, os.O_RDONLY)
            try:
                env = dict(os.environ, HOME=str(self.home), MORU_HOOK_SOFT_FAIL=soft,
                           MORU_LAUNCHER_BACKEND="rust", MORU_CHECKOUT_IDENTITY_BACKEND="rust")
                result = subprocess.run([str(self.launcher), "checkout-identity"], stdin=descriptor,
                                        capture_output=True, env=env, timeout=5)
                self.assertEqual(expected, result.returncode, result.stderr)
            finally:
                os.close(descriptor)

    def test_setup_is_idempotent_and_dry_run_does_not_create_a_home(self):
        before = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        self.assertTrue(all(r["status"] == "ok" for r in install(self.home)))
        after = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        dry_home = self.base / "dry home"
        self.assertTrue(all(r["status"] == "missing" for r in install(dry_home, dry_run=True)))
        self.assertFalse(dry_home.exists())

    def test_stale_sources_and_tampered_artifacts_do_not_enable_native(self):
        root = copied_build_root(self.base / "build fixture")
        self.assertIsNotNone(artifact_plan(root, self.base / "target"))
        source = root / "native/checkout-identity/src/launcher_main.rs"
        original = source.read_text()
        source.write_text(original + "\n// stale build\n")
        self.assertIsNone(artifact_plan(root, self.base / "target"))
        home = self.base / "stale home"
        install(home, root)
        self.assertTrue((home / ".moru/bin/moru-hook").read_text().startswith("#!/usr/bin/env python3"))
        source.write_text(original)
        (root / ".moru/native/bin/moru-native-launcher").write_bytes(b"tampered")
        self.assertIsNone(artifact_plan(root, self.base / "target"))

    def test_corrupted_installed_native_is_reported_and_repaired(self):
        native = self.launcher.parent / "moru-hook-native"
        native.write_bytes(b"broken")
        self.assertEqual("missing", install(self.home, dry_run=True)[0]["status"])
        self.assertEqual("installed", install(self.home)[0]["status"])
        self.assertEqual(hashlib.sha256(NATIVE.read_bytes()).digest(), hashlib.sha256(native.read_bytes()).digest())

    def test_inventory_covers_each_unique_entry_owner_once(self):
        tree = ast.parse(_launcher_script_text())
        aliases = next(ast.literal_eval(n.value) for n in tree.body
                       if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCRIPT_ALIASES" for t in n.targets))
        expected = {"scripts/" + p for p in aliases.values()} | {"scripts/support/stable_launcher.py"}
        document = (PROJECT / "docs/native-runtime-migration.md").read_text()
        covered = [line.split("|")[2].strip().strip("`") for line in document.splitlines()
                   if line.startswith("| ") and line.split("|")[1].strip().isdigit()
                   and int(line.split("|")[1].strip()) <= 31]
        self.assertEqual(31, len(covered))
        self.assertEqual(len(covered), len(set(covered)))
        # Promoting an inventoried ancillary CLI to a launcher alias does not
        # create another primary unit. An alias absent from all rows still fails.
        ancillary = {line.split("|")[2].strip().strip("`") for line in document.splitlines()
                     if line.startswith("| ") and line.split("|")[1].strip().isdigit()
                     and int(line.split("|")[1].strip()) > 31}
        self.assertEqual(expected, set(covered) | (expected & ancillary))

    def test_inventory_covers_all_direct_python_entrypoints(self):
        tree = ast.parse(_launcher_script_text())
        aliases = next(ast.literal_eval(n.value) for n in tree.body
                       if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCRIPT_ALIASES" for t in n.targets))
        owners = {"scripts/" + path for path in aliases.values()}
        paths = subprocess.check_output(["git", "ls-files", "--", "scripts"], cwd=PROJECT, text=True).splitlines()
        for path in paths:
            if not path.endswith(".py"):
                continue
            module = ast.parse((PROJECT / path).read_text())
            for node in module.body:
                if (isinstance(node, ast.If)
                        and any(isinstance(n, ast.Name) and n.id == "__name__" for n in ast.walk(node.test))
                        and any(isinstance(n, ast.Constant) and n.value == "__main__" for n in ast.walk(node.test))):
                    owners.add(path)
        owners.add("scripts/support/stable_launcher.py")
        document = (PROJECT / "docs/native-runtime-migration.md").read_text()
        covered = [line.split("|")[2].strip().strip("`") for line in document.splitlines()
                   if line.startswith("| ") and line.split("|")[1].strip().isdigit()]
        self.assertEqual(len(covered), len(set(covered)))
        self.assertEqual(owners, set(covered))

    def test_trusted_native_lookup_is_recognized_as_read_only(self):
        for suffix in ("checkout-identity", "checkout-identity --help"):
            command = f"{stable_launcher_path()} {suffix}"
            cwd, tokens, simple = gate.bash_invocation({"tool_input": {"command": command}}, Path("/tmp"))
            self.assertEqual("read_only", gate.bash_command_kind(tokens, simple, cwd))

    def test_native_lookup_recognition_does_not_allow_impostors_or_writes(self):
        for command in ("/tmp/moru-hook checkout-identity", f"{stable_launcher_path()} checkout-identity --bad"):
            cwd, tokens, simple = gate.bash_invocation({"tool_input": {"command": command}}, Path("/tmp"))
            self.assertNotEqual("read_only", gate.bash_command_kind(tokens, simple, cwd))
        redirected = f"{stable_launcher_path()} checkout-identity > /tmp/not-created"
        self.assertIn(Path("/tmp/not-created"), gate.raw_path_arguments(redirected))


if __name__ == "__main__":
    unittest.main()
