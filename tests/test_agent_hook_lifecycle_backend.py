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
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_gate_evidence import reset_gate_evidence_ledger
import agent_continuation_store
from agent_finish_context import context_nudge
from agent_verification_hook import execute_unittest, unittest_command
from native_pretool_support import environment, result
from support.lifecycle_probes import LifecycleProbe
from support.native_probe_transport import NativeProbe
from support.stable_launcher import _launcher_script_text
from test_agent_runtime_session import ROUTE, RuntimeFixture


class LifecycleBackendTests(unittest.TestCase):
    valid_gate = ["gate", "--gate-name", "tests", "--field", "check=python3 -m unittest test_demo",
                  "--field", "result=3 tests passed, 0 failures"]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.env = dict(environment(self.base), MORU_AI_TOOL="claude", CLAUDE_CODE_SESSION_ID="old-session")
        self.launcher = self.base / "home/.moru/bin/moru-hook"
        self.launcher.parent.mkdir(parents=True)
        # Count execution of the Python body independently of the shell dispatch.
        self.launcher.write_text(_launcher_script_text(native=True).replace(
            '    raise SystemExit(main())',
            '    with (Path.home() / "handover").open("a") as trace:\n'
            '        print("python", sys.argv[1], file=trace)\n'
            '    raise SystemExit(main())',
        ))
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
        # Public declines exec the Python body with the original argv and stdin.
        # Private probes instead return 125 to their Python caller.
        probe.write_text("""#!/bin/sh
case "$2" in
    gate|gate-batch)
        echo "native $2" >> "$HOME/handover"
        exec python3 "$@" ;;
esac
echo "$2 $3" >> "$HOME/probes"
exit 125
""")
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
        alias = args[0]
        expected = [f"python {alias}"]
        if alias in ("gate", "gate-batch"):
            expected.append(f"native {alias}")
        expected.append(f"python {alias}")
        self.assertEqual(expected, (self.base / "home/handover").read_text().splitlines())
        # Only the quality decision, which has no Python owner, may re-enter.
        probes = self.base / "home/probes"
        calls = probes.read_text().splitlines() if probes.exists() else []
        self.assertIn(calls, ([], ["--completion-probe quality"]), "Python re-entered the native launcher")

    def entries(self):
        ledger = self.run_state.evidence.with_name("gate-evidence.json")
        return json.loads(ledger.read_bytes())["entries"]

    def test_single_gate_records_valid_tests(self):
        self.compare(self.valid_gate, 0)
        self.assertEqual("tests", self.run_state.packet()["checkpoint"]["last_completed"])

    def test_gate_detects_silent_native_reentry(self):
        # Inject a private call from the replayed Python process. Its refusal
        # leaves the gate verdict and files unchanged, so only the spy catches it.
        self.launcher.write_text(self.launcher.read_text().replace(
            '    raise SystemExit(main())',
            '    if os.environ["MORU_LAUNCHER_BACKEND"] == "auto":\n'
            '        import subprocess\n'
            '        subprocess.run([Path(__file__).with_name("moru-hook-native"), __file__,\n'
            '                        "--registry-read-probe", "active"], check=False)\n'
            '    raise SystemExit(main())',
        ))
        with self.assertRaisesRegex(AssertionError, "Python re-entered the native launcher"):
            self.compare(self.valid_gate, 0)
        self.assertIn("--registry-read-probe active", (self.base / "home/probes").read_text().splitlines())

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

    def test_all_lifecycle_entries_restore_scope_and_leave_children_alone(self):
        entry = runpy.run_path(str(ROOT / "scripts/agent-hook.py"))["main"]

        def inspect_scope(parser, args):
            self.assertTrue(NativeProbe.suppressed())
            self.assertFalse(NativeProbe.available())
            self.assertIsNone(NativeProbe.request("--registry-read-probe", "active", {}))
            child = subprocess.check_output(
                [sys.executable, "-c", "import os; print(os.getenv('MORU_LAUNCHER_BACKEND'))"],
                timeout=10,
            )
            self.assertEqual(b"auto", child.strip())
            raise RuntimeError("stop after scope check")

        with patch.dict(os.environ, self.env, clear=True), patch.dict(entry.__globals__, _run_hook=inspect_scope):
            for hook in ("start", "gate", "gate-batch", "verify", "checkpoint", "review", "finish", "cancel", "resume"):
                argv = ["agent-hook.py", hook, "--project", str(self.project)]
                with (self.subTest(hook=hook), patch.object(sys, "argv", argv),
                      self.assertRaisesRegex(RuntimeError, "stop after scope check")):
                    entry()
                self.assertTrue(NativeProbe.available())
            self.assertFalse((self.base / "home/probes").exists())

    def test_only_rules_digest_can_probe_and_an_outer_python_choice_wins(self):
        digest = LifecycleProbe("--completion-probe", "review-rules-digests")
        with patch.dict(os.environ, self.env, clear=True):
            with LifecycleProbe.scope("review"):
                self.assertFalse(LifecycleProbe("--completion-probe", "review-reuse-capture").available())
                self.assertTrue(digest.available())
                self.assertIsNone(digest.request({}))
                self.assertTrue(NativeProbe.suppressed())
            with NativeProbe.python_only(), LifecycleProbe.scope("review"):
                self.assertFalse(digest.available())
                self.assertIsNone(digest.request({}))
            with patch.dict(os.environ, MORU_LAUNCHER_BACKEND="python"), LifecycleProbe.scope("review"):
                self.assertFalse(digest.available())
            with LifecycleProbe.scope("next"):
                self.assertTrue(NativeProbe.available())
            self.assertEqual(["--completion-probe review-rules-digests"], (self.base / "home/probes").read_text().splitlines())

    def test_finish_nudge_does_not_reenter_through_legacy_usage_reader(self):
        transcript = self.base / "home/.claude/projects/demo/old-session.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 210000}}}))
        with patch.dict(os.environ, self.env, clear=True), LifecycleProbe.scope("finish"):
            self.assertTrue(context_nudge({"runtime": "claude", "session_id": "old-session"}, "a" * 32))
        self.assertFalse((self.base / "home/probes").exists())

    def test_verify_owns_receipt_but_project_tests_keep_their_backend(self):
        tests = self.project / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "test_local.py").write_text(
            "import os, sys, unittest\n"
            "class Local(unittest.TestCase):\n"
            "    def test_backend(self):\n"
            "        self.assertEqual('auto', os.environ['MORU_LAUNCHER_BACKEND'])\n"
            "        self.assertEqual(5, len(sys.argv))\n"
        )
        args = SimpleNamespace(project=self.project, test_directory="tests", test_pattern="test_*.py", verify_timeout=10)
        with patch.dict(os.environ, self.env, clear=True), LifecycleProbe.scope("verify"), redirect_stdout(io.StringIO()):
            for selectors in ([], ["test_local.Local.test_backend"]):
                args.test_selector = selectors
                self.assertEqual((0, 1, True), execute_unittest(unittest_command(args), self.project, 10))
            custom = [sys.executable, "-c", "import sys; sys.exit(0 if len(sys.argv) == 2 else 9)"]
            self.assertEqual((0, 0, False), execute_unittest(custom, self.project, 10))
        self.assertFalse((self.base / "home/probes").exists())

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


class VerifyCheckpointObservationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        env = dict(environment(base), MORU_AI_TOOL="claude", CLAUDE_CODE_SESSION_ID="old-session")
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.fixture = RuntimeFixture(str(base))
        self.project = self.fixture.project
        self.packet = self.fixture.evidence.with_name("continuation.json")
        self.ignore = self.project / ".gitignore"
        self.ignore.write_text(".moru/\n")
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True, timeout=10)
        self.main = runpy.run_path(str(ROOT / "scripts/agent-hook.py"))["main"]

    def checkpoint(self, revoke_at=0):
        argv = ["agent-hook.py", "verify", "--project", str(self.project),
                "--rules", str(self.fixture.rules), "--evidence", str(self.fixture.evidence)]
        original = agent_continuation_store._check_ignore
        reads = []

        def observe(project, path):
            reads.append(path)
            if len(reads) == revoke_at:
                self.ignore.write_text("")
            return original(project, path)

        def verify(args):
            self.assertEqual([], reads)
            return 1

        with (patch.object(sys, "argv", argv), patch("agent_verification_hook.verification_hook", verify),
              patch.object(agent_continuation_store, "_check_ignore", observe),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(1, self.main())
        return reads, output.getvalue()

    def test_only_predecessor_and_replacement_share_an_answer(self):
        before = self.packet.read_bytes()
        reads, text = self.checkpoint()
        self.assertEqual([self.packet] * 4, reads)
        self.assertIn("lifecycle recorded", text)
        self.assertNotEqual(before, self.packet.read_bytes())

    def test_revoke_at_either_lock_or_after_directory_open_refuses_write(self):
        before = self.packet.read_bytes()
        for when in (2, 3, 4):
            with self.subTest(when=when):
                self.ignore.write_text(".moru/\n")
                reads, text = self.checkpoint(revoke_at=when)
                self.assertEqual([self.packet] * when, reads)
                self.assertIn("unavailable", text)
                self.assertEqual(before, self.packet.read_bytes())

class HookImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.env = environment(self.base)
        self.entry = str(ROOT / "scripts/agent-hook.py")

    def imports(self, *args):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "importtime", self.entry, *args, "--help"],
            capture_output=True, text=True, cwd=self.base, env=self.env, timeout=20, check=True,
        )
        return {line.rsplit("|", 1)[-1].strip() for line in result.stderr.splitlines()
                if line.startswith("import time:")}

    def test_only_direct_checkpoint_omits_unrelated_handlers(self):
        unrelated = {"agent_work_cards", "agent_global_lessons", "agent_inprocess", "agent_review_hook",
                     "agent_task_affinity", "agent_context_store", "agent_transfer_cancel", "agent_finish_context"}
        unrelated.update({"agent_review_structure", "agent_review_structure_preview", "agent_hook_gate_records",
                          "agent_finish_gate_policy", "agent_finish_check_steps", "agent_gate_reuse"})
        modules = self.imports("checkpoint")
        self.assertFalse(modules & unrelated)
        self.assertIn("agent_hook_continuation", modules)
        for argv in (("start",), ("review",), ("finish",), ("gate",), ("gate-batch",), ("verify",),
                     ("--project", str(self.base), "checkpoint")):
            with self.subTest(argv=argv):
                self.assertFalse(unrelated - self.imports(*argv))

    def test_selected_import_failure_escapes_before_the_argument_error(self):
        program = """
import os,runpy,sys
module = sys.argv.pop(1)
sys.argv.pop(0)
sys.path.insert(0, os.path.dirname(sys.argv[0]))
class Missing:
    def find_spec(self, fullname, *args):
        if fullname == module:
            raise ImportError("missing selected dependency")
sys.meta_path.insert(0, Missing())
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        pairs = (("gate", "agent_review_structure_preview"), ("gate-batch", "agent_finish_gate_policy"),
                 ("checkpoint", "agent_hook_checkpoint"), ("checkpoint", "agent_runtime_session"),
                 ("verify", "agent_gate_reuse"),
                 ("review", "agent_review_hook"), ("finish", "agent_work_cards"))
        for hook, dependency in pairs:
            with self.subTest(hook=hook):
                res = subprocess.run(
                    [sys.executable, "-B", "-c", program, dependency, self.entry, hook, "--invalid-option"],
                    capture_output=True, text=True, cwd=self.base, env=self.env, timeout=20,
                )
                self.assertNotEqual(0, res.returncode)
                self.assertIn("ImportError: missing selected dependency", res.stderr)
                self.assertEqual("", res.stdout)
                self.assertFalse((self.base / ".moru").exists())
