from __future__ import annotations

import json
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_check_steps import enforce_review_hook_attestation
from agent_gate_evidence import (
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
    reset_gate_evidence_ledger,
)
from agent_review_attestation import ReviewAttestation


def load_finish_check_module():
    spec = importlib.util.spec_from_file_location(
        "agent_finish_check_entrypoint",
        SCRIPTS / "agent-finish-check.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load agent-finish-check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def initialize_repository(project: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".moru/\n.moru/\n", encoding="utf-8")
    (project / "tracked.txt").write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "tracked.txt"], cwd=project, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "init"],
        cwd=project,
        check=True,
    )


class ReviewAttestationTests(unittest.TestCase):
    def test_binding_probe_fallback_and_live_checks(self) -> None:
        record = self._record_real_review()
        fields = ReviewAttestation.ledger_fields(record)

        def failures(binding, source="review"):
            return ReviewAttestation.failures(
                project=self.project, rules=self.project, evidence_path=self.evidence_path,
                route=self.route, ledger_fields=binding, ledger_source=source,
            )

        with patch("agent_review_attestation.NativeProbe") as native:
            native.available.return_value = True
            for response in (None, {"mismatches": True}, {"mismatches": 128},
                             {"mismatches": 0}, {"mismatches": 0, "stale": 0}):
                with self.subTest(response=response):
                    native.request.return_value = response
                    self.assertEqual([], failures(fields))
                    self.assertEqual("review-attestation-binding", native.request.call_args.args[1])
                    self.assertIn("review hook ledger source is not the review hook",
                                  failures(fields, "foreign"))
                    self.assertIn("review hook attestation review_attestation does not match the ledger",
                                  failures({}))
            from agent_review_attestation import _ledger_binding_failures
            altered = dict(record, attestation_id="0" * 64)
            native.request.return_value = {"mismatches": 0}
            self.assertEqual(["review hook attestation integrity does not match"],
                             _ledger_binding_failures(altered, ReviewAttestation.ledger_fields(altered), "review"))
            native.request.return_value = {"mismatches": 1}
            self.assertEqual(["review hook attestation integrity does not match"], failures(fields))
            native.request.return_value = {"mismatches": 0, "stale": 0}
            self.assertEqual([], failures(fields))
            current = native.request.call_args.args[2]["current"]
            self.assertEqual(record["preflight_evidence"], current["preflight_evidence"])
            self.assertEqual(record["agent_run_id"], current["agent_run_id"])
            self.assertEqual(record["route_fingerprint"], current["route_fingerprint"])
            self.evidence_path.write_text(self.evidence_path.read_text() + " ")
            self.assertIn("review hook attestation preflight binding is stale or foreign", failures(fields))

            for stale in (1, True, 8, None):
                native.request.return_value = {"mismatches": 0, "stale": stale}
                self.assertIn("review hook attestation preflight binding is stale or foreign", failures(fields))
            native.request.return_value = {"mismatches": 2}
            with patch("agent_review_attestation.git_states_for_paths", side_effect=OSError):
                self.assertEqual(["review hook ledger source is not the review hook",
                                  "review hook attestation current binding cannot be verified"],
                                 failures(fields, "foreign"))

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.project = Path(self.temporary_directory.name)
        initialize_repository(self.project)
        self.route = {"command": "review", "gates": ["review hook"]}
        self.evidence_path = self._write_preflight("a" * 32)

    def _write_preflight(self, run_id: str) -> Path:
        evidence_path = self.project / ".moru" / "runs" / run_id / "preflight.json"
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        preflight = {
            "agent_run_id": run_id,
            "project": str(self.project),
            "rules": str(self.project),
            "route": self.route,
        }
        evidence_path.write_text(json.dumps(preflight), encoding="utf-8")
        reset_gate_evidence_ledger(evidence_path, preflight)
        return evidence_path

    def _record_real_review(self, evidence_path: Path | None = None, *, changed_path_count: int = 0) -> dict[str, object]:
        selected = evidence_path or self.evidence_path
        preflight = json.loads(selected.read_text(encoding="utf-8"))
        attestation = ReviewAttestation.record(
            project=self.project,
            rules=getattr(self, "rules", self.project),
            evidence_path=selected,
            preflight=preflight,
            review_scope="pathspec: tracked.txt",
            review_paths=["tracked.txt"],
            changed_path_count=changed_path_count,
            checks={
                "review_outcome": "pass",
                "workflow_validate": {"returncode": 0},
                "diff_check": {"returncode": 0},
                "vibeguard": {"returncode": 0, "overall": "Ready"},
            },
        )
        record_gate_evidence(
            evidence_path=selected,
            preflight=preflight,
            gate="review hook",
            evidence="review hook completed successfully and left worktree unchanged",
            fields=ReviewAttestation.ledger_fields(attestation),
            status="SUCCESS",
            source="review",
        )
        return attestation

    def _finish_merge(self, evidence_path: Path | None = None) -> tuple[dict[str, str], dict[str, object], list[str]]:
        selected = evidence_path or self.evidence_path
        gate_evidence, diagnostics = merge_gate_evidence_from_ledger(
            route=self.route,
            evidence_path=selected,
        )
        failures: list[str] = []
        enforce_review_hook_attestation(
            route=self.route,
            project=self.project,
            rules=getattr(self, "rules", self.project),
            evidence_path=selected,
            gate_evidence=gate_evidence,
            gate_evidence_ledger=diagnostics,
            failures=failures,
        )
        return gate_evidence, diagnostics, failures

    def test_finish_accepts_only_the_current_real_review_attestation(self) -> None:
        self._record_real_review()

        gate_evidence, diagnostics, failures = self._finish_merge()

        self.assertIn("review hook", gate_evidence)
        self.assertEqual([], failures)
        self.assertTrue(diagnostics["review_attestation"]["valid"])

    def _record_scoped_review(self, *, staged: bool = False):
        self.rules = self.project / ".moru" / "review-rules"
        self.rules.mkdir()
        initialize_repository(self.rules)
        preflight = json.loads(self.evidence_path.read_text())
        preflight.update(rules=str(self.rules), route=self.route)
        self.evidence_path.write_text(json.dumps(preflight))
        reset_gate_evidence_ledger(self.evidence_path, preflight)
        (self.project / "tracked.txt").write_text("reviewed change\n")
        if staged:
            self._git("add", "tracked.txt")
        return self._record_real_review(changed_path_count=1)

    def test_scoped_finish_survives_unrelated_commit_and_edits(self):
        self._record_scoped_review()
        (self.project / "other.txt").write_text("other task\n")
        self._git("add", "other.txt")
        self._git("commit", "--only", "-qm", "other task", "--", "other.txt")
        self.assertEqual([], self._finish_merge()[2])
        (self.project / "other.txt").write_text("other task still editing\n")
        self.assertEqual([], self._finish_merge()[2])

    def test_scoped_finish_rejects_changed_base_with_identical_working_bytes(self):
        self._record_scoped_review()
        (self.project / "tracked.txt").write_text("changed base\n")
        self._git("commit", "--only", "-qm", "changed base", "--", "tracked.txt")
        (self.project / "tracked.txt").write_text("reviewed change\n")
        self.assertTrue(self._finish_merge()[2])

    def test_scoped_finish_rejects_staging_after_review(self):
        self._record_scoped_review()
        self._git("add", "tracked.txt")
        self.assertTrue(self._finish_merge()[2])

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=Moru Tests", "-c", "user.email=moru@example.invalid", *args],
            cwd=self.project, check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout.strip()

    def _merged_range(self, *, authored: bool) -> tuple[str, str]:
        """A range whose merge brings `integrated.txt` in from another line."""

        base = self._git("rev-parse", "HEAD")
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD")
        self._git("checkout", "-q", "-b", "side")
        (self.project / "integrated.txt").write_text("from the other line\n", encoding="utf-8")
        self._git("add", "integrated.txt")
        self._git("commit", "-q", "-m", "change made on the other line")
        self._git("checkout", "-q", branch)
        if authored:
            (self.project / "tracked.txt").write_text("authored here\n", encoding="utf-8")
            self._git("add", "tracked.txt")
            self._git("commit", "-q", "-m", "change authored on this branch")
        self._git("merge", "-q", "--no-ff", "-m", "merge the other line", "side")
        return base, self._git("rev-parse", "HEAD")

    def _record_commit_range(
        self, base: str, head: str, paths: list[str]
    ) -> dict[str, object]:
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        return ReviewAttestation.record(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            preflight=preflight,
            review_scope=f"commit-range: {base}..{head}",
            review_paths=paths,
            changed_path_count=len(paths),
            checks={
                "review_outcome": "pass",
                "workflow_validate": {"returncode": 0},
                "diff_check": {"returncode": 0},
                "vibeguard": {"returncode": 0, "overall": "Ready"},
            },
            review_subject={"kind": "commit-range", "base_sha": base, "head_sha": head},
        )

    def _failures_for(self, attestation: dict[str, object]) -> list[str]:
        return ReviewAttestation.failures(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            route=self.route,
            ledger_fields=ReviewAttestation.ledger_fields(attestation),
            ledger_source="review",
        )

    def test_a_merged_range_is_attested_by_what_it_authored(self) -> None:
        """Observed: the review hook recorded only the authored paths while this
        check recomputed the raw diff, so a range holding a merge from develop
        failed with "paths do not match the exact Git diff" however it was written."""

        base, head = self._merged_range(authored=True)

        attestation = self._record_commit_range(base, head, ["tracked.txt"])

        self.assertEqual([], self._failures_for(attestation))

    def test_a_range_that_only_merged_another_line_attests_no_paths(self) -> None:
        base, head = self._merged_range(authored=False)

        attestation = self._record_commit_range(base, head, [])

        self.assertEqual([], self._failures_for(attestation))

    def test_an_attestation_cannot_claim_paths_a_merge_only_brought_in(self) -> None:
        base, head = self._merged_range(authored=True)

        with self.assertRaisesRegex(ValueError, "do not match the exact Git diff"):
            self._record_commit_range(base, head, ["integrated.txt", "tracked.txt"])

    def test_commit_range_subject_is_bound_to_attestation_and_ledger(self) -> None:
        (self.project / "tracked.txt").write_text("second\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.txt"], cwd=self.project, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "second"],
            cwd=self.project,
            check=True,
        )
        base = subprocess.run(
            ["git", "rev-parse", "HEAD^"],
            cwd=self.project,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.project,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        attestation = ReviewAttestation.record(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            preflight=preflight,
            review_scope=f"commit-range: {base}..{head}",
            review_paths=["tracked.txt"],
            changed_path_count=1,
            checks={
                "review_outcome": "pass",
                "workflow_validate": {"returncode": 0},
                "diff_check": {"returncode": 0},
                "vibeguard": {"returncode": 0, "overall": "Ready"},
            },
            review_subject={
                "kind": "commit-range",
                "base_sha": base,
                "head_sha": head,
            },
        )

        fields = ReviewAttestation.ledger_fields(attestation)
        failures = ReviewAttestation.failures(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            route=self.route,
            ledger_fields=fields,
            ledger_source="review",
        )

        self.assertEqual([], failures)
        self.assertIn("review_subject_fingerprint", fields)

        record = json.loads(ReviewAttestation.path(self.evidence_path).read_text(encoding="utf-8"))
        record["review_subject"]["base_sha"] = "0" * 40
        ReviewAttestation.path(self.evidence_path).write_text(json.dumps(record), encoding="utf-8")
        tampered = ReviewAttestation.failures(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            route=self.route,
            ledger_fields=fields,
            ledger_source="review",
        )
        self.assertTrue(any("integrity" in failure or "subject" in failure for failure in tampered))

    def test_schema_one_worktree_attestation_remains_finish_compatible(self) -> None:
        attestation = self._record_real_review()
        legacy = dict(attestation)
        legacy["schema_version"] = 1
        legacy.pop("review_subject")
        legacy.pop("review_subject_fingerprint")
        legacy["attestation_id"] = ""
        from agent_review_attestation import _attestation_id

        legacy["attestation_id"] = _attestation_id(legacy)
        ReviewAttestation.path(self.evidence_path).write_text(
            json.dumps(legacy),
            encoding="utf-8",
        )
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        record_gate_evidence(
            evidence_path=self.evidence_path,
            preflight=preflight,
            gate="review hook",
            evidence="legacy real review",
            fields=ReviewAttestation.ledger_fields(legacy),
            status="SUCCESS",
            source="review",
        )

        _gate_evidence, _diagnostics, failures = self._finish_merge()

        self.assertEqual([], failures)

    def test_schema_two_worktree_attestation_remains_finish_compatible(self) -> None:
        attestation = self._record_real_review()
        legacy = dict(attestation)
        legacy["schema_version"] = 2
        legacy["attestation_id"] = ""
        from agent_review_attestation import _attestation_id

        legacy["attestation_id"] = _attestation_id(legacy)
        ReviewAttestation.path(self.evidence_path).write_text(
            json.dumps(legacy),
            encoding="utf-8",
        )
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        record_gate_evidence(
            evidence_path=self.evidence_path,
            preflight=preflight,
            gate="review hook",
            evidence="schema two real review",
            fields=ReviewAttestation.ledger_fields(legacy),
            status="SUCCESS",
            source="review",
        )

        _gate_evidence, _diagnostics, failures = self._finish_merge()

        self.assertEqual([], failures)

    def test_finish_rejects_a_resigned_but_unavailable_commit_subject(self) -> None:
        (self.project / "tracked.txt").write_text("second\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.txt"], cwd=self.project, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "second"], cwd=self.project, check=True)
        base = subprocess.run(
            ["git", "rev-parse", "HEAD^"],
            cwd=self.project,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.project,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        attestation = ReviewAttestation.record(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            preflight=preflight,
            review_scope=f"commit-range: {base}..{head}",
            review_paths=["tracked.txt"],
            changed_path_count=1,
            checks={
                "review_outcome": "pass",
                "workflow_validate": {"returncode": 0},
                "diff_check": {"returncode": 0},
                "vibeguard": {"returncode": 0, "overall": "Ready"},
            },
            review_subject={"kind": "commit-range", "base_sha": base, "head_sha": head},
        )
        from agent_review_attestation import _attestation_id, _subject_fingerprint

        attestation["review_subject"]["head_sha"] = "0" * 40
        attestation["review_subject_fingerprint"] = _subject_fingerprint(
            attestation["review_subject"]
        )
        attestation["attestation_id"] = _attestation_id(attestation)
        ReviewAttestation.path(self.evidence_path).write_text(
            json.dumps(attestation),
            encoding="utf-8",
        )

        failures = ReviewAttestation.failures(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            route=self.route,
            ledger_fields=ReviewAttestation.ledger_fields(attestation),
            ledger_source="review",
        )

        self.assertIn(
            "review hook attestation commit range is no longer verifiable",
            failures,
        )

    def test_review_cannot_attest_an_unbound_legacy_preflight(self) -> None:
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        preflight.pop("agent_run_id")

        with self.assertRaisesRegex(ValueError, "requires a bound agent run id"):
            ReviewAttestation.record(
                project=self.project,
                rules=self.project,
                evidence_path=self.evidence_path,
                preflight=preflight,
                review_scope="working-tree",
                review_paths=[],
                changed_path_count=0,
                checks={
                    "review_outcome": "pass",
                    "workflow_validate": {"returncode": 0},
                    "diff_check": {"returncode": 0},
                    "vibeguard": {"returncode": 0, "overall": "Ready"},
                },
            )

    def test_review_rejects_evidence_from_another_project(self) -> None:
        with tempfile.TemporaryDirectory() as foreign_directory:
            foreign_evidence = Path(foreign_directory) / ".moru" / "preflight.json"
            foreign_evidence.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.evidence_path, foreign_evidence)
            preflight = json.loads(foreign_evidence.read_text(encoding="utf-8"))

            with self.assertRaisesRegex(
                ValueError,
                "evidence path must be inside the review project state root",
            ):
                ReviewAttestation.record(
                    project=self.project,
                    rules=self.project,
                    evidence_path=foreign_evidence,
                    preflight=preflight,
                    review_scope="pathspec: tracked.txt",
                    review_paths=["tracked.txt"],
                    changed_path_count=0,
                    checks={
                        "review_outcome": "pass",
                        "workflow_validate": {"returncode": 0},
                        "diff_check": {"returncode": 0},
                        "vibeguard": {"returncode": 0, "overall": "Ready"},
                    },
                )

    def test_manual_review_success_without_attestation_is_removed_before_finish(self) -> None:
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        record_gate_evidence(
            evidence_path=self.evidence_path,
            preflight=preflight,
            gate="review hook",
            evidence="manual success",
            fields={
                "review_attestation": "0" * 64,
                "review_scope": "working-tree",
                "review_paths_fingerprint": "0" * 64,
                "changed_path_count": "1",
            },
            status="SUCCESS",
            source="review",
        )

        gate_evidence, diagnostics, failures = self._finish_merge()

        self.assertNotIn("review hook", gate_evidence)
        self.assertTrue(failures)
        self.assertFalse(diagnostics["review_attestation"]["valid"])

    def test_worktree_drift_after_review_invalidates_the_gate(self) -> None:
        self._record_real_review()
        (self.project / "tracked.txt").write_text("changed after review\n", encoding="utf-8")

        gate_evidence, _, failures = self._finish_merge()

        self.assertNotIn("review hook", gate_evidence)
        self.assertTrue(any("worktree" in failure for failure in failures))

    def test_local_config_attestation_rejects_post_review_byte_changes(self) -> None:
        gitignore = self.project / ".gitignore"
        gitignore.write_text(".moru/\n.codex/\n", encoding="utf-8")
        config = self.project / ".codex/hooks.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"hooks": {}}\n', encoding="utf-8")
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        subject = ReviewAttestation.local_config_subject(
            self.project,
            [".codex/hooks.json"],
        )
        attestation = ReviewAttestation.record(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            preflight=preflight,
            review_scope="local-config: .codex/hooks.json",
            review_paths=[".codex/hooks.json"],
            changed_path_count=1,
            checks={
                "review_outcome": "pass",
                "workflow_validate": {"returncode": 0},
                "diff_check": {"returncode": 0},
                "vibeguard": {"returncode": 0, "overall": "Ready"},
            },
            review_subject=subject,
        )
        fields = ReviewAttestation.ledger_fields(attestation)

        self.assertEqual(
            [],
            ReviewAttestation.failures(
                project=self.project,
                rules=self.project,
                evidence_path=self.evidence_path,
                route=self.route,
                ledger_fields=fields,
                ledger_source="review",
            ),
        )

        config.write_text('{"hooks": {"changed": true}}\n', encoding="utf-8")
        failures = ReviewAttestation.failures(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            route=self.route,
            ledger_fields=fields,
            ledger_source="review",
        )

        self.assertIn(
            "review hook attestation local config bytes changed after review",
            failures,
        )


    def test_committed_change_requires_a_commit_range_review(self) -> None:
        self._record_real_review()
        (self.project / "tracked.txt").write_text("committed after review\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.txt"], cwd=self.project, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "committed change"],
            cwd=self.project,
            check=True,
        )

        _gate_evidence, _diagnostics, failures = self._finish_merge()

        self.assertTrue(any("worktree" in failure for failure in failures))
        base = subprocess.run(
            ["git", "rev-parse", "HEAD^"],
            cwd=self.project,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.project,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        attestation = ReviewAttestation.record(
            project=self.project,
            rules=self.project,
            evidence_path=self.evidence_path,
            preflight=preflight,
            review_scope=f"commit-range: {base}..{head}",
            review_paths=["tracked.txt"],
            changed_path_count=1,
            checks={
                "review_outcome": "pass",
                "workflow_validate": {"returncode": 0},
                "diff_check": {"returncode": 0},
                "vibeguard": {"returncode": 0, "overall": "Ready"},
            },
            review_subject={"kind": "commit-range", "base_sha": base, "head_sha": head},
        )

        self.assertEqual(
            [],
            ReviewAttestation.failures(
                project=self.project,
                rules=self.project,
                evidence_path=self.evidence_path,
                route=self.route,
                ledger_fields=ReviewAttestation.ledger_fields(attestation),
                ledger_source="review",
            ),
        )

    def test_rules_drift_after_review_is_reported_separately(self) -> None:
        with tempfile.TemporaryDirectory() as rules_directory:
            rules = Path(rules_directory)
            rules_file = rules / "rules.md"
            rules_file.write_text("initial\n", encoding="utf-8")
            preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
            attestation = ReviewAttestation.record(
                project=self.project,
                rules=rules,
                evidence_path=self.evidence_path,
                preflight=preflight,
                review_scope="pathspec: tracked.txt",
                review_paths=["tracked.txt"],
                changed_path_count=0,
                checks={
                    "review_outcome": "pass",
                    "workflow_validate": {"returncode": 0},
                    "diff_check": {"returncode": 0},
                    "vibeguard": {"returncode": 0, "overall": "Ready"},
                },
            )
            rules_file.write_text("changed after review\n", encoding="utf-8")

            failures = ReviewAttestation.failures(
                project=self.project,
                rules=rules,
                evidence_path=self.evidence_path,
                route=self.route,
                ledger_fields=ReviewAttestation.ledger_fields(attestation),
                ledger_source="review",
            )

            self.assertEqual(
                ["review hook attestation rules worktree binding is stale"],
                failures,
            )

    def test_start_snapshot_keeps_review_across_unrelated_rules_commit(self):
        import io
        from contextlib import redirect_stderr
        from agent_execution_capsule import create_preflight_snapshot
        with tempfile.TemporaryDirectory() as directory:
            self.rules = Path(directory).resolve()
            initialize_repository(self.rules)
            self.route["required_docs"] = ["tracked.txt"]
            preflight = json.loads(self.evidence_path.read_text())
            preflight.update(rules=str(self.rules), route=self.route, request_intake={"request": "review"})
            preflight["execution_snapshot"] = create_preflight_snapshot(
                self.rules, self.route, preflight["request_intake"])
            self.evidence_path.write_text(json.dumps(preflight))
            reset_gate_evidence_ledger(self.evidence_path, preflight)
            self._record_real_review()
            (self.rules / "unrelated.md").write_text("independent rules work")
            subprocess.run(["git", "add", "unrelated.md"], cwd=self.rules, check=True)
            subprocess.run(["git", "commit", "-qm", "unrelated rules commit"], cwd=self.rules, check=True)
            with redirect_stderr(io.StringIO()) as note:
                self.assertEqual([], self._finish_merge()[2])
            self.assertIn("bound start snapshot", note.getvalue())
            stale = "review hook attestation rules worktree binding is stale"
            for name in ("scripts/validator.py", "native/guide.md", ".github/workflows/job.md",
                         "hooks/README.md", "workflows/definition.md", "tests/test_validator.py"):
                with self.subTest(name=name):
                    changed = self.rules / name
                    changed.parent.mkdir(exist_ok=True, parents=True)
                    changed.write_text("protected change")
                    self.assertIn(stale, self._finish_merge()[2])
                    changed.unlink()
            staged = self.rules / "scripts/staged.py"
            staged.write_text("staged validator")
            subprocess.run(["git", "add", "scripts/staged.py"], cwd=self.rules, check=True)
            staged.unlink()
            self.assertIn(stale, self._finish_merge()[2])
            subprocess.run(["git", "restore", "--staged", "scripts/staged.py"], cwd=self.rules, check=True)
            executable = self.rules / "executable.md"
            executable.write_text("#!/bin/sh")
            executable.chmod(0o755)
            self.assertIn(stale, self._finish_merge()[2])
            executable.unlink()
            link = self.rules / "uninspectable.md"
            link.symlink_to(self.rules / "tracked.txt")
            self.assertIn(stale, self._finish_merge()[2])
            link.unlink()
            (self.rules / "tracked.txt").write_text("changed required rules")
            self.assertIn("review hook attestation rules worktree binding is stale", self._finish_merge()[2])

    def test_unrelated_shared_commit_reuses_review_but_real_inputs_still_invalidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            rules = Path(directory)
            initialize_repository(rules)
            preflight = json.loads(self.evidence_path.read_text())
            record = ReviewAttestation.record(
                project=self.project, rules=rules, evidence_path=self.evidence_path,
                preflight=preflight, review_scope="pathspec: tracked.txt",
                review_paths=["tracked.txt"], changed_path_count=0,
                checks={"review_outcome": "pass", "workflow_validate": {"returncode": 0},
                        "diff_check": {"returncode": 0},
                        "vibeguard": {"returncode": 0, "overall": "Ready"}},
            )
            def failures():
                return ReviewAttestation.failures(
                    project=self.project, rules=rules, evidence_path=self.evidence_path,
                    route=self.route, ledger_fields=ReviewAttestation.ledger_fields(record),
                    ledger_source="review")
            self.assertIn("rules_inputs", record)
            (rules / "scripts").mkdir()
            (rules / "scripts/claude_bash_readonly.py").write_text("# unrelated admission fix\n")
            subprocess.run(["git", "add", "."], cwd=rules, check=True)
            subprocess.run(["git", "commit", "-qm", "admission fix"], cwd=rules, check=True)
            self.assertEqual([], failures())
            (rules / "scripts/new_validator.py").write_text("# new acceptance rule\n")
            self.assertIn("review hook attestation rules worktree binding is stale", failures())
            (self.project / "tracked.txt").write_text("project changed\n")
            self.assertIn("review hook attestation project worktree binding is stale", failures())

    def test_attestation_copied_to_another_run_is_rejected(self) -> None:
        attestation = self._record_real_review()
        other_evidence = self._write_preflight("b" * 32)
        shutil.copyfile(
            ReviewAttestation.path(self.evidence_path),
            ReviewAttestation.path(other_evidence),
        )
        other_preflight = json.loads(other_evidence.read_text(encoding="utf-8"))
        record_gate_evidence(
            evidence_path=other_evidence,
            preflight=other_preflight,
            gate="review hook",
            evidence="copied review success",
            fields=ReviewAttestation.ledger_fields(attestation),
            status="SUCCESS",
            source="review",
        )

        gate_evidence, _, failures = self._finish_merge(other_evidence)

        self.assertNotIn("review hook", gate_evidence)
        self.assertTrue(any("preflight" in failure or "run" in failure for failure in failures))

    def test_ledger_scope_cannot_claim_more_than_the_attestation(self) -> None:
        attestation = self._record_real_review()
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        forged_fields = ReviewAttestation.ledger_fields(attestation)
        forged_fields["review_scope"] = "working-tree"
        record_gate_evidence(
            evidence_path=self.evidence_path,
            preflight=preflight,
            gate="review hook",
            evidence="forged broader scope",
            fields=forged_fields,
            status="SUCCESS",
            source="review",
        )

        gate_evidence, _, failures = self._finish_merge()

        self.assertNotIn("review hook", gate_evidence)
        self.assertTrue(any("scope" in failure for failure in failures))

    def test_finish_entrypoint_refuses_ledger_only_review_success(self) -> None:
        finish_check = load_finish_check_module()
        output_path = self.project / ".moru" / "finish.json"
        preflight = json.loads(self.evidence_path.read_text(encoding="utf-8"))
        ledger = {
            "entry_fields": {
                "review hook": {
                    "review_attestation": "0" * 64,
                    "review_scope": "working-tree",
                    "review_paths_fingerprint": "0" * 64,
                    "changed_path_count": "1",
                }
            },
            "sources": {"review hook": "review"},
        }
        captured: dict[str, object] = {}

        def report_finish_failures(**kwargs):
            captured.update(kwargs)
            return 1 if kwargs["failures"] else 0

        parser_result = type(
            "Args",
            (),
            {
                "project": self.project,
                "rules": self.project,
                "evidence": self.evidence_path,
                "output": output_path,
                "allow_vibeguard_review": None,
            },
        )()
        with (
            patch.object(
                finish_check,
                "build_parser",
                return_value=type(
                    "Parser",
                    (),
                    {"parse_args": lambda self: parser_result},
                )(),
            ),
            patch.object(finish_check, "read_preflight", return_value=preflight),
            patch.object(finish_check, "read_delegation_plan", return_value={}),
            patch.object(
                finish_check,
                "merge_gate_evidence_from_ledger",
                return_value=({"review hook": "manual success"}, ledger),
            ),
            patch.object(finish_check, "incomplete_gate_evidence_failures", return_value=[]),
            patch.object(finish_check, "canonical_skill_ids", return_value=set()),
            patch.object(
                finish_check,
                "route_gate_capsule_binding_failures",
                return_value=[],
            ),
            patch.object(finish_check, "check_request_intake", return_value=False),
            patch.object(finish_check, "check_preflight_vibeguard"),
            patch.object(finish_check, "check_read_only_execution"),
            patch.object(
                finish_check,
                "run_final_checks",
                return_value=(
                    {"returncode": 0},
                    {"returncode": 0},
                    {"returncode": 0, "overall": "Ready"},
                    "Ready",
                ),
            ),
            patch.object(
                finish_check,
                "process_failure_learning",
                return_value=(True, {}),
            ),
            patch.object(finish_check, "write_json"),
            patch.object(finish_check, "print_result"),
            patch.object(
                finish_check,
                "_report_finish_failures",
                side_effect=report_finish_failures,
            ),
        ):
            returncode = finish_check.main()

        self.assertEqual(1, returncode)
        self.assertIn("review hook", captured["missed_gates"])
        self.assertTrue(
            any("attestation" in failure for failure in captured["failures"])
        )

    def test_finish_revalidates_attestation_after_final_checks(self) -> None:
        finish_check = load_finish_check_module()
        self._record_real_review()
        output_path = self.project / ".moru" / "finish.json"
        captured: dict[str, object] = {}

        def validate_then_drift(**kwargs):
            enforce_review_hook_attestation(**kwargs)
            (self.project / "tracked.txt").write_text(
                "changed after initial attestation validation\n",
                encoding="utf-8",
            )

        def report_finish_failures(**kwargs):
            captured.update(kwargs)
            return 1 if kwargs["failures"] else 0

        parser_result = type(
            "Args",
            (),
            {
                "project": self.project,
                "rules": self.project,
                "evidence": self.evidence_path,
                "output": output_path,
                "allow_vibeguard_review": None,
            },
        )()
        with (
            patch.object(
                finish_check,
                "build_parser",
                return_value=type(
                    "Parser",
                    (),
                    {"parse_args": lambda self: parser_result},
                )(),
            ),
            patch.object(finish_check, "read_delegation_plan", return_value={}),
            patch.object(
                finish_check,
                "enforce_review_hook_attestation",
                side_effect=validate_then_drift,
            ),
            patch.object(finish_check, "canonical_skill_ids", return_value=set()),
            patch.object(
                finish_check,
                "route_gate_capsule_binding_failures",
                return_value=[],
            ),
            patch.object(finish_check, "check_request_intake", return_value=False),
            patch.object(finish_check, "check_preflight_vibeguard"),
            patch.object(finish_check, "check_read_only_execution"),
            patch.object(
                finish_check,
                "run_final_checks",
                return_value=(
                    {"returncode": 0},
                    {"returncode": 0},
                    {"returncode": 0, "overall": {"status": "Ready"}},
                    "Ready",
                ),
            ),
            patch.object(
                finish_check,
                "process_failure_learning",
                return_value=(False, {}),
            ),
            patch.object(finish_check, "write_json"),
            patch.object(finish_check, "record_session_finished"),
            patch.object(finish_check, "print_result"),
            patch.object(
                finish_check,
                "_report_finish_failures",
                side_effect=report_finish_failures,
            ),
        ):
            returncode = finish_check.main()

        self.assertEqual(1, returncode)
        self.assertIn("review hook", captured["missed_gates"])
        self.assertTrue(
            any("worktree" in failure for failure in captured["failures"])
        )


if __name__ == "__main__":
    unittest.main()
