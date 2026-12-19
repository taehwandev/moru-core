"""Focused native batch tests for review_hook input policy, scope/base-drift policy, and verdict details."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_review_hook as hook
from support.native_probe_transport import NativeProbe, _process_environment


class ReviewInputsBatch3NativeTests(unittest.TestCase):
    def test_all_batch3_operations_use_isolated_environment(self) -> None:
        for op in ("review-hook-input-policy", "review-hook-scope-policy", "review-hook-verdict-details"):
            with self.subTest(op=op), patch.dict(
                "os.environ", {"OPENROUTER_API_KEY": "secret", "HOME": "/tmp/h"}, clear=True
            ):
                env = _process_environment("--completion-probe", op)
                self.assertIsNotNone(env)
                self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_input_evidence_and_structure_evidence_native_and_fallback(self) -> None:
        args = SimpleNamespace(
            project=ROOT,
            evidence=None,
            review_outcome="findings",
            code_review_evidence="reviewed",
            docs_freshness_evidence="fresh",
            structure_review_evidence="",
            boundary_plan_evidence="",
            side_effect_audit_evidence="",
        )
        checks: dict[str, object] = {}
        failures: list[str] = []
        with patch.object(hook, "review_route_gates", return_value=[]), patch.object(
            hook, "read_only_review_run", return_value=True
        ), patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"reported_findings": True, "failures": []}
        ) as probe:
            hook.record_review_input_evidence(args, checks, failures)
        self.assertTrue(checks.get("reported_findings"))
        self.assertEqual([], failures)
        self.assertEqual("review-hook-input-policy", probe.call_args.args[1])

        # Malformed reply falls back without suppressing missing evidence.
        bad_args = SimpleNamespace(**{**args.__dict__, "review_outcome": "", "code_review_evidence": ""})
        bad_failures: list[str] = []
        with patch.object(hook, "review_route_gates", return_value=[]), patch.object(
            NativeProbe, "available", return_value=True
        ), patch.object(NativeProbe, "request", return_value={"reported_findings": "bad"}):
            hook.record_review_input_evidence(bad_args, {}, bad_failures)
        self.assertTrue(any("review outcome" in f for f in bad_failures))
        self.assertTrue(any("code review evidence" in f for f in bad_failures))

        structure = {"warnings": ["a.py over 500"], "max_added_lines": 400, "boundary_note_requirements": []}
        expected_msg = ["structure review evidence is required: a.py over 500. Pass --structure-review-evidence ..."]
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failures": expected_msg}
        ) as probe:
            self.assertEqual(expected_msg, hook.structure_evidence_failures(structure, ""))
        self.assertEqual("review-hook-input-policy", probe.call_args.args[1])

    def test_prerequisites_keep_failure_order_and_never_send_evidence_values(self):
        gates = ["tests", "docs", "tests"]
        diagnostics = {"failed_gates": {"docs": "first", "later": "ignore", "tests": "last"}}
        valid = {"missing": ["tests", "tests"], "selected": [[], [0, 2], []]}
        for reply in (valid, None, dict(valid, missing=[]), dict(valid, selected=[[], [0], []]),
                      dict(valid, selected=[[], [2, 0], []]), dict(valid, selected=[[], [False, 2], []])):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=reply
            ) as probe:
                missing, scoped = hook._gate_diagnostics_for(diagnostics, gates, {"docs": "content"})
                self.assertEqual(["tests", "tests"], missing)
                self.assertEqual([("docs", "first"), ("tests", "last")], list(scoped["failed_gates"].items()))
                self.assertEqual({"mode": "prerequisites", "gates": gates, "present": [False, True, False],
                                  "groups": [[], ["docs", "later", "tests"], []]}, probe.call_args.args[2])

    def test_scope_policy_status_paths_clean_scope_and_base_drift(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"paths": ["b.py", "c.py"]}
        ) as probe:
            self.assertEqual(["b.py", "c.py"], hook._status_line_paths(["R  a.py -> b.py", "M  c.py"]))
        self.assertEqual("review-hook-scope-policy", probe.call_args.args[1])

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"key": "integration_only_scope", "reason": "merged"}
        ):
            self.assertEqual(
                ("integration_only_scope", "merged"),
                hook._accepted_clean_scope(
                    local_config_scope=False,
                    clean_integration_scope=True,
                    clean_repo_hygiene_scope=False,
                    clean_restored_scope=False,
                    clean_task_setup_scope=False,
                ),
            )

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            args = SimpleNamespace(project=project)
            checks: dict[str, object] = {}
            failures: list[str] = []
            drift_msg = (
                "this checkout is 2 commits behind origin/main and the change "
                "rewrites paths that already moved on origin/main: a.py. Stop before review."
            )

            def fake_cmd(cmd, _cwd):
                if "MERGE_HEAD" in cmd:
                    return {"returncode": 1, "stdout": ""}
                if "merge-base" in cmd:
                    return {"returncode": 0, "stdout": "abc123\n"}
                if "--count" in cmd:
                    return {"returncode": 0, "stdout": "2\n"}
                if "diff" in cmd:
                    return {"returncode": 0, "stdout": "a.py\0"}
                return {"returncode": 0, "stdout": ""}

            with patch.object(hook, "resolve_base_ref", return_value="origin/main"), patch.object(
                NativeProbe, "available", return_value=True
            ), patch.object(
                NativeProbe, "request", return_value={"drifted_paths": ["a.py"], "failure": drift_msg}
            ) as probe:
                hook.record_review_base_drift(
                    args, fake_cmd, {"discovery": {"path_metadata": {"a.py": {}}}}, checks, failures
                )
            self.assertEqual(["a.py"], checks["base_drift"]["drifted_paths"])
            self.assertEqual([drift_msg], failures)
            self.assertEqual("review-hook-scope-policy", probe.call_args.args[1])

    def test_verdict_details_classification_and_workflow_validate_detail(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={
                "invocation_failure": True, "has_stale_base": False,
                "has_structure_evidence": False, "has_vibeguard_advisory": True,
            }
        ) as probe:
            self.assertTrue(hook.review_input_invocation_failure(["VibeGuard overall is Needs review"]))
        self.assertEqual("review-hook-verdict-details", probe.call_args.args[1])

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"details": ["review scope: working-tree", "ok"]}
        ):
            self.assertEqual(
                ["review scope: working-tree", "ok"],
                hook.review_success_details(
                    {"scope": "changed files", "checked_path_count": 1, "warnings": [], "net_deletions": []},
                    "working-tree",
                ),
            )

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"detail": "workflow validate failed: broken"}
        ):
            self.assertEqual(
                "workflow validate failed: broken",
                hook.workflow_validate_failure_detail({"stderr": "broken", "stdout": ""}),
            )


if __name__ == "__main__":
    unittest.main()
