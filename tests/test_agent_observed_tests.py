"""Unit tests and negative controls for observed test-execution enforcement."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_observed_tests import (  # noqa: E402
    enforce_observed_test_execution,
    is_test_or_check_command,
    observed_tests_path,
    record_claude_post_tool,
    record_observed_shell_result,
    validate_observed_test_execution,
)


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)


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

    def test_command_classifier_distinguishes_tests_from_wrappers(self) -> None:
        self.assertTrue(is_test_or_check_command("pytest tests/test_a.py"))
        self.assertTrue(is_test_or_check_command("python3 -m unittest discover -s tests"))
        self.assertTrue(is_test_or_check_command("cd macos && swift test --filter MoruHQ"))
        self.assertTrue(is_test_or_check_command("git diff --check"))
        self.assertFalse(is_test_or_check_command("ls -la"))
        self.assertFalse(is_test_or_check_command("moru-hook finish"))

    def test_passes_when_observed_test_exited_zero_on_current_worktree(self) -> None:
        record_observed_shell_result(
            self.evidence, "python3 -m unittest tests/test_a.py", 0, project=self.project
        )
        failures = validate_observed_test_execution(
            self.evidence, self.project, "unittest: 5 tests passed, 0 failures"
        )
        self.assertEqual(failures, [])

    def test_passes_without_observer_file_or_on_explained_skip(self) -> None:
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

    def test_rejects_self_reported_tests_when_only_non_test_commands_ran(self) -> None:
        record_observed_shell_result(self.evidence, "git status --short", 0, project=self.project)
        failures = validate_observed_test_execution(
            self.evidence, self.project, "pytest: 12 tests passed, 0 failures"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("no test or check command execution was observed", failures[0])

    def test_rejects_self_reported_pass_when_observed_tests_failed(self) -> None:
        record_observed_shell_result(self.evidence, "pytest tests/", 1, project=self.project)
        failures = validate_observed_test_execution(
            self.evidence, self.project, "pytest: 12 tests passed, 0 failures"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("every observed test command failed", failures[0])

    def test_rejects_stale_observed_test_after_subsequent_file_edit(self) -> None:
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        (self.project / "app.py").write_text("x = 2\n", encoding="utf-8")
        failures = validate_observed_test_execution(
            self.evidence, self.project, "pytest: 12 tests passed, 0 failures"
        )
        self.assertEqual(len(failures), 1)
        self.assertIn("stale", failures[0])

    def test_claude_post_tool_records_pass_and_failure_and_enforce_pops_gate(self) -> None:
        record_claude_post_tool(
            {
                "hook_event_name": "PostToolUseFailure",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/test_a.py"},
                "tool_response": {"exit_code": 2},
            },
            root=self.project,
            evidence=self.evidence,
        )
        stored = json.loads(observed_tests_path(self.evidence).read_text(encoding="utf-8"))
        self.assertEqual(stored["entries"][-1]["exit_code"], 2)
        self.assertTrue(stored["entries"][-1]["is_test_command"])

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


if __name__ == "__main__":
    unittest.main()
