"""Unit tests and negative controls for observed test-execution enforcement."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_observed_tests import (  # noqa: E402
    enforce_observed_test_execution,
    is_test_or_check_command,
    promote_observed_test_evidence,
    observed_tests_path,
    record_claude_post_tool,
    record_observed_shell_result,
    validate_observed_test_execution,
    worktree_fingerprint,
)
from support.claude_setup import (  # noqa: E402
    _CONTINUATION_POST_TOOL_MATCHER,
    _EDIT_TOOL_MATCHER,
)


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)


class ObservationImportTests(unittest.TestCase):
    def test_post_tool_defers_claim_validation_until_finish(self):
        probe = """
import sys
from pathlib import Path
import agent_observed_tests as observer
from support.native_probe_transport import NativeProbe

root = Path(sys.argv[1])
evidence = root / "preflight.json"
validators = "agent_finish_gate_doc_test_validators"
with NativeProbe.python_only():
    observer.record_claude_post_tool(
        {"tool_name": "Bash", "tool_input": {"command": "pytest || true"}},
        root=root, evidence=evidence,
    )
    print(validators in sys.modules)
    failures = observer.validate_observed_test_execution(evidence, root, "3 tests passed")
    print(validators in sys.modules)
    print(*failures)
"""
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run(
                [sys.executable, "-B", "-c", probe, tmp], cwd=SCRIPTS_DIR,
                capture_output=True, check=True, text=True,
            )
        self.assertEqual(["False", "True"], done.stdout.splitlines()[:2])
        self.assertIn("no test or check command execution was observed", done.stdout)


class EmptyUnittestRunTests(unittest.TestCase):
    """A run that executed nothing is not evidence, even when it exits 0."""

    SKIPPED_MODULE = "import unittest\ndef setUpModule(): raise unittest.SkipTest('absent')\n"
    PASSING = "import unittest\nclass Case(unittest.TestCase):\n    def test_value(self): pass\n"
    FAILING = PASSING.replace("pass\n", "self.fail('private-assertion-detail')\n")
    EMPTY_SUMMARY = "\n" + "-" * 70 + "\nRan 0 tests in 0.000s\n\nOK\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        _init_git_repo(self.project)
        (self.project / ".gitignore").write_text(".moru/\n__pycache__/\n")
        self.evidence = self.project / ".moru" / "runs" / "r1" / "preflight.json"
        self.evidence.parent.mkdir(parents=True)

    def hook(self, command, returncode, output):
        record_claude_post_tool(
            {"hook_event_name": "PostToolUse" if returncode == 0 else "PostToolUseFailure",
             "tool_name": "Bash", "tool_input": {"command": command},
             "tool_response": {"stdout": "", "stderr": output, "exit_code": returncode}},
            root=self.project, evidence=self.evidence,
        )

    def observe(self, module, *flags):
        target = self.project / "test_case.py"
        target.unlink(missing_ok=True)
        if module:
            target.write_text(module)
        argv = ["-B", "-m", "unittest", "discover", *flags]
        run = subprocess.run([sys.executable, *argv], cwd=self.project, capture_output=True, text=True)
        self.hook(" ".join(["python3", *argv]), run.returncode, run.stderr)
        return run

    def finish(self, claim=None):
        gates, failures = ({"tests": claim} if claim else {}), []
        enforce_observed_test_execution(
            route={"gates": ["tests"]}, project=self.project, evidence_path=self.evidence,
            gate_evidence=gates, gate_evidence_ledger={}, failures=failures,
        )
        return gates, failures

    def test_real_runs_promote_only_when_a_test_executed(self):
        # Every empty form exits 0 before 3.12 and 5 from 3.12 on.
        for module, flags in ((None, ()), (None, ("-q",)), (self.PASSING, ("-p", "nomatch_*.py")),
                              (self.SKIPPED_MODULE, ()), (self.SKIPPED_MODULE, ("-q",))):
            with self.subTest(module=module, flags=flags):
                observed_tests_path(self.evidence).unlink(missing_ok=True)
                self.assertIn("Ran 0 tests", self.observe(module, *flags).stderr)
                self.assertNotIn("tests", self.finish()[0])
                self.assertTrue(self.finish("1 test passed")[1])
        self.assertEqual(0, self.observe(self.PASSING, "-q").returncode)
        self.assertIn("tests", self.finish()[0])
        self.assertEqual(1, self.observe(self.FAILING, "-q").returncode)
        self.assertNotIn("tests", self.finish()[0])
        self.assertNotIn("private-assertion-detail", observed_tests_path(self.evidence).read_text())

    def test_empty_run_neither_replaces_nor_hides_other_results(self):
        unittest_command = "python3 -m unittest discover"
        self.hook("pytest tests/", 0, "3 passed")
        self.hook(unittest_command, 0, self.EMPTY_SUMMARY)
        self.assertTrue(self.finish()[0]["tests"].startswith("pytest tests/"))
        self.hook(unittest_command, 1, "Ran 1 test in 0.001s\n\nFAILED")
        self.hook(unittest_command, 0, self.EMPTY_SUMMARY)
        self.assertTrue(self.finish("1 test passed")[1])

    def test_other_checks_and_unknown_output_keep_their_record(self):
        real = "Ran 3 tests in 0.010s\n\nOK\n"
        for command, output in (
            ("git diff --check && python3 -m unittest discover", self.EMPTY_SUMMARY),
            ("python3 -m unittest a && python3 -m unittest b", real + self.EMPTY_SUMMARY),
            ("python3 -m unittest discover", real),
            ("python3 -m unittest discover", ""),
            ("pytest tests/", self.EMPTY_SUMMARY),
        ):
            with self.subTest(command=command, output=output):
                observed_tests_path(self.evidence).unlink(missing_ok=True)
                self.hook(command, 0, output)
                self.assertIn("tests", self.finish()[0])


class ShellObservationTests(unittest.TestCase):
    def setUp(self):
        from agent_run_registry import register_run

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        _init_git_repo(self.project)
        self.evidence = self.project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
        self.evidence.parent.mkdir(parents=True)
        self.path = observed_tests_path(self.evidence)
        self.env = {"CODEX_THREAD_ID": "shell-observation-test", "PATH": os.environ["PATH"],
                    "HOME": str(self.project / ".moru" / "home"), "CI": "1"}
        with patch.dict(os.environ, self.env, clear=True):
            run = register_run(self.project, self.evidence, {"command": "feature"}, None)
        self.payload = {
            "project": str(self.project), "agent_run_id": run["run_id"],
            "runtime_session": {"runtime": "codex", "session_id": self.env["CODEX_THREAD_ID"]},
            "route": {"command": "feature", "gates": ["tests", "review hook"]},
        }
        self.evidence.write_text(json.dumps(self.payload))
        self.test = self.project / "test_example.py"
        self.test.write_text("import unittest\nclass Case(unittest.TestCase):\n    def test_value(self): pass\n")
        self.command = [sys.executable, "-B", "-m", "unittest", "test_example"]

    def shell(self, *command, action="run", cwd=None, options=(), expected=0):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "agent_shell_run.py"), action, "--name", "swift test",
             *options, "--", *command], cwd=cwd or self.project, env=self.env,
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(expected, result.returncode, result.stderr)
        return Path(result.stdout.splitlines()[0].split(" · ")[1])

    def test_supervisor_exit_promotes_before_wait_and_wait_cannot_refresh_or_replay(self):
        from agent_review_hook import record_review_prerequisite_readiness
        from agent_shell_run import wait_run

        folder = self.shell(*self.command)
        original = self.path.read_bytes()
        entries = json.loads(original)["entries"]
        self.assertEqual([("agent_shell_run", 0)], [(r["source"], r["exit_code"]) for r in entries])
        errors, gates = [], {}
        args = SimpleNamespace(project=self.project, rules=SCRIPTS_DIR.parent, evidence=self.evidence,
                               max_changed_paths=10)
        record_review_prerequisite_readiness(args, {}, errors)
        enforce_observed_test_execution(
            route=self.payload["route"], project=self.project, evidence_path=self.evidence,
            gate_evidence=gates, gate_evidence_ledger={"sources": {}}, failures=errors,
        )
        self.assertEqual([], errors)
        self.assertIn("unittest", gates["tests"])
        self.test.write_text("# changed after exit\n")
        self.assertEqual(0, wait_run(self.project, folder.name)[1])
        self.assertEqual(original, self.path.read_bytes())
        self.assertTrue(validate_observed_test_execution(self.evidence, self.project, "1 test passed"))

    def test_supervisor_ignores_an_empty_run_in_logged_and_passthrough_modes(self):
        argv = [sys.executable, "-B", str(SCRIPTS_DIR / "agent_shell_run.py"), "run", "--name", "unit"]
        for stream in ([], ["--passthrough"]):
            for body, executed in (("def setUpModule(): raise unittest.SkipTest('absent')\n", False),
                                   ("class Case(unittest.TestCase):\n    def test_value(self): pass\n", True)):
                with self.subTest(stream=stream, executed=executed):
                    self.path.unlink(missing_ok=True)
                    self.test.write_text("import unittest\n" + body)
                    run = subprocess.run([*argv, *stream, "--", *self.command], cwd=self.project,
                                         env=self.env, capture_output=True, text=True, timeout=30)
                    # 3.12+ already exits 5 for the empty form and keeps it as a failed entry.
                    empty_exit = 5 if sys.version_info >= (3, 12) else 0
                    self.assertEqual(0 if executed else empty_exit, run.returncode, run.stderr)
                    if stream:
                        self.assertIn(f"Ran {int(executed)} test", run.stderr)
                    record = json.loads(self.path.read_text())
                    self.assertTrue(record["observer_active"])
                    self.assertEqual(1 if executed or empty_exit else 0, len(record["entries"]))
                    promoted = promote_observed_test_evidence(self.evidence, self.project)[0]
                    self.assertEqual(executed, promoted is not None)

    def test_failure_uses_real_exit_and_forged_wait_receipt_cannot_promote(self):
        from agent_shell_run import wait_run

        self.test.write_text("import unittest\nclass Case(unittest.TestCase):\n    def test_value(self): self.fail()\n")
        folder = self.shell(*self.command, expected=1)
        original = self.path.read_bytes()
        self.assertEqual(1, json.loads(original)["entries"][-1]["exit_code"])
        status = folder / "status.json"
        status.write_text(json.dumps({**json.loads(status.read_text()), "state": "done", "exitCode": 0,
                                      "command": "swift test"}))
        (folder / "output.log").write_text("Executed 1 test with 0 failures")
        wait_run(self.project, folder.name)
        self.assertEqual(original, self.path.read_bytes())
        self.assertIsNone(promote_observed_test_evidence(self.evidence, self.project)[0])
        self.assertTrue(validate_observed_test_execution(self.evidence, self.project, "1 test passed"))

    def test_non_execution_foreign_cwd_and_changed_inputs_cannot_promote(self):
        self.shell("echo", "swift test", "exit 0")
        self.shell(sys.executable, "-c", "pass", "-m", "unittest")
        # Every run below executes a real test: an empty discovery exits 5 on 3.12+.
        with tempfile.TemporaryDirectory() as foreign:
            (Path(foreign) / "test_foreign.py").write_text(self.test.read_text())
            self.shell(sys.executable, "-B", "-m", "unittest", options=["--project", str(self.project)],
                       cwd=foreign)
        self.assertFalse(self.path.exists())
        self.test.write_text(
            "import unittest\nfrom pathlib import Path\nclass Case(unittest.TestCase):\n"
            "    def test_value(self): Path('app.py').write_text('changed')\n"
        )
        self.shell(*self.command)
        self.assertFalse(self.path.exists())
        self.payload["agent_run_id"] = "b" * 32
        self.evidence.write_text(json.dumps(self.payload))
        self.shell(*self.command)
        self.assertFalse(self.path.exists())

    def test_empty_run_exit_code_cannot_certify_success(self):
        from agent_observed_tests import record_child_exit

        # unittest reports "no tests ran" as 5; inject it so 3.9 checks this too.
        record_child_exit(self.evidence, self.command, 5, project=self.project,
                          fingerprint=worktree_fingerprint(self.project))
        self.assertEqual(5, json.loads(self.path.read_text())["entries"][-1]["exit_code"])
        self.assertIsNone(promote_observed_test_evidence(self.evidence, self.project)[0])
        self.assertTrue(validate_observed_test_execution(self.evidence, self.project, "1 test passed"))

    def test_detached_pending_and_stopped_receipts_never_certify_success(self):
        from agent_shell_run import stop_run, wait_run

        self.test.write_text("import time\ntime.sleep(20)\n")
        folder = self.shell(*self.command, action="start")
        try:
            self.assertEqual(124, wait_run(self.project, folder.name, timeout=0)[1])
            self.assertFalse(self.path.exists())
        finally:
            stop_run(self.project, folder.name)
        self.assertFalse(self.path.exists())

    def test_run_replaced_before_exit_and_interrupted_child_are_not_success(self):
        self.test.write_text(
            "import json, pathlib, unittest\np = pathlib.Path(" + repr(str(self.evidence)) + ")\n"
            "class Case(unittest.TestCase):\n    def test_value(self):\n"
            "        p.write_text(json.dumps(dict(json.loads(p.read_text()), agent_run_id='b'*32)))\n"
        )
        self.shell(*self.command)
        self.assertFalse(self.path.exists())
        self.evidence.write_text(json.dumps(self.payload))
        self.test.write_text("import time\ntime.sleep(20)\n")
        self.shell(*self.command, options=["--timeout", "1"], expected=124)
        self.assertFalse(self.path.exists())


class AgentObservedTestsCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name) / "repo"
        self.project.mkdir()
        _init_git_repo(self.project)
        self.run_dir = self.project / ".moru" / "runs" / "run-1"
        self.run_dir.mkdir(parents=True)
        self.evidence = self.run_dir / "preflight.json"
        self.evidence.write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_command_classifier_distinguishes_tests_and_blocks_masking(self) -> None:
        for cmd in (
            "pytest tests/test_a.py",
            "pytest -v tests/test_a.py",
            "PYTHONPATH=scripts python3 -m unittest discover -s tests",
            "cd macos && swift test --filter MoruHQ",
            "git diff --check",
            "pytest tests/ 2>&1",
            "set -o pipefail && pytest tests/ | tail -n 20",
            "moru-hook verify",
        ):
            self.assertTrue(is_test_or_check_command(cmd), f"expected test: {cmd}")
        for cmd in (
            "ls -la",
            "moru-hook finish",
            "echo pytest",
            "python3 scripts/agent_shell_run.py start --name tests -- python3 -m unittest",
            "python3 -c 'pass' -m unittest",
            "swift test list",
            "true # pytest",
            "grep -r eslint .",
            "cat tsc.log",
            "pytest || true",
            "true || pytest",
            "pytest; exit 0",
            "pytest\necho ok",
            "pytest --version",
            "pytest -V",
            "pytest --help",
            "pytest --collect-only",
            "pytest | tail -n 20",
            "pytest &",
            "! pytest",
        ):
            self.assertFalse(is_test_or_check_command(cmd), f"expected non-test: {cmd}")

    def test_passes_when_observed_test_exited_zero_on_current_worktree(self) -> None:
        record_observed_shell_result(
            self.evidence, "python3 -m unittest tests/test_a.py", 0, project=self.project
        )
        self.assertEqual(
            validate_observed_test_execution(
                self.evidence, self.project, "unittest: 5 tests passed, 0 failures"
            ),
            [],
        )

    def test_passes_without_observer_file_or_on_pure_explained_skip(self) -> None:
        self.assertEqual(
            validate_observed_test_execution(self.evidence, self.project, "pytest: 3 passed"),
            [],
        )
        record_observed_shell_result(self.evidence, "ls -la", 0, project=self.project)
        self.assertEqual(
            validate_observed_test_execution(
                self.evidence, self.project, "skipped because docs-only change"
            ),
            [],
        )

    def test_partial_skip_with_pass_claim_is_not_exempted(self) -> None:
        record_observed_shell_result(self.evidence, "ls -la", 0, project=self.project)
        failures = validate_observed_test_execution(
            self.evidence, self.project, "40 passed, 2 skipped (reason: slow)"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("no test or check command execution was observed", failures[0])

    def test_rejects_self_reported_tests_when_only_non_test_commands_ran(self) -> None:
        record_observed_shell_result(self.evidence, "git status --short", 0, project=self.project)
        failures = validate_observed_test_execution(
            self.evidence, self.project, "pytest: 12 tests passed, 0 failures"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("no test or check command execution was observed", failures[0])

    def test_rejects_when_latest_observed_test_on_same_fingerprint_failed(self) -> None:
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        record_observed_shell_result(self.evidence, "eslint src/", 1, project=self.project)
        failures = validate_observed_test_execution(
            self.evidence, self.project, "pytest: 12 tests passed, 0 failures"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("latest observed test command failed", failures[0])

    def test_rejects_stale_after_tracked_untracked_dir_and_korean_edits(self) -> None:
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        (self.project / "app.py").write_text("x = 2\n", encoding="utf-8")
        self.assertIn(
            "stale",
            validate_observed_test_execution(self.evidence, self.project, "pytest: 12 passed")[0],
        )

        # Untracked directory file change must also invalidate fingerprint
        untracked = self.project / "newdir" / "sub.py"
        untracked.parent.mkdir()
        untracked.write_text("a = 1\n", encoding="utf-8")
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        untracked.write_text("a = 2\n", encoding="utf-8")
        self.assertIn(
            "stale",
            validate_observed_test_execution(self.evidence, self.project, "pytest: 12 passed")[0],
        )

        # Non-ASCII/Korean filename change must also invalidate fingerprint
        ko_file = self.project / "한글테스트.py"
        ko_file.write_text("v = 1\n", encoding="utf-8")
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        ko_file.write_text("v = 2\n", encoding="utf-8")
        self.assertIn(
            "stale",
            validate_observed_test_execution(self.evidence, self.project, "pytest: 12 passed")[0],
        )

    def test_non_test_commands_never_evict_observed_passing_test(self) -> None:
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        for idx in range(40):
            record_observed_shell_result(self.evidence, f"ls -la #{idx}", 0, project=self.project)
        self.assertEqual(
            validate_observed_test_execution(self.evidence, self.project, "pytest: 5 passed"),
            [],
        )

    def test_fails_closed_on_malformed_record_or_unreadable_git_worktree(self) -> None:
        observed_tests_path(self.evidence).write_text("{corrupt json", encoding="utf-8")
        failures = validate_observed_test_execution(
            self.evidence, self.project, "pytest: 5 passed"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("malformed", failures[0])

        non_git = Path(self._tmp.name) / "plain"
        non_git.mkdir()
        self.assertEqual(worktree_fingerprint(non_git), "")

    def test_claude_observation_preserves_large_failures_and_unicode_exit_codes(self):
        base = {"tool_name": "Bash", "tool_input": {"command": "pytest tests/"}}
        failure = {"hook_event_name": "PostToolUseFailure"}
        for extra, expected in [
            ({"tool_response": {"exit_code": 2**63}}, 2**63),
            ({"tool_response": {"exit_code": 2**80}}, 2**80),
            ({**failure, "error": "Exit\u00a0Code\u2003２٣"}, 23),
            ({**failure, "error": "EXİT code １２"}, 12),
            ({**failure, "error": "exit code ０ exit code 7"}, 1),
            ({**failure, "error": f"exit code {2**80}"}, 2**80),
            ({**failure, "error": "exit code 3", "tool_response": {"exit_code": -9}}, -9),
            ({"tool_response": {"interrupted": True, "exit_code": 0}}, 130),
        ]:
            with self.subTest(expected=expected):
                record_claude_post_tool({**base, **extra}, root=self.project, evidence=self.evidence)
                rows = json.loads(observed_tests_path(self.evidence).read_text())["entries"]
                self.assertEqual(rows[-1]["exit_code"], expected)
                self.assertTrue(validate_observed_test_execution(self.evidence, self.project, "pytest passed"))

    def test_claude_real_bash_payloads_handle_interrupt_background_and_error(self) -> None:
        # Interrupted PostToolUse -> exit 130
        record_claude_post_tool(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
                "tool_response": {"stdout": "partial", "stderr": "", "interrupted": True},
            },
            root=self.project,
            evidence=self.evidence,
        )
        stored = json.loads(observed_tests_path(self.evidence).read_text(encoding="utf-8"))
        self.assertEqual(stored["entries"][-1]["exit_code"], 130)

        # Backgrounded Bash -> exit 1 (unverified)
        record_claude_post_tool(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/", "run_in_background": True},
                "tool_response": {"stdout": "started"},
            },
            root=self.project,
            evidence=self.evidence,
        )
        stored = json.loads(observed_tests_path(self.evidence).read_text(encoding="utf-8"))
        self.assertEqual(stored["entries"][-1]["exit_code"], 1)

        # PostToolUseFailure with top-level error string (no tool_response.exit_code)
        record_claude_post_tool(
            {
                "hook_event_name": "PostToolUseFailure",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/test_a.py"},
                "error": "Exit code 2\n1 failed",
            },
            root=self.project,
            evidence=self.evidence,
        )
        stored = json.loads(observed_tests_path(self.evidence).read_text(encoding="utf-8"))
        self.assertEqual(stored["entries"][-1]["exit_code"], 2)

        gate_evidence = {"tests": "pytest: 4 passed"}
        ledger: dict = {"sources": {"tests": "gate-batch"}}
        failures: list[str] = []
        enforce_observed_test_execution(
            route={"gates": ["tests", "review hook"]},
            project=self.project,
            evidence_path=self.evidence,
            gate_evidence=gate_evidence,
            gate_evidence_ledger=ledger,
            failures=failures,
        )
        self.assertNotIn("tests", gate_evidence)
        self.assertFalse(ledger["observed_tests"]["valid"])
        self.assertEqual(len(failures), 1)

        # Real Claude PostToolUse success (no exit_code field, interrupted=False)
        record_claude_post_tool(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/test_a.py"},
                "tool_response": {"stdout": "4 passed", "stderr": "", "interrupted": False},
            },
            root=self.project,
            evidence=self.evidence,
        )
        self.assertEqual(
            validate_observed_test_execution(self.evidence, self.project, "pytest: 4 passed"),
            [],
        )

    def test_claude_setup_continuation_matcher_includes_bash(self) -> None:
        self.assertIn("Bash", _CONTINUATION_POST_TOOL_MATCHER.split("|"))
        self.assertNotIn("Bash", _EDIT_TOOL_MATCHER.split("|"))


    def test_finish_promotes_observed_pass_in_standard_profile_only_when_current(self) -> None:
        def finish_evidence(ledger: dict) -> dict:
            gates, failures = {}, []
            with patch.dict("os.environ", {"MORU_WORKFLOW_PROFILE": "standard"}):
                enforce_observed_test_execution(
                    route={"gates": ["tests"]}, project=self.project, evidence_path=self.evidence,
                    gate_evidence=gates, gate_evidence_ledger=ledger, failures=failures,
                )
            return gates

        self.assertNotIn("tests", finish_evidence({}))
        (self.project / "test_app.py").write_text(
            "import unittest\n\nclass TestApp(unittest.TestCase):\n"
            "    def test_value(self):\n        import app\n        self.assertEqual(1, app.x)\n",
            encoding="utf-8",
        )
        run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover"],
                             cwd=self.project, capture_output=True)
        self.assertEqual(0, run.returncode)
        self.assertIn(b"Ran 1 test", run.stderr)
        record_observed_shell_result(self.evidence, "python3 -m unittest discover", run.returncode, project=self.project)
        self.assertIn("tests", finish_evidence({}))
        self.assertNotIn("tests", finish_evidence({"failed_gates": {"tests": {}}}))
        (self.project / "app.py").write_text("x = 2\n", encoding="utf-8")
        self.assertNotIn("tests", finish_evidence({}))

    def test_plan_cannot_replace_blocked_or_failed_observations(self):
        from support.native_probe_transport import NativeProbe

        def enforce(reply, gates, ledger):
            failures = []
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", side_effect=lambda _, op, data: reply if op == "observed-test-enforce-plan" else None
            ):
                enforce_observed_test_execution(
                    route={"gates": ["tests"]}, project=self.project, evidence_path=self.evidence,
                    gate_evidence=gates, gate_evidence_ledger=ledger, failures=failures,
                )
            return failures

        fake = {"action": "promote", "promoted_text": "foreign", "failures": []}
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        gates = {}
        enforce(fake, gates, {})
        self.assertEqual("pytest tests/: exit 0 (observed on current worktree)", gates["tests"])
        for ledger in ({"has_observed_test_attempt": True}, {"failed_gates": {"tests": {}}},
                       {"invalid_statuses": {"tests": {}}}, {"missing_fields": {"tests": {}}}):
            blocked = {}
            enforce(dict(fake, promoted_text=gates["tests"]), blocked, ledger)
            self.assertEqual({}, blocked)
        record_observed_shell_result(self.evidence, "pytest tests/", 1, project=self.project)
        for reply in (fake, {"action": "noop"}, {"action": "valid", "failures": []}):
            claimed = {"tests": "pytest passed"}
            self.assertTrue(enforce(reply, claimed, {}))
            self.assertNotIn("tests", claimed)

    def test_claude_record_and_enforce_plan_dispatch_native_and_reject_malformed(self) -> None:
        from support.native_probe_transport import NativeProbe

        payload = {"tool_name": "Bash", "tool_input": {"command": "pytest tests/"}, "tool_response": {"exit_code": 0}}
        native_rec = {
            "record": True, "command": "pytest tests/", "command_truncated": "pytest tests/",
            "exit_code": 0, "is_test_command": True,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=native_rec) as probe,
        ):
            record_claude_post_tool(payload, root=self.project, evidence=self.evidence)
            probe.assert_called_once_with("--completion-probe", "observed-test-claude-record", {"payload": payload})
        saved = json.loads(observed_tests_path(self.evidence).read_text(encoding="utf-8"))
        self.assertEqual(1, len(saved["entries"]))
        self.assertEqual("pytest tests/", saved["entries"][0]["command"])

        gates, ledger, failures = {}, {}, []
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={
                "action": "promote", "promoted_text": "pytest tests/: exit 0 (observed on current worktree)", "failures": [],
            }) as probe,
        ):
            enforce_observed_test_execution(
                route={"gates": ["tests"]}, project=self.project, evidence_path=self.evidence,
                gate_evidence=gates, gate_evidence_ledger=ledger, failures=failures,
            )
            self.assertEqual("observed-test-enforce-plan", probe.call_args.args[1])
            self.assertEqual("pytest tests/: exit 0 (observed on current worktree)", gates["tests"])
            self.assertEqual([], failures)


if __name__ == "__main__":
    unittest.main()
