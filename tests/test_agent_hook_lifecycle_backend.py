"""A Python lifecycle invocation owns its verdict, ledger and continuation end to end."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_gate_evidence import reset_gate_evidence_ledger
import agent_continuation_store
from native_pretool_support import environment, result
from support.stable_launcher import _launcher_script_text
from test_agent_runtime_session import ROUTE, RuntimeFixture


class LifecycleBackendTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.env = dict(environment(self.base), MORU_AI_TOOL="claude", CLAUDE_CODE_SESSION_ID="old-session")
        self.launcher = self.base / "home/.moru/bin/moru-hook"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text(_launcher_script_text(native=True))
        self.launcher.chmod(0o755)
        (self.launcher.parent.parent / "moru-root").write_text(str(ROOT) + "\n")
        with patch.dict(os.environ, self.env, clear=True), patch.dict(
            ROUTE, command="refactor", gates=["tests", "review hook", "retrospective check"]
        ):
            self.run_state = RuntimeFixture(str(self.base))
            reset_gate_evidence_ledger(self.run_state.evidence, self.run_state.preflight)
        self.project = self.run_state.project
        self.state = self.project / ".moru"
        shutil.copytree(self.state, self.base / "initial")
        # Separate entry from re-entry. A rejected private probe normally falls
        # back silently, so a correct verdict alone cannot detect the extra exec.
        probe = self.launcher.with_name("moru-hook-native")
        probe.write_text('#!/bin/sh\necho called >> "$HOME/probes"\nexit 125\n')
        probe.chmod(0o755)

    def snapshot(self):
        files = {}
        for path in self.state.rglob("*"):
            if not path.is_file():
                continue
            name = path.relative_to(self.state).as_posix()
            if path.suffix == ".jsonl":
                rows = [json.loads(line) for line in path.read_bytes().splitlines()]
                for row in rows:
                    row["recorded_at"] = self.clock(row["recorded_at"])
                    self.assertIsInstance(row["timings"]["hook_total"], int)
                    row["timings"]["hook_total"] = 0
                files[name] = rows
            elif path.suffix == ".json" and path.name != "preflight.json":
                payload = json.loads(path.read_bytes())
                if path.name == "run-registry.json":
                    for run in payload["runs"]:
                        run["updated_at"] = self.clock(run["updated_at"])
                elif path.name == "continuation.json":
                    payload["updated_at"] = self.clock(payload["updated_at"])
                elif path.name == "gate-evidence.json":
                    for entry in payload["entries"]:
                        entry["created_at"] = self.clock(entry["created_at"])
                files[name] = payload
            else:
                files[name] = path.read_bytes()
        return files

    def clock(self, stamp):
        self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT")
        return "<timestamp>"

    def invoke(self, backend, args, *, data=b"", **extra):
        fixture = self.run_state
        done = subprocess.run(
            [self.launcher, *args, "--project", self.project, "--rules", fixture.rules,
             "--evidence", fixture.evidence],
            input=data, cwd=self.project, env=dict(self.env, MORU_LAUNCHER_BACKEND=backend, **extra),
            capture_output=True, timeout=30,
        )
        return result(done), self.snapshot()

    def compare(self, args, code, **options):
        reference = self.invoke("python", args, **options)
        self.assertEqual(code, reference[0][0], reference[0])
        self.state.rename(self.base / "reference")
        shutil.copytree(self.base / "initial", self.state)
        actual = self.invoke("auto", args, **options)
        self.assertEqual(reference, actual)
        self.assertFalse((self.base / "home/probes").exists(), "Python re-entered the native launcher")

    def entries(self):
        ledger = self.run_state.evidence.with_name("gate-evidence.json")
        return json.loads(ledger.read_bytes())["entries"]

    def test_single_gate_records_valid_tests(self):
        self.compare(["gate", "--gate-name", "tests", "--field", "check=python3 -m unittest test_demo",
                      "--field", "result=3 tests passed, 0 failures"], 0)
        self.assertEqual("tests", self.run_state.packet()["checkpoint"]["last_completed"])

    def test_batch_cannot_attest_review_or_drop_a_failed_gate(self):
        batch = [{"gate": "review hook", "status": "SUCCESS"}, {"gate": "tests", "status": "FAIL"}]
        self.compare(["agent-hook", "gate-batch", "--gate-record", json.dumps(batch)], 0)
        self.assertEqual([("tests", "FAIL")], [(row["gate"], row["status"]) for row in self.entries()])

    def test_unsuccessful_tests_cannot_be_recorded_as_success(self):
        bad = {"gate": "tests", "fields": {"check": "unit", "executed": 1, "passed": 0,
                                           "failed": 1, "skipped": 0, "exit_code": 1}}
        self.compare(["gate-batch", "--gate-record", json.dumps(bad)], 1)
        self.assertEqual([], self.entries())

    def test_malformed_batch_cannot_write_a_partial_success(self):
        self.compare(["gate-batch", "--gate-record", '{"gate":"tests"}', "--gate-record", "["], 1)
        self.assertEqual([], self.entries())

    def test_checkpoint_consumes_stdin_once(self):
        self.compare(["checkpoint", "--checkpoint-kind", "decision", "--work-stdin"], 0,
                     data=b'{"objective":"Preserve the scoped decision"}')
        self.assertEqual("Preserve the scoped decision", self.run_state.packet()["work"]["objective"])

    def test_worker_cannot_update_parent(self):
        self.compare(["gate", "--gate-name", "tests"], 2, MORU_PARENT_EVIDENCE_READONLY="1")
        self.assertEqual(0, self.run_state.packet()["generation"])

    def test_invalid_work_preserves_packet(self):
        self.compare(["checkpoint", "--checkpoint-kind", "decision", "--work-json", "[]"], 1)
        self.assertEqual(0, self.run_state.packet()["generation"])

    def test_in_process_caller_keeps_backend_after_success_and_usage_error(self):
        main = runpy.run_path(str(ROOT / "scripts/agent-hook.py"))["main"]
        fixture = self.run_state
        argv = ["agent-hook.py", "checkpoint", "--project", str(self.project),
                "--rules", str(fixture.rules), "--evidence", str(fixture.evidence)]
        with patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            os.environ.pop("MORU_LAUNCHER_BACKEND")
            with patch.object(sys, "argv", [*argv, "--work-template"]):
                self.assertEqual(0, main())
            self.assertNotIn("MORU_LAUNCHER_BACKEND", os.environ)
            os.environ["MORU_LAUNCHER_BACKEND"] = "rust"
            with patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as caught:
                main()
            self.assertEqual(2, caught.exception.code)
            self.assertEqual("rust", os.environ["MORU_LAUNCHER_BACKEND"])
            self.assertFalse((self.base / "home/probes").exists())

    def test_decision_rechecks_git_privacy_before_replacing_packet(self):
        main = runpy.run_path(str(ROOT / "scripts/agent-hook.py"))["main"]
        fixture = self.run_state
        packet = fixture.evidence.with_name("continuation.json")
        ignore = self.project / ".gitignore"
        ignore.write_text(".moru/\n")
        subprocess.run(["git", "init", "-q"], cwd=self.project, env=self.env, check=True, timeout=10)
        argv = ["agent-hook.py", "checkpoint", "--project", str(self.project), "--rules", str(fixture.rules),
                "--evidence", str(fixture.evidence), "--checkpoint-kind", "decision"]
        check = agent_continuation_store._check_ignore
        open_directory = agent_continuation_store._open_private_run_directory

        def revoke_ignore(*args):
            directory = open_directory(*args)
            ignore.write_text("")
            return directory

        with (
            patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
            patch.object(agent_continuation_store, "_check_ignore", wraps=check) as checks,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(0, main(), output.getvalue())
            self.assertEqual(2, checks.call_count)
            first = packet.read_bytes()
            with patch.object(agent_continuation_store, "_open_private_run_directory", revoke_ignore):
                self.assertEqual(1, main(), output.getvalue())
            self.assertIn("not_git_ignored", output.getvalue())
            self.assertEqual(first, packet.read_bytes())
