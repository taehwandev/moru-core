"""Focused native batch tests for attestation, findings, commit-range, generated-attrs, and integration-reuse."""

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

import agent_review_attestation as att
import agent_review_commit_range as cr
import agent_review_findings as findings
import agent_review_generated_attrs as gen_attrs
import agent_review_integration_reuse as int_reuse
from support.native_probe_transport import NativeProbe, _process_environment


class ReviewInputsBatch1NativeTests(unittest.TestCase):
    def test_all_batch1_operations_use_isolated_environment(self) -> None:
        ops = (
            "review-attestation-shape",
            "review-attestation-inputs",
            "review-findings-normalize",
            "review-findings-summary",
            "review-commit-range-parse",
            "review-commit-range-classify",
            "review-generated-attrs-eval",
            "review-integration-reuse-match",
        )
        for op in ops:
            with self.subTest(op=op), patch.dict(
                "os.environ", {"OPENROUTER_API_KEY": "secret", "HOME": "/tmp/h"}, clear=True
            ):
                env = _process_environment("--completion-probe", op)
                self.assertIsNotNone(env)
                self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_attestation_shape_and_inputs_native_and_fallback(self) -> None:
        sha = "a" * 64
        record = {
            "schema_version": 3, "status": "SUCCESS", "agent_run_id": "run-1",
            "preflight_evidence": {"path": "runs/a/preflight.json", "sha256": sha},
            "route_fingerprint": sha, "project_git": {}, "rules_git": {},
            "review_scope": "pathspec: tracked.txt", "review_paths": ["tracked.txt"],
            "review_paths_fingerprint": att._paths_fingerprint(["tracked.txt"]),
            "review_subject": {"kind": "working-tree"},
            "review_subject_fingerprint": att._subject_fingerprint({"kind": "working-tree"}),
            "changed_path_count": 1,
            "checks": {"review_outcome": "pass", "workflow_validate": 0, "diff_check": 0, "vibeguard": "Ready", "worktree_unchanged": True},
            "attestation_id": sha,
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failures": []}
        ) as probe:
            self.assertEqual([], att._record_shape_failures(record))
        probe.assert_called_once_with("--completion-probe", "review-attestation-shape", {"record": record})

        # Older probes can accept a blank ID or scope and a raw DEL digest.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failures": []}
        ) as old:
            for field, label in (("agent_run_id", "run id"), ("review_scope", "review scope")):
                for separator in "\x1c\x1d\x1e\x1f":
                    with self.subTest(field=field, separator=repr(separator)):
                        self.assertEqual([f"review hook attestation {label} is invalid"],
                                         att._record_shape_failures({**record, field: separator}))
            paths = ["a\x7fb.py"]
            updated = {**record, "review_paths": paths, "review_paths_fingerprint": att._paths_fingerprint(paths)}
            self.assertEqual([], att._record_shape_failures(updated))
            self.assertEqual(["review hook attestation review paths fingerprint is invalid"],
                             att._record_shape_failures({**updated, "review_paths_fingerprint": sha}))
            old.assert_not_called()

        # Malformed reply cannot suppress real shape errors.
        bad = {**record, "review_paths_fingerprint": "b" * 64}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"failures": ["unrelated"]}
        ):
            self.assertEqual(["review hook attestation review paths fingerprint is invalid"], att._record_shape_failures(bad))

        # Native input validation propagates exact ValueError on rejection.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": False, "error": "review attestation requires review outcome pass"}
        ):
            with self.assertRaisesRegex(ValueError, "review outcome pass"):
                att._native_validate_record_inputs("working-tree", [], 0, {"agent_run_id": "r1"}, {"review_outcome": "fail"}, None)

    def test_attestation_normalizes_control_whitespace_and_rechecks_legacy_inputs(self) -> None:
        checks = {"review_outcome": "\x1cpass\x1f", "workflow_validate": {"returncode": 0},
                  "diff_check": {"returncode": 0}, "vibeguard": {"returncode": 0}}
        subject = {"kind": "working-tree"}
        reply = {"ok": True, "run_id": "wrong", "subject": subject,
                 "review_paths_fingerprint": "a" * 64, "review_subject_fingerprint": "b" * 64}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=reply
        ) as probe:
            preflight = {"agent_run_id": "\x1crun-1\x1d"}
            result = att._prepare_record_inputs("working-tree", [], 0, preflight, checks, None)
            self.assertEqual("run-1", result[0])
            self.assertEqual("run-1", probe.call_args.args[2]["run_id"])
            self.assertEqual("pass", probe.call_args.args[2]["review_outcome"])
            for separator in "\x1c\x1d\x1e\x1f":
                with self.assertRaisesRegex(ValueError, "bound agent run id"):
                    att._prepare_record_inputs("working-tree", [], 0, {"agent_run_id": separator}, checks, None)
            paths = ["a\x7fb.py"]
            result = att._prepare_record_inputs("working-tree", paths, 1, preflight, checks, None)
            self.assertEqual(att._paths_fingerprint(paths), result[3])
            probe.assert_called_once()

    def test_findings_normalize_and_summary_native_and_fallback(self) -> None:
        raw = [{"id": "F-1", "file": "app.py", "claim": "bug"}]
        with patch.object(NativeProbe, "available", return_value=False):
            expected = findings.normalize_findings(raw)
            expected_summary = findings.build_re_review_summary(expected, provenance="caller")

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"findings": expected}
        ) as probe, patch.object(findings, "_normalize", side_effect=AssertionError):
            self.assertEqual(expected, findings.normalize_findings(raw))
        self.assertEqual("review-findings-normalize", probe.call_args.args[1])

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"error": "duplicate finding identity"}
        ):
            with self.assertRaisesRegex(ValueError, "duplicate finding identity"):
                findings.normalize_findings(raw)

        # Malformed native summary falls back to Python.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"provenance": "wrong"}
        ):
            self.assertEqual(expected_summary, findings.build_re_review_summary(expected, provenance="caller"))

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=expected_summary
        ) as probe:
            self.assertEqual(expected_summary, findings.build_re_review_summary(expected, provenance="caller"))
        self.assertEqual("review-findings-summary", probe.call_args.args[1])

    def test_commit_range_native_parse_and_classify(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": False, "error": "commit-range base ref is missing or unsafe"}
        ):
            with self.assertRaisesRegex(ValueError, "missing or unsafe"):
                cr._validate_refs("-bad", "HEAD")

        def run_cmd(cmd, _cwd):
            if "rev-list" in cmd:
                return {"returncode": 0, "stdout": "m1 p1 p2\n"}
            return {"returncode": 0, "stdout": "a.py\0"}

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request",
            side_effect=[
                {"sources": ["p2"]},
                {"authored": ["a.py"], "integrated": ["b.py"], "integration_only": False},
            ],
        ) as probe, patch.object(cr, "_classify_paths", side_effect=AssertionError):
            authored, integrated = cr.split_integrated_paths(ROOT, "a" * 40, "b" * 40, ["a.py", "b.py"], run_cmd)
        self.assertEqual((["a.py"], ["b.py"]), (authored, integrated))
        self.assertEqual("review-commit-range-classify", probe.call_args.args[1])

    def test_generated_attrs_native_short_circuit_and_snapshot_fallback(self) -> None:
        gen_attrs.linguist_generated_path.cache_clear()
        self.addCleanup(gen_attrs.linguist_generated_path.cache_clear)
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            target = Path("builds/out.js")
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"declares_generated": False, "matches": [False]}
            ), patch.object(gen_attrs.subprocess, "run", side_effect=AssertionError("unexpected git")):
                self.assertFalse(gen_attrs.linguist_generated_path(project, target))
            gen_attrs.linguist_generated_path.cache_clear()
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"declares_generated": True, "matches": [True]}
            ), patch.object(gen_attrs.subprocess, "run", side_effect=OSError("no git")), patch.object(
                gen_attrs, "_matches_attributes_file", side_effect=AssertionError("unexpected python parse")
            ):
                self.assertTrue(gen_attrs.linguist_generated_path(project, target))

    def test_integration_reuse_native_worktree_and_snapshot_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root_a = (Path(tmp) / "a").resolve()
            root_b = (Path(tmp) / "b").resolve()
            current = {"base": "base1", "files": {"x.py": {"sha256": "1" * 64}}, "rules_sha256": "r1"}
            snap_b = {"project": str(root_b), "scope": "working-tree", "head": "base1", "paths": ["x.py"],
                      "rules_sha256": "r1", "files": current["files"]}
            reuse = SimpleNamespace(
                project=root_a,
                before=current,
                reused=None,
                git=lambda *_a: f"worktree {root_a}\0worktree {root_b}\0".encode(),
                read=lambda path: {"snapshot": snap_b if str(root_b) in str(path) else {}},
            )
            seen_candidates = []

            def validate(candidate, *, require_fully_staged, require_commit_route):
                seen_candidates.append((candidate.project, require_fully_staged, require_commit_route))
                candidate.reused = {"attestation_id": "att-1"}
                return {"structure_review": {}}

            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"matched_indices": [0, 1]},
            ) as probe:
                checks = int_reuse.reuse_committed_review(reuse, validate)
            self.assertEqual({"structure_review": {}}, checks)
            self.assertEqual({"attestation_id": "att-1"}, reuse.reused)
            self.assertEqual([(root_b, False, False)], seen_candidates)
            self.assertEqual(1, probe.call_count)
            self.assertEqual("match-snapshots", probe.call_args.args[2]["mode"])

    def test_integration_reuse_only_reads_bounded_git_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "registered 한글\nroot"
            foreign = base / "foreign"
            reads = []

            def read(path):
                reads.append(path)
                return {"snapshot": {}}

            listing = f"worktree {root}\0HEAD ref\0\0".encode()
            reuse = SimpleNamespace(project=root, before={}, git=lambda *_: listing, read=read)
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"too_many": False, "roots": [str(foreign)]}
            ) as probe:
                self.assertIsNone(int_reuse.reuse_committed_review(reuse, self.fail))
                self.assertEqual(reads, [root / ".moru/review-checks-latest.json"])
                self.assertEqual([root] * 64, int_reuse._parse_worktree_roots(listing * 64))
                self.assertIsNone(int_reuse._parse_worktree_roots(listing * 65))
                self.assertIsNone(int_reuse._parse_worktree_roots(b"worktree relative\0"))
                root.mkdir()
                foreign.mkdir()
                (root / ".moru").symlink_to(foreign, target_is_directory=True)
                self.assertIsNone(int_reuse.reuse_committed_review(reuse, self.fail))
                self.assertEqual(1, len(reads))
                probe.assert_not_called()

    def test_integration_reuse_rechecks_native_positives_against_target(self) -> None:
        roots = [Path("/source"), Path("/other")]
        files = {"x.py": {"sha256": "1" * 64}, "y.py": None}
        current = {"base": "abc", "files": files, "limits": {"max_added_lines": 1}}
        snapshot = {"project": str(roots[0]), "scope": "working-tree", "head": "abc",
                    "paths": [], "files": files, "limits": current["limits"]}
        for change in ({"files": {}}, {"files": {"x.py": {"sha256": "2" * 64}, "y.py": None}},
                       {"head": "wrong"}, {"scope": "pathspec"}, {"project": str(roots[1])},
                       {"paths": ["x.py"]}, {"paths": {}}, {"limits": {"max_added_lines": True}}):
            bad = {**snapshot, **change}
            entries = [(roots[0], roots[0], bad), (roots[1], roots[1], {})]
            with self.subTest(change=change), patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"matched_indices": [0]}):
                self.assertEqual([], int_reuse._matching_candidate_indices(current, entries))
        del snapshot["files"]
        self.assertEqual([], int_reuse._matching_candidate_indices(current, [(roots[0], roots[0], snapshot)]))


if __name__ == "__main__":
    unittest.main()
