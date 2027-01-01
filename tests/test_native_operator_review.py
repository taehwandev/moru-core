"""Compare the public auto route without PATH tools to the Python reference."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from agent_state_lock import nonblocking_state_locks, state_lock
from codex_operator_review import OperatorReview
from support.stable_launcher import _launcher_script_text


class NativeOperatorReview(unittest.TestCase):
    def setUp(self):
        from native_launcher_support import require_launcher_binary
        native = require_launcher_binary()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.state = self.home / "state"
        self.launcher = self.home / ".moru/bin/moru-hook"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text(_launcher_script_text(native=True))
        self.launcher.chmod(0o755)
        self.launcher.with_name("moru-hook-native").symlink_to(native)
        (self.home / ".moru/moru-root").write_text(str(ROOT))
        self.env = dict(HOME=str(self.home), MORU_STATE_HOME=str(self.state),
                        CODEX_THREAD_ID="session", PATH="", LANG="en_US.UTF-8")
        context = patch.dict(os.environ, self.env)
        context.start()
        self.addCleanup(context.stop)
        self.payload = dict(session_id="session", cwd=str(self.home),
                            tool_name="Bash", tool_input={"command": "example"})
        allowed, message = self.request()
        self.assertFalse(allowed)
        self.id = re.search(r"--request-id ([a-f0-9]{64})", message)[1]
        self.path = OperatorReview._path(self.id)
        self.record = OperatorReview._read(self.path)
        self.standing = OperatorReview._standing_path(self.record["approval_id"])

    def request(self):
        return OperatorReview.request(self.payload, "reason", "ticketed_product_branch")

    def test_unsupported_state_paths_defer_without_creating_other_stores(self):
        cwd = self.home / "cwd"
        cwd.mkdir()
        interpreter = self.home / "python3"
        interpreter.write_text('#!/bin/sh\necho called >> "$TRACE"\nexec "$REFERENCE" "$@"\n')
        interpreter.chmod(0o755)
        trace = self.home / "calls"
        # APFS rejects non-UTF-8 names. Use a file parent to force a Python
        # storage error on every host without creating an undecodable directory.
        raw = os.fsdecode(os.fsencode(interpreter) + b"/state-\xff")
        cases = [
            ("~", str(self.home), self.home),
            (" ~/state ", str(self.home), self.state),
            (raw, str(self.home), None),
            ("", "relative", cwd / "relative/.moru"),
            # Never let the Python reference access a named account or /.moru.
            ("~user/x", str(self.home), None),
            ("", "", None),
        ]
        for override, home, store in cases:
            with self.subTest(override=override, home=home):
                env = dict(self.env, HOME=home, MORU_HOME=str(ROOT), PATH=str(self.home),
                           REFERENCE=sys.executable, TRACE=str(trace), MORU_STATE_HOME=override)
                args = ["operator-review", "--request-id", self.id if store or override == raw else "invalid",
                        "--decision", "approve"]
                if store:
                    record = store / "codex-operator-review" / self.path.name
                    record.parent.mkdir(parents=True, exist_ok=True)
                    OperatorReview._write(record, self.record)
                trace.write_text("")
                reference = subprocess.run([sys.executable, self.launcher, *args], env=env,
                                           cwd=cwd, capture_output=True, timeout=5)
                self.assertEqual(reference.returncode, 0 if store else 2, reference.stderr)
                if store:
                    expected = record.read_bytes()
                    OperatorReview._write(record, self.record)
                actual = subprocess.run([self.launcher, *args], env=env, cwd=cwd,
                                        capture_output=True, timeout=5)
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (reference.returncode, reference.stdout, reference.stderr))
                self.assertEqual(trace.read_text(), "called\n")
                if store:
                    self.assertEqual(record.read_bytes(), expected)
                self.assertFalse((self.home / ".moru/codex-operator-review").exists())
                self.assertFalse((cwd / ".moru").exists())
                self.assertFalse(any(p.name.startswith("~") for p in cwd.iterdir()))

    def compare(self, decision, expected=2, request_id=None):
        args = ["--request-id", request_id or self.id, "--decision", decision]
        with tempfile.TemporaryDirectory(dir=self.home) as container:
            other = Path(container) / "reference"
            shutil.copytree(self.state, other)
            reference = subprocess.run([sys.executable, ROOT / "scripts/codex_operator_review.py", *args],
                                       env=dict(self.env, MORU_STATE_HOME=str(other)), capture_output=True)
            actual = subprocess.run([self.launcher, "operator-review", *args],
                                    env=self.env, capture_output=True, timeout=5)
            self.assertEqual(reference.returncode, expected)
            self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                             (expected, reference.stdout, reference.stderr))

            def snapshot(root):
                return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            self.assertEqual(snapshot(self.state), snapshot(other))

    def test_python_request_consumes_once_then_honours_rejection(self):
        self.compare("approve", 0)
        self.assertTrue(self.request()[0])
        self.assertFalse(self.request()[0])
        self.compare("reject", 0)
        self.assertIn("rejected", self.request()[1])

    def test_standing_and_revocation_across_sessions(self):
        self.compare("always", 0)
        self.env["CODEX_THREAD_ID"] = self.payload["session_id"] = "other"
        self.assertTrue(self.request()[0])
        self.compare("revoke", 0)
        self.assertFalse(self.request()[0])
        self.compare("revoke")

    def test_denials(self):
        for key in ("status", "code", "session_id", "expires_at", "approval_id"):
            with self.subTest(key=key):
                OperatorReview._write(self.path, dict(self.record, **{key: "../unknown"}))
                self.compare("always")
        for raw in (b"not JSON", b"[]", b"{}"):
            self.path.write_bytes(raw)
            self.compare("approve")
        OperatorReview._write(self.path, dict(self.record, approval_id="bad"))
        self.compare("revoke")
        OperatorReview._write(self.path, dict(self.record, expires_at=time.time() - 1))
        self.compare("approve")
        OperatorReview._write(self.path, self.record)
        self.compare("approve", request_id="A" * 64)
        self.compare("approve", request_id="../x")
        self.compare("approve", request_id="0" * 64)
        self.compare("revoke")
        del self.env["CODEX_THREAD_ID"]
        self.compare("approve")
        OperatorReview.resolve(self.id, "always", "session")
        self.compare("revoke")

    def test_usage_layout_matches_across_terminal_widths(self):
        for columns in ("72", "80", "105", "120", "512"):
            with self.subTest(columns=columns):
                self.env["COLUMNS"] = columns
                self.compare("approve", request_id="0" * 64)

    def test_python_standing_record_can_be_revoked_after_expiry(self):
        OperatorReview.resolve(self.id, "always", "session")
        OperatorReview._write(self.path, dict(self.record, status="always", expires_at=0))
        self.compare("revoke", 0)
        self.assertFalse(self.request()[0])

    def test_source_mismatch_declines_before_lock_creation(self):
        root = self.home / "other"
        (root / "scripts").mkdir(parents=True)
        for marker in ("AGENTS.md", "index.md", "scripts/workflow.py"):
            (root / marker).touch()
        (root / "scripts/codex_operator_review.py").write_text(
            "if __name__ == '__main__': print('reference')\n")
        (self.home / ".moru/moru-root").write_text(str(root))
        env = dict(self.env, PATH=str(Path(sys.executable).parent))
        result = subprocess.run([self.launcher, "operator-review", "--request-id", "0"*64,
                                 "--decision", "approve"], env=env, capture_output=True)
        self.assertEqual((result.returncode, result.stdout), (0, b"reference\n"), result.stderr)
        self.assertFalse((self.path.parent / ("." + "0"*64 + ".json.lock")).exists())

    def start_answer(self):
        return subprocess.Popen([self.launcher, "operator-review", "--decision", "always",
                                 "--request-id", self.id], env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)

    def test_reads_after_python_unlock(self):
        with state_lock(self.path):
            child = self.start_answer()
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=0.3)
            OperatorReview._write(self.path, dict(self.record, expires_at=0))
        self.assertIn(b"expired", child.communicate(timeout=5)[1])
        self.assertEqual(child.returncode, 2)
        self.assertFalse(self.standing.exists())

    def test_holds_record_while_waiting_for_standing_and_never_replays(self):
        with state_lock(self.standing):
            child = self.start_answer()
            for _ in range(200):
                try:
                    with nonblocking_state_locks(), state_lock(self.path):
                        pass
                except BlockingIOError:
                    break
                time.sleep(0.01)
            else:
                self.fail("native writer did not hold the record lock")
            self.assertFalse(self.standing.exists())
            # Force the second rename to fail after the standing write.
            self.path.rename(self.home / "saved")
            self.path.mkdir()
        out, err = child.communicate(timeout=5)
        self.assertEqual((child.returncode, out), (2, b""))
        self.assertIn(b"cannot update operator review state", err)
        self.assertEqual(json.loads(self.standing.read_bytes())["status"], "always")
        self.assertFalse(list(self.state.rglob("*.tmp")))

    def test_unproven_syntax_replays_before_state(self):
        args = ["--decision", "invalid", "--request-id", self.id]
        env = dict(self.env, PATH=str(Path(sys.executable).parent))
        result = subprocess.run([self.launcher, "operator-review", *args], env=env, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"invalid choice", result.stderr)
        self.assertEqual(self.record, OperatorReview._read(self.path))
