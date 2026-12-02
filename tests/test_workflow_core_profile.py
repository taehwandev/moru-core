"""Unit tests and negative controls for Core/Optional profile separation and zero-ceremony tests."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_observed_tests import (  # noqa: E402
    enforce_observed_test_execution,
    observed_tests_path,
    promote_observed_test_evidence,
    record_observed_shell_result,
)
from workflow_core_profile import (  # noqa: E402
    ADVANCED_LAYERS,
    CORE_TIERS,
    OPTIONAL_LAYERS,
    active_workflow_profile,
    core_automatic_gates,
    core_tier_for_command,
    format_compact_verdict,
    is_compact_output,
    is_core_profile,
    next_action_for_finish_failure,
)
from workflow_gate_policy import (  # noqa: E402
    RETROSPECTIVE_CHECK_GATE,
    automatic_gates,
)


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)


class WorkflowCoreProfileTests(unittest.TestCase):
    def test_profile_selection_and_layer_inventory(self) -> None:
        self.assertEqual(active_workflow_profile({}), "standard")
        self.assertEqual(active_workflow_profile({"MORU_WORKFLOW_PROFILE": "core"}), "core")
        self.assertEqual(active_workflow_profile({"MORU_WORKFLOW_PROFILE": "ADVANCED"}), "advanced")
        self.assertEqual(active_workflow_profile({"MORU_WORKFLOW_PROFILE": "unknown"}), "standard")
        self.assertTrue(is_core_profile({"MORU_WORKFLOW_PROFILE": "core"}))
        self.assertFalse(is_core_profile({}))
        self.assertTrue(is_compact_output({"MORU_WORKFLOW_PROFILE": "core"}))
        self.assertTrue(is_compact_output({"MORU_COMPACT_HOOKS": "1"}))
        self.assertFalse(is_compact_output({}))
        self.assertEqual(CORE_TIERS, ("lookup", "change", "publish"))
        self.assertIn("learning", ADVANCED_LAYERS)
        self.assertIn("profiles", OPTIONAL_LAYERS)

    def test_core_profile_collapses_routes_into_three_tiers_without_ceremony(self) -> None:
        for cmd in ("analysis", "triage", "review", "docs-review", "ambiguity"):
            self.assertEqual(core_tier_for_command(cmd), "lookup")
            self.assertEqual(core_automatic_gates(cmd), [])
        for cmd in ("commit", "git_commit", "release", "ship"):
            self.assertEqual(core_tier_for_command(cmd), "publish")
            self.assertEqual(core_automatic_gates(cmd), [])
        for cmd in ("small-change", "bugfix", "feature", "build", "refactor", "code-simplify", "docs", "test"):
            self.assertEqual(core_tier_for_command(cmd), "change")
            self.assertEqual(core_automatic_gates(cmd), ["tests"])

        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "core"}, clear=False):
            self.assertEqual(automatic_gates("analysis"), [])
            self.assertEqual(automatic_gates("feature"), ["tests"])
            self.assertNotIn(RETROSPECTIVE_CHECK_GATE, automatic_gates("small-change"))
            self.assertEqual(automatic_gates("commit"), [])

        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False):
            self.assertIn(RETROSPECTIVE_CHECK_GATE, automatic_gates("small-change"))
            self.assertIn(RETROSPECTIVE_CHECK_GATE, automatic_gates("feature"))

    def test_compact_verdict_and_deterministic_next_action(self) -> None:
        passed = format_compact_verdict("pass", "DONE")
        self.assertEqual(passed.splitlines(), ["STATUS: PASS", "NEXT: DONE"])
        blocked = format_compact_verdict("BLOCK", "Run pytest", detail="exit 1")
        self.assertEqual(blocked.splitlines(), ["STATUS: BLOCK", "NEXT: Run pytest", "DETAIL: exit 1"])
        self.assertIn("test command", next_action_for_finish_failure(["tests"], []))
        self.assertIn("moru-hook review", next_action_for_finish_failure(["review hook"], []))
        self.assertIn("--retrospective-record", next_action_for_finish_failure(["retrospective check"], []))

    def test_core_checklist_template_meets_small_model_size_budget(self) -> None:
        checklist = REPO_ROOT / "templates" / "core-agents-checklist.md"
        self.assertTrue(checklist.is_file())
        text = checklist.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.splitlines()), 30)
        self.assertLessEqual(len(text.encode("utf-8")), 1800)
        for token in ("lookup", "change", "publish", "STATUS: BLOCK", "NEXT:"):
            self.assertIn(token, text)


class ObservedTestAutoPromotionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name) / "repo"
        self.project.mkdir()
        _init_git_repo(self.project)
        self.run_dir = self.project / ".moru" / "runs" / "run-core-1"
        self.run_dir.mkdir(parents=True)
        self.evidence = self.run_dir / "preflight.json"
        self.evidence.write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fresh_observed_pass_auto_promotes_without_manual_gate_batch(self) -> None:
        record_observed_shell_result(
            self.evidence, "python3 -m unittest tests/test_a.py", 0, project=self.project
        )
        gate_evidence: dict[str, str] = {}
        ledger: dict = {"sources": {}}
        failures: list[str] = []
        enforce_observed_test_execution(
            route={"gates": ["tests", "review hook"]},
            project=self.project,
            evidence_path=self.evidence,
            gate_evidence=gate_evidence,
            gate_evidence_ledger=ledger,
            failures=failures,
        )
        self.assertEqual(failures, [])
        self.assertIn("tests", gate_evidence)
        self.assertIn("exit 0", gate_evidence["tests"])
        self.assertEqual(ledger["sources"]["tests"], "observed")
        self.assertTrue(ledger["observed_tests"]["promoted"])

    def test_failed_stale_non_test_and_corrupt_records_never_auto_promote(self) -> None:
        # Non-test command only -> no promotion
        record_observed_shell_result(self.evidence, "ls -la", 0, project=self.project)
        self.assertEqual(promote_observed_test_evidence(self.evidence, self.project), (None, []))

        # Failed test -> no promotion
        record_observed_shell_result(self.evidence, "pytest tests/", 1, project=self.project)
        self.assertEqual(promote_observed_test_evidence(self.evidence, self.project), (None, []))

        # Passing test followed by failing test on same fingerprint -> no promotion
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        record_observed_shell_result(self.evidence, "eslint src/", 1, project=self.project)
        self.assertEqual(promote_observed_test_evidence(self.evidence, self.project), (None, []))

        # Stale passing test after edit -> no promotion
        record_observed_shell_result(self.evidence, "pytest tests/", 0, project=self.project)
        (self.project / "app.py").write_text("x = 2\n", encoding="utf-8")
        self.assertEqual(promote_observed_test_evidence(self.evidence, self.project), (None, []))

        # Corrupted observed-tests.json -> fail closed, no promotion
        observed_tests_path(self.evidence).write_text("{corrupt", encoding="utf-8")
        promoted, errs = promote_observed_test_evidence(self.evidence, self.project)
        self.assertIsNone(promoted)
        self.assertEqual(len(errs), 1)
        self.assertIn("malformed", errs[0])


if __name__ == "__main__":
    unittest.main()
