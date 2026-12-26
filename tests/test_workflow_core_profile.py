"""Unit tests and negative controls for Core/Optional profile separation and zero-ceremony tests."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_hook_runtime import print_status  # noqa: E402
from agent_observed_tests import (  # noqa: E402
    enforce_observed_test_execution,
    observed_tests_path,
    promote_observed_test_evidence,
    record_observed_shell_result,
)
from agent_review_hook import (  # noqa: E402
    record_review_input_evidence,
    record_review_prerequisite_readiness,
)
from workflow_core_profile import (  # noqa: E402
    ADVANCED_LAYERS,
    CORE_TIERS,
    OPTIONAL_LAYERS,
    active_workflow_profile,
    compact_hook_lines,
    compact_pretool_reason,
    core_automatic_gates,
    core_tier_for_command,
    detect_project_workflow_profile,
    format_compact_verdict,
    is_compact_output,
    is_core_profile,
    next_action_for_finish_failure,
)
from workflow_gate_policy import (  # noqa: E402
    RETROSPECTIVE_CHECK_GATE,
    automatic_gates,
)
from workflow_route import route_gates  # noqa: E402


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
        for cmd in ("analysis", "triage", "review", "docs-review"):
            self.assertEqual(core_tier_for_command(cmd), "lookup")
            self.assertEqual(core_automatic_gates(cmd), [])
        self.assertEqual(core_automatic_gates("ambiguity"), ["source docs"])
        self.assertEqual(core_automatic_gates("cleanup"), ["source docs"])
        self.assertEqual(core_automatic_gates("writing"), ["source docs"])
        self.assertEqual(core_automatic_gates("editorial"), ["source docs"])
        for cmd in ("docs", "prd", "spec"):
            self.assertEqual(core_automatic_gates(cmd), [])
        for cmd in ("commit", "git_commit", "release", "ship"):
            self.assertEqual(core_tier_for_command(cmd), "publish")
            self.assertEqual(core_automatic_gates(cmd), [])
        for cmd in ("small-change", "bugfix", "feature", "build", "refactor", "code-simplify", "test"):
            self.assertEqual(core_tier_for_command(cmd), "change")
            self.assertEqual(core_automatic_gates(cmd), ["tests"])

        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "core"}, clear=False):
            self.assertEqual(automatic_gates("analysis"), [])
            self.assertEqual(automatic_gates("feature"), ["tests"])
            self.assertEqual(route_gates("feature"), ["tests", "review hook"])
            self.assertNotIn(RETROSPECTIVE_CHECK_GATE, route_gates("small-change"))
            self.assertEqual(automatic_gates("commit"), [])

        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False):
            self.assertIn(RETROSPECTIVE_CHECK_GATE, automatic_gates("small-change"))
            self.assertIn(RETROSPECTIVE_CHECK_GATE, route_gates("feature"))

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
        self.assertLessEqual(len(text.encode("utf-8")), 2200)
        for token in ("lookup", "change", "publish", "git_write", "external_write", "STATUS: BLOCK", "NEXT:"):
            self.assertIn(token, text)

    def test_compact_hook_lines_keeps_essential_core_facts_and_strips_noise(self) -> None:
        raw_details = [
            "Route: build gates=['tests', 'review hook']",
            "VibeGuard overall: Ready",
            "Global lessons: accepted=10 promoted=6 candidates=345",
            "Recurring block: agent_hook_start/start_preflight_failed x36",
            "run id: abc123",
            "Open work cards in this repository: 5",
            "copyable checkpoint command: moru-hook checkpoint ...",
        ]
        compact = compact_hook_lines("start", True, raw_details)
        joined = "\n".join(compact)
        self.assertIn("Route: build", joined)
        self.assertIn("VibeGuard overall: Ready", joined)
        self.assertIn("run id: abc123", joined)
        self.assertIn("STATUS: PASS", joined)
        self.assertIn("NEXT: Edit target files, run tests, then run moru-hook review.", joined)
        self.assertNotIn("Global lessons", joined)
        self.assertNotIn("Recurring block", joined)
        self.assertNotIn("Open work cards", joined)

        # Print status switches cleanly between standard and core
        buf_std = io.StringIO()
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False), redirect_stdout(buf_std):
            print_status("start", True, raw_details)
        self.assertIn("Global lessons", buf_std.getvalue())
        self.assertNotIn("STATUS: PASS", buf_std.getvalue())

        buf_core = io.StringIO()
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "core"}, clear=False), redirect_stdout(buf_core):
            print_status("start", True, raw_details)
        self.assertIn("STATUS: PASS", buf_core.getvalue())
        self.assertIn("VibeGuard overall: Ready", buf_core.getvalue())
        self.assertNotIn("Global lessons", buf_core.getvalue())

    def test_core_profile_preserves_explicit_review_evidence_requirement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            evidence = project / "preflight.json"
            evidence.write_text('{"route":{"command":"build","gates":["tests","review hook"]}}', encoding="utf-8")
            base_args = SimpleNamespace(
                project=project,
                evidence=evidence,
                review_outcome="",
                code_review_evidence="",
                docs_freshness_evidence="",
                structure_review_evidence="",
                boundary_plan_evidence="",
                side_effect_audit_evidence="",
            )
            # BOTH standard and core MUST require explicit review & docs evidence
            for profile in ("standard", "core"):
                failures: list[str] = []
                with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": profile}, clear=False):
                    record_review_input_evidence(base_args, {}, failures)
                self.assertTrue(any("code review evidence" in f for f in failures), profile)
                self.assertTrue(any("docs freshness evidence" in f for f in failures), profile)

    def test_compact_pretool_reason_preserves_guard_detail_with_status_next(self) -> None:
        denied = compact_pretool_reason("deny", "Start a Moru run before editing", "workflow_entry_missing")
        self.assertIn("STATUS: BLOCK", denied)
        self.assertIn("NEXT: Run moru-hook start", denied)
        self.assertIn("DETAIL: Start a Moru run before editing", denied)

        asked = compact_pretool_reason("ask", "This command pushes to origin/main.")
        self.assertIn("STATUS: WARN", asked)
        self.assertIn("NEXT: Ask the user for explicit approval", asked)
        self.assertIn("DETAIL: This command pushes to origin/main.", asked)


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

    def test_fresh_observed_pass_promotes_in_both_profiles_unless_already_attempted(self) -> None:
        record_observed_shell_result(
            self.evidence, "python3 -m unittest tests/test_a.py", 0, project=self.project
        )
        # A previous attempt still blocks promotion, even with a fresh pass.
        std_ev: dict[str, str] = {}
        std_ledger: dict = {"sources": {}, "has_observed_test_attempt": True}
        std_failures: list[str] = []
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False):
            enforce_observed_test_execution(
                route={"gates": ["tests", "review hook"]},
                project=self.project,
                evidence_path=self.evidence,
                gate_evidence=std_ev,
                gate_evidence_ledger=std_ledger,
                failures=std_failures,
            )
        self.assertNotIn("tests", std_ev)

        self.assertEqual([], std_failures)
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}):
            enforce_observed_test_execution(
                route={"gates": ["tests", "review hook"]},
                project=self.project,
                evidence_path=self.evidence,
                gate_evidence=std_ev,
                gate_evidence_ledger={"sources": {}},
                failures=std_failures,
            )
        self.assertEqual([], std_failures)
        self.assertIn("exit 0", std_ev["tests"])

        # Core profile auto-promotes in BOTH review prerequisites and finish
        self.evidence.write_text(
            f'{{"rules":"{REPO_ROOT}","route":{{"command":"small-change","gates":["tests","review hook"]}}}}',
            encoding="utf-8",
        )
        review_args = SimpleNamespace(
            project=self.project,
            rules=REPO_ROOT,
            evidence=self.evidence,
            max_changed_paths=10,
        )
        review_failures: list[str] = []
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "core"}, clear=False):
            record_review_prerequisite_readiness(review_args, {}, review_failures)
        self.assertEqual(review_failures, [])

        gate_evidence: dict[str, str] = {}
        ledger: dict = {"sources": {}}
        failures: list[str] = []
        with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "core"}, clear=False):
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


class ProjectMarkerAutoDetectionTests(unittest.TestCase):
    def test_detects_managed_core_marker_for_repo_subdirs_and_cli_project(self) -> None:
        from support.core_profile_setup import install_core_checklist

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "core-repo"
            root.mkdir()
            (root / ".git").mkdir()
            install_core_checklist(root, REPO_ROOT, dry_run=False)
            subdir = root / "src" / "pkg"
            subdir.mkdir(parents=True)

            self.assertEqual(detect_project_workflow_profile(root), "core")
            self.assertEqual(detect_project_workflow_profile(subdir), "core")
            self.assertEqual(active_workflow_profile({}, project=root), "core")
            self.assertTrue(is_core_profile({}, project=subdir))
            self.assertTrue(is_compact_output({}, project=root))

            # Explicit env override always wins over repo marker
            self.assertEqual(
                active_workflow_profile({"MORU_WORKFLOW_PROFILE": "standard"}, project=root),
                "standard",
            )
            self.assertFalse(is_core_profile({"MORU_WORKFLOW_PROFILE": "standard"}, project=root))

            # Cross-cwd --project CLI flag activates core & compact output without global env
            clean_env = {k: v for k, v in os.environ.items() if k not in {"MORU_WORKFLOW_PROFILE", "MORU_COMPACT_HOOKS"}}
            with (
                patch.dict(os.environ, clean_env, clear=True),
                patch.object(sys, "argv", ["agent-hook.py", "start", "--project", str(root)]),
            ):
                self.assertEqual(active_workflow_profile(), "core")
                self.assertTrue(is_core_profile())
                self.assertTrue(is_compact_output())

    def test_ignores_unmanaged_marker_and_stops_at_git_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "parent"
            parent.mkdir()
            (parent / "AGENTS.md").write_text(
                "<!-- BEGIN MANAGED MORU CORE ROUTING -->\n<!-- moru-profile: core -->\n<!-- END MANAGED MORU CORE ROUTING -->\n",
                encoding="utf-8",
            )
            # Child repo with its own .git MUST NOT inherit parent's core marker
            child = parent / "child-repo"
            child.mkdir()
            (child / ".git").mkdir()
            self.assertIsNone(detect_project_workflow_profile(child))
            self.assertEqual(active_workflow_profile({}, project=child), "standard")

            # Prose mention outside managed markers MUST NOT trigger core
            prose_repo = Path(tmp) / "prose-repo"
            prose_repo.mkdir()
            (prose_repo / ".git").mkdir()
            (prose_repo / "AGENTS.md").write_text(
                "# Notes\nExample marker: <!-- moru-profile: core -->\n",
                encoding="utf-8",
            )
            self.assertIsNone(detect_project_workflow_profile(prose_repo))
            self.assertEqual(active_workflow_profile({}, project=prose_repo), "standard")


if __name__ == "__main__":
    unittest.main()
