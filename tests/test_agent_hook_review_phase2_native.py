"""Focused native dispatch, parity, and fail-closed tests for Unit #5 Phase 2B review-hook policies."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_review_attestation as att_mod
import agent_review_hook as hook
import agent_review_reuse as reuse_mod
import agent_start_guidance as guidance
from support.native_probe_transport import NativeProbe, _process_environment


def _sha(char: str) -> str:
    return char * 64


class HookReviewPhase2BNativeTests(unittest.TestCase):
    def test_all_phase2b_operations_use_isolated_environment(self) -> None:
        for op in (
            "hook-review-scope-rules",
            "hook-review-attestation-projection",
            "hook-review-guidance-policy",
        ):
            with self.subTest(op=op), patch.dict(
                "os.environ", {"OPENROUTER_API_KEY": "secret", "HOME": "/tmp/h"}, clear=True
            ):
                env = _process_environment("--completion-probe", op)
                self.assertIsNotNone(env)
                self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_required_flags_and_forged_drop_rejection(self) -> None:
        expected = [
            "--code-review-evidence",
            "--docs-freshness-evidence",
            "--boundary-plan-evidence",
        ]
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"flags": expected}
        ) as probe:
            self.assertEqual(expected, hook.required_review_evidence_flags(["tests", "boundary plan"]))
        self.assertEqual("hook-review-scope-rules", probe.call_args.args[1])

        # Forged reply dropping a mandatory gate flag must fall back to Python.
        for forged in (
            {"flags": ["--code-review-evidence"]},
            {"flags": ["--code-review-evidence", "--docs-freshness-evidence"]},
            None,
        ):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=forged
            ):
                self.assertEqual(expected, hook.required_review_evidence_flags(["boundary plan"]))

    def test_budget_override_small_change_cap_and_publication_defaults(self) -> None:
        args = SimpleNamespace(max_changed_paths=25)
        checks = {"small_change_path_cap": True}
        # Forged reply attempting to widen small-change cap above 4 is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={
                "max_changed_paths": 80,
                "small_change_path_cap": False,
                "structure_review_evidence": "",
            },
        ):
            hook._apply_repo_max_paths_override(args, checks, 80)
        self.assertEqual(25, args.max_changed_paths)

        # Normal repo override applies when default 25 and no small-change cap.
        args2 = SimpleNamespace(max_changed_paths=25)
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={
                "max_changed_paths": 40,
                "small_change_path_cap": False,
                "structure_review_evidence": "",
            },
        ) as probe:
            hook._apply_repo_max_paths_override(args2, {}, 40)
        self.assertEqual(40, args2.max_changed_paths)
        self.assertEqual("budget_override", probe.call_args.args[2]["kind"])

        # Publication defaults inherit cached limit & structure evidence via probe, rejecting forged text.
        candidate = {
            "limits": {
                "max_changed_paths": 60,
                "max_source_file_lines": 500,
                "max_function_lines": 120,
                "max_added_lines": 300,
            },
            "review_input": {"structure_review_evidence": "owner: x"},
        }
        pub_args = SimpleNamespace(
            evidence=Path("/tmp/e.json"),
            max_changed_paths=25,
            max_source_file_lines=500,
            max_function_lines=120,
            max_added_lines=300,
            structure_review_evidence="",
        )
        with patch.object(reuse_mod.ReviewReuse, "publication_candidate", return_value=candidate), patch.object(
            NativeProbe, "available", return_value=True
        ), patch.object(
            NativeProbe,
            "request",
            return_value={
                "max_changed_paths": 60,
                "small_change_path_cap": False,
                "structure_review_evidence": "owner: x",
            },
        ):
            reuse_mod.inherit_publication_defaults(pub_args)
        self.assertEqual(60, pub_args.max_changed_paths)
        self.assertEqual("owner: x", pub_args.structure_review_evidence)

        # Forged reply inventing structure evidence when cached evidence is empty is rejected.
        pub_args2 = SimpleNamespace(
            evidence=Path("/tmp/e.json"),
            max_changed_paths=25,
            max_source_file_lines=500,
            max_function_lines=120,
            max_added_lines=300,
            structure_review_evidence="",
        )
        empty_candidate = {**candidate, "review_input": {"structure_review_evidence": ""}}
        with patch.object(reuse_mod.ReviewReuse, "publication_candidate", return_value=empty_candidate), patch.object(
            NativeProbe, "available", return_value=True
        ), patch.object(
            NativeProbe,
            "request",
            return_value={
                "max_changed_paths": 60,
                "small_change_path_cap": False,
                "structure_review_evidence": "FORGED",
            },
        ):
            reuse_mod.inherit_publication_defaults(pub_args2)
        self.assertEqual(60, pub_args2.max_changed_paths)
        self.assertEqual("", pub_args2.structure_review_evidence)

    def test_scope_verdict_fail_closed_against_forged_ok(self) -> None:
        finished: list[tuple[bool, list[str]]] = []

        def fake_finish(_name, ok, details, *_a, **_kw):
            finished.append((ok, details))
            return 0 if ok else 1

        args = SimpleNamespace(review_scope="repo-hygiene", max_changed_paths=25, output=None, repair_cycle=0)
        # Forged {"verdict": "ok"} on dirty repo-hygiene must be rejected and fall back to Python refusal.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"verdict": "ok"}
        ):
            rc = hook._review_scope_verdict(
                args,
                {},
                [],
                fake_finish,
                None,
                run_command=lambda *_a: {"returncode": 0, "stdout": ""},
                status_before={"returncode": 0},
                full_status_before={"returncode": 0},
                status_before_lines=["M  a.py"],
                review_scope="repo-hygiene",
                local_config_scope=False,
                clean_read_only_scope=False,
                clean_restored_scope=False,
                clean_task_setup_scope=False,
                clean_repo_hygiene_scope=False,
            )
        self.assertEqual(1, rc)
        self.assertFalse(finished[-1][0])
        self.assertIn("repo-hygiene requires a clean checkout", finished[-1][1][1])

        # Valid native over_budget refusal is accepted cleanly.
        finished.clear()
        budget_args = SimpleNamespace(review_scope="working-tree", max_changed_paths=4, output=None, repair_cycle=0)
        budget_checks = {"countable_changed_path_count": 6, "small_change_path_cap": True}
        native_over = {
            "verdict": "over_budget",
            "scope_failure": "review scope has 6 changed paths; limit is 4; split the change or run a smaller review scope",
            "details": ["review scope: working-tree", "review invocation: over", "hint"],
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=native_over
        ):
            rc = hook._review_scope_verdict(
                budget_args,
                budget_checks,
                [],
                fake_finish,
                None,
                run_command=lambda *_a: {"returncode": 0, "stdout": ""},
                status_before={"returncode": 0},
                full_status_before={"returncode": 0},
                status_before_lines=[f"M  f{i}.py" for i in range(6)],
                review_scope="working-tree",
                local_config_scope=False,
                clean_read_only_scope=False,
                clean_restored_scope=False,
                clean_task_setup_scope=False,
                clean_repo_hygiene_scope=False,
            )
        self.assertEqual(1, rc)
        self.assertEqual(native_over["details"], finished[-1][1])

    def test_initial_import_validation_and_format_helpers_fail_closed(self) -> None:
        # Forged ok on short SHA is rejected and raises ValueError.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True, "enabled": True, "base": "abc"}
        ):
            with self.assertRaisesRegex(ValueError, "full upstream commit SHA"):
                hook._validate_initial_import_inputs("abc", [], "working-tree")

        # Forged ok on unstaged porcelain entry is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True, "enabled": True, "base": "a" * 40}
        ):
            with self.assertRaisesRegex(ValueError, "all paths staged"):
                hook._validate_initial_import_inputs("a" * 40, [], "working-tree", porcelain_entries=["?? new.py"])

        # Valid native rejection propagates exact ValueError message.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={"ok": False, "error": "initial import requires whole working-tree review"},
        ):
            with self.assertRaisesRegex(ValueError, "whole working-tree"):
                hook._validate_initial_import_inputs("a" * 40, ["a.py"], "pathspec")

        # Forged empty failure on Needs review or findings is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failure": ""}
        ):
            self.assertEqual("VibeGuard overall is Needs review", hook.vibeguard_review_failure("Needs review", ROOT, ""))
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failures": []}
        ):
            self.assertEqual(["review outcome reports unresolved findings"], hook.review_outcome_failures("findings"))

        # Subject/command projection native dispatch + fallback parity.
        sub_reply = {
            "subject_record": {"kind": "commit-range", "base_sha": "a" * 40, "head_sha": "b" * 40},
            "scope_label": f"commit-range: {'a' * 40}..{'b' * 40}",
            "structure_review_paths": None,
            "structure_review_commits": ["a" * 40, "b" * 40],
            "diff_check_command": ["git", "diff", "--check", "a" * 40, "b" * 40, "--"],
            "local_config_diff_check": {
                "command": ["local-config-byte-snapshot"],
                "cwd": str(ROOT),
                "returncode": 0,
                "stdout": "",
                "stderr": "",
                "skipped": True,
                "review_note": "Git-ignored local config integrity is enforced by attestation hashes",
            },
            "vibeguard_help_command": ["npx", "--yes", "@taehwandev/vibeguard@latest", "--help"],
        }
        subj = {"kind": "commit-range", "base_sha": "a" * 40, "head_sha": "b" * 40}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=sub_reply
        ):
            self.assertEqual(sub_reply["subject_record"], hook.review_subject_record(subj))
            self.assertEqual(sub_reply["scope_label"], hook.review_scope_label(SimpleNamespace(), [], subj))
            self.assertEqual(sub_reply["diff_check_command"], hook.diff_check_command([], subj))
            self.assertEqual(
                sub_reply["vibeguard_help_command"],
                hook._vibeguard_help_command(["npx", "--yes", "@taehwandev/vibeguard@latest", "audit", "."]),
            )

    def test_attestation_ledger_fields_payload_and_scope_fail_closed(self) -> None:
        attestation = {
            "attestation_id": _sha("a"),
            "review_scope": "working-tree",
            "review_paths_fingerprint": _sha("b"),
            "changed_path_count": 2,
            "review_subject_fingerprint": _sha("c"),
        }
        expected_fields = {
            "review_attestation": _sha("a"),
            "review_scope": "working-tree",
            "review_paths_fingerprint": _sha("b"),
            "changed_path_count": "2",
            "review_subject_fingerprint": _sha("c"),
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"fields": expected_fields}
        ) as probe:
            self.assertEqual(expected_fields, att_mod.ReviewAttestation.ledger_fields(attestation))
        self.assertEqual("hook-review-attestation-projection", probe.call_args.args[1])

        # Forged ledger_fields dropping review_subject_fingerprint falls back to Python.
        forged_fields = {k: v for k, v in expected_fields.items() if k != "review_subject_fingerprint"}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"fields": forged_fields}
        ):
            self.assertEqual(expected_fields, att_mod.ReviewAttestation.ledger_fields(attestation))

        # Forged attestation_id in project_attestation_payload is rejected; exact canonical SHA-256 accepted.
        payload = {
            "schema_version": 3,
            "status": "SUCCESS",
            "agent_run_id": "run-1",
            "preflight_evidence": {"path": "runs/r/preflight.json", "sha256": _sha("1")},
            "route_fingerprint": _sha("2"),
            "project_git": {"head": "1" * 40},
            "rules_git": {"head": "2" * 40},
            "review_scope": "working-tree",
            "review_paths": [],
            "review_paths_fingerprint": _sha("3"),
            "review_subject": {"kind": "working-tree"},
            "review_subject_fingerprint": _sha("4"),
            "changed_path_count": 1,
            "checks": {
                "review_outcome": "pass",
                "workflow_validate": 0,
                "diff_check": 0,
                "vibeguard": "Ready",
                "worktree_unchanged": True,
            },
        }
        real_id = att_mod._attestation_id(payload)
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"payload": {**payload, "attestation_id": _sha("f")}, "attestation_id": _sha("f")}
        ):
            self.assertIsNone(att_mod._native_project_attestation_id(payload))
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"payload": {**payload, "attestation_id": real_id}, "attestation_id": real_id}
        ):
            self.assertEqual(real_id, att_mod._native_project_attestation_id(payload))

        # Forged ok=True on mismatched commit-range scope must still raise ValueError.
        subject = {"kind": "commit-range", "base_sha": "a" * 40, "head_sha": "b" * 40}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True}
        ):
            with self.assertRaisesRegex(ValueError, "commit range scope"):
                att_mod._verify_subject_scope(ROOT, subject, "commit-range: wrong", ["a.py"], 1)

    def test_gate_record_failure_fields_worktree_and_snapshot_stability_fail_closed(self) -> None:
        # Forged failure_fields attempting to leak an unallowlisted field name is rejected.
        checks = {
            "review_snapshot_stability": {
                "snapshot_available": True,
                "changed_fields": ["files", "/etc/passwd", "limits"],
            }
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={
                "fields": {
                    "failure_signature": "sig",
                    "review_snapshot_available": "true",
                    "review_snapshot_changed_fields": "files, /etc/passwd",
                }
            },
        ):
            fields = hook._project_review_failure_fields("sig", checks)
        self.assertEqual("files, limits", fields["review_snapshot_changed_fields"])

        # Forged gate_record dropping review_outcome="findings" falls back to Python.
        attestation = {
            "attestation_id": _sha("a"),
            "review_scope": "working-tree",
            "review_paths_fingerprint": _sha("b"),
            "changed_path_count": 1,
        }
        gate_checks = {
            "reported_findings": True,
            "workflow_validate": {"returncode": 0},
            "vibeguard": {"overall": "Ready"},
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={"evidence": "bad", "fields": {"review_attestation": _sha("a")}},
        ):
            ev, gf = hook._project_review_gate_record(attestation, gate_checks)
        self.assertIn("reported findings", ev)
        self.assertEqual("findings", gf["review_outcome"])

        # Forged empty worktree_stability failure list when files changed is rejected.
        failures: list[str] = []
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failures": []}
        ):
            accepted = hook._apply_worktree_stability_check(
                "working-tree", 0, False, 0, False,
                subject_changed=False, paths_changed=True, full_changed=True, failures=failures,
            )
        self.assertFalse(accepted)
        self.assertEqual([], failures)

        # Forged stable=True when snapshot changed is rejected in _try_native_snapshot_stability.
        snap_checks: dict[str, object] = {}
        snap_failures: list[str] = []
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"stable": True}
        ):
            handled = reuse_mod._try_native_snapshot_stability(
                {"files": {"a": 1}}, {"files": {"a": 2}}, None, snap_checks, snap_failures
            )
        self.assertFalse(handled)

    def test_guidance_policy_native_fallback_and_forged_rejection(self) -> None:
        expected_shape = guidance.review_shape_line(["--code-review-evidence", "--docs-freshness-evidence"])
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"line": expected_shape}
        ) as probe:
            self.assertEqual(
                expected_shape,
                guidance.review_shape_line(["--code-review-evidence", "--docs-freshness-evidence"]),
            )
        self.assertEqual("hook-review-guidance-policy", probe.call_args.args[1])

        # Forged review_shape_line dropping a required flag falls back cleanly.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"line": "Review shape: review --review-outcome pass|findings --review-scope x"}
        ):
            self.assertEqual(
                expected_shape,
                guidance.review_shape_line(["--code-review-evidence", "--docs-freshness-evidence"]),
            )

        # start_brief and compact_action_brief reject forged wrong prefix / unexpected non-empty output.
        expected_brief = guidance.start_brief(["Global lessons: x", "Keep me"], repeated=True)
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"lines": ["Wrong header", "Keep me"]}
        ):
            self.assertEqual(expected_brief, guidance.start_brief(["Global lessons: x", "Keep me"], repeated=True))
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"lines": ["FORGED"]}
        ):
            self.assertEqual([], guidance.compact_action_brief("feature"))


if __name__ == "__main__":
    unittest.main()
