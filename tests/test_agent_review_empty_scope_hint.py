"""An empty review scope names the no-diff cleanup path.

A session that removed merged worktrees, branches and stashes reran review four
times with working-tree and pathspec scopes before giving up: the refusal named
the commit-range route only, although `repo-hygiene` was the scope that applies.
Kept apart from `test_agent_review_scope_guard.py`, which is over its budget.
"""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_hook  # noqa: E402
from agent_continuation_checkpoint import write_continuation_checkpoint  # noqa: E402
from agent_execution_capsule import create_preflight_snapshot  # noqa: E402
from agent_run_registry import register_run  # noqa: E402
from agent_review_subjects import empty_review_scope_invocation_failure_details  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args], cwd=repo, text=True, capture_output=True, check=True
    )
    return res.stdout.strip()


def _run_cmd(command: list[str], cwd: Path) -> dict[str, object]:
    res = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)
    return {"returncode": res.returncode, "stdout": res.stdout, "stderr": res.stderr}


class EmptyReviewScopeHintTests(unittest.TestCase):
    def test_no_change_scope_proves_clean_initial_head_and_rejects_new_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            self._init_repo(project)
            evidence = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            (project / ".git" / "info" / "exclude").write_text(".moru/\n", encoding="utf-8")
            route = {"command": "small-change", "gates": ["tests", "review hook"]}
            intake = {"request": "Check merged state"}
            run = register_run(project, evidence, route, intake)
            evidence.write_text(json.dumps({
                "project": str(project), "agent_run_id": run["run_id"], "route": route,
                "git_status": {"returncode": 0, "stdout": ""},
                "execution_snapshot": create_preflight_snapshot(ROOT, route, intake),
            }), encoding="utf-8")
            write_continuation_checkpoint(
                project=project, rules=ROOT, run_id=run["run_id"], kind="initial", binding_path=evidence,
                work={"objective": "Check merged state"},
            )
            args = SimpleNamespace(project=project, evidence=evidence, rules=ROOT,
                                   max_changed_paths=25, review_scope="no-change")
            finish_exemption = runpy.run_path(str(ROOT / "scripts/agent-finish-check.py"))["_no_change_test_exemption"]
            gates = {"review hook": "passed"}
            ledger = {"review_attestation": {"valid": True},
                      "entry_fields": {"review hook": {"review_scope": "no-change"}}}
            with patch.object(agent_review_hook, "merge_gate_evidence_from_ledger", return_value=({}, {})):
                checks, failures = {}, []
                agent_review_hook.record_review_prerequisite_readiness(args, checks, failures)
                self.assertEqual([], failures)
                self.assertEqual([], checks["review_prerequisite_gates"])
                self.assertTrue(finish_exemption(route, project, evidence, gates, ledger))
                self.assertFalse(finish_exemption(route, project, evidence, gates,
                                                  {**ledger, "review_attestation": {"valid": False}}))
                self.assertFalse(finish_exemption(route, project, evidence, gates,
                                                  {**ledger, "has_observed_test_attempt": True}))
                (project / "README.md").write_text("changed\n", encoding="utf-8")
                agent_review_hook.record_review_prerequisite_readiness(args, {}, failures)
                self.assertTrue(any("tests" in failure for failure in failures), failures)
                self.assertFalse(finish_exemption(route, project, evidence, gates, ledger))
            clean = {"returncode": 0, "stdout": ""}
            self.assertTrue(agent_review_hook._verified_no_change_scope(args, clean))
            self.assertFalse(agent_review_hook._verified_no_change_scope(args, {**clean, "stdout": "?? app.py"}))
            _git(project, "commit", "-am", "source change")
            self.assertFalse(agent_review_hook._verified_no_change_scope(args, clean))

    def test_the_refusal_names_the_repo_hygiene_route(self) -> None:
        details = empty_review_scope_invocation_failure_details(
            "review scope has no changed paths", "working-tree"
        )
        hint = next(line for line in details if line.startswith("no-diff cleanup:"))
        self.assertIn("--approved-effect destructive", hint)
        self.assertIn("--review-scope repo-hygiene", hint)
        self.assertTrue(details[-1].startswith("review did not start"))

    def test_the_refusal_names_the_cleanup_route_and_the_hygiene_concerns(self) -> None:
        """A destructive commit run without a hygiene concern was refused twice.

        The hint named the effect and the scope, so the session restarted with
        `--approved-effect destructive` and got the same refusal: the review also
        needs a branch, state or worktree concern, and the `cleanup` route, which
        needs no review, was the route for that removal all along.
        """
        details = empty_review_scope_invocation_failure_details(
            "review scope has no changed paths", "repo-hygiene"
        )
        hint = next(line for line in details if line.startswith("no-diff cleanup:"))
        self.assertIn("--command cleanup", hint)
        self.assertIn("--concern branch or state or worktree", hint)

    def _init_repo(self, root: Path) -> str:
        _git(root, "init", "-b", "main")
        _git(root, "config", "user.email", "test@example.com")
        _git(root, "config", "user.name", "Test")
        (root / "README.md").write_text("base\n", encoding="utf-8")
        _git(root, "add", "README.md")
        _git(root, "commit", "-m", "init")
        return _git(root, "rev-parse", "HEAD")

    def _run_empty_scope_verdict(self, repo: Path) -> tuple[int | None, dict[str, object]]:
        captured: dict[str, object] = {}

        def fake_finish(hook, passed, details, output, checks, repair_cycle, invocation_error=False):
            captured["passed"] = passed
            captured["details"] = list(details)
            captured["checks"] = dict(checks)
            captured["invocation_error"] = invocation_error
            return 0 if passed else 2

        checks: dict[str, object] = {}
        args = SimpleNamespace(
            project=repo,
            evidence=None,
            review_scope="working-tree",
            output=repo / "review.json",
            repair_cycle=0,
            max_changed_paths=25,
        )
        rc = agent_review_hook._review_scope_verdict(
            args,
            checks,
            [],
            fake_finish,
            None,
            run_command=_run_cmd,
            status_before={"returncode": 0, "stdout": ""},
            full_status_before={"returncode": 0, "stdout": ""},
            status_before_lines=[],
            review_scope="working-tree",
            local_config_scope=False,
            clean_read_only_scope=False,
            clean_restored_scope=False,
            clean_task_setup_scope=False,
            clean_repo_hygiene_scope=False,
            clean_integration_scope=False,
        )
        return rc, captured

    def test_clean_tree_with_committed_work_offers_commit_range_and_no_change_closeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = self._init_repo(repo)
            _git(repo, "checkout", "-b", "feature/committed")
            (repo / "app.txt").write_text("done\n", encoding="utf-8")
            _git(repo, "add", "app.txt")
            _git(repo, "commit", "-m", "committed work")
            head_sha = _git(repo, "rev-parse", "HEAD")

            rc, payload = self._run_empty_scope_verdict(repo)
            # Negative control: empty working-tree diff must still refuse code review.
            self.assertNotEqual(0, rc)
            self.assertFalse(payload["passed"])
            joined = "\n".join(payload["details"])
            self.assertIn("commit-range review:", joined)
            self.assertIn(f"--review-base {base_sha} --review-head {head_sha}", joined)
            self.assertIn("no-change close-out:", joined)
            self.assertIn("start --command analysis", joined)

    def test_clean_tree_without_commits_refuses_review_and_offers_no_change_closeout_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            self._init_repo(repo)

            rc, payload = self._run_empty_scope_verdict(repo)
            self.assertNotEqual(0, rc)
            self.assertFalse(payload["passed"])
            joined = "\n".join(payload["details"])
            self.assertNotIn("commit-range review:", joined)
            self.assertIn("no-change close-out:", joined)


if __name__ == "__main__":
    unittest.main()
