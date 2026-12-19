from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from _moru_test_support import TemplateRepository

from agent_gate_evidence import gate_evidence_path_for_preflight, merge_gate_evidence_from_ledger
from agent_hook_gate_records import _normalize_gate_record, record_hook_gate_batch


def _build_baselines(template: Path) -> None:
    for root in (template / "project", template / "rules"):
        root.mkdir()
        GateEvidenceReuseTests.git(root, "init", "-q")
        GateEvidenceReuseTests.git(root, "config", "user.email", "test@example.invalid")
        GateEvidenceReuseTests.git(root, "config", "user.name", "Test")
        (root / ".gitignore").write_text(".moru/\n")
        (root / "README.md").write_text("Existing release contract.\n")
        GateEvidenceReuseTests.git(root, "add", ".")
        GateEvidenceReuseTests.git(root, "commit", "-qm", "baseline")


# Module-level: test_agent_work_continuity borrows this setUp without setUpClass.
_BASELINES = TemplateRepository(_build_baselines, repositories=("project", "rules"))


def tearDownModule():
    _BASELINES.cleanup()


class GateEvidenceReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.rules = self.root / "rules"
        _BASELINES.copy_to(self.root)
        self.source_id, self.target_id = "a" * 32, "b" * 32
        self.source = self.make_run(self.source_id, "배포")
        self.target = self.make_run(self.target_id, "아니 바로 배포는 알아서 다시해야하는거 아니니? 왜 자꾸 멈춰")
        registry = self.project / ".moru" / "run-registry.json"
        registry.write_text(json.dumps({"schema_version": 1, "runs": [
            {"run_id": self.source_id, "state": "completed", "evidence_name": "preflight.json"},
            {"run_id": self.target_id, "state": "running", "evidence_name": "preflight.json"},
        ]}))

    @staticmethod
    def git(root, *args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    def make_run(self, run_id, request):
        path = self.project / ".moru" / "runs" / run_id / "preflight.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"project": str(self.project), "rules": str(self.rules),
            "agent_run_id": run_id, "runtime_session": {"runtime": "codex", "session_id": "same-session"},
            "request_intake": {"request": request, "continuation_scope": "same release recovery"},
            "route": {"command": "release", "gates": ["documentation impact", "tests", "review hook", "config"],
                      "required_docs": []}}))
        return SimpleNamespace(project=self.project, rules=self.rules, evidence=path)

    def record_source(self, gate="tests", status="SUCCESS"):
        if gate == "tests":
            fields = {"check": "python3 -m unittest tests.test_sample", "result": "7 tests passed, exit 0"}
        else:
            fields = {"artifact": "README.md", "decision": "unchanged", "reason": "release behavior matches the existing contract",
                      "inspected": "README.md", "coverage": "release target and artifact names match"}
        return record_hook_gate_batch(self.source, [{"gate": gate, "status": status,
            "fields": fields, "evidence": "Retained original verification."}])[0]

    def reuse(self, gate="tests", **extra):
        return {"gate": gate, "reuse_from": self.source_id,
                "reuse_reason": "Same release target, artifacts, toolchain and external inputs; unchanged local result", **extra}

    def test_followup_reuses_accepted_record_without_rewriting_fields(self):
        original = self.record_source()
        reference = _normalize_gate_record(self.reuse())
        reused = record_hook_gate_batch(self.target, [reference])[0]
        self.assertEqual(original["fields"], reused["fields"])
        self.assertEqual(original["evidence"], reused["evidence"])
        self.assertEqual("reuse", reused["source"])
        self.assertEqual(self.source_id, reused["reuse_provenance"]["run_id"])
        current = json.loads(self.target.evidence.read_text())
        merged, _ = merge_gate_evidence_from_ledger(route=current["route"], evidence_path=self.target.evidence)
        self.assertIn("tests", merged)
        self.assertNotIn("review hook", merged)
        self.assertNotIn("config", merged)

    def test_structured_document_inspection_survives_rendering_and_reuse(self):
        original = self.record_source("documentation impact")
        reused = record_hook_gate_batch(self.target, [self.reuse("documentation impact")])[0]
        self.assertEqual(original["evidence"], reused["evidence"])
        self.assertEqual("README.md", reused["fields"]["inspected"])

    def test_bare_unchanged_claim_still_fails(self):
        with self.assertRaisesRegex(ValueError, "opened/inspected"):
            record_hook_gate_batch(self.source, [{"gate": "documentation impact", "fields": {
                "artifact": "README.md", "decision": "unchanged", "reason": "already covers release behavior"}}])

    def test_source_or_rules_drift_refuses_reuse(self):
        self.record_source()
        for root in (self.project, self.rules):
            with self.subTest(root=root):
                path = root / "README.md"
                old = path.read_text()
                path.write_text("changed")
                with self.assertRaisesRegex(ValueError, "inputs changed"):
                    record_hook_gate_batch(self.target, [self.reuse()])
                path.write_text(old)

    def test_new_commit_invalidates_conservative_snapshot(self):
        self.record_source()
        self.git(self.project, "commit", "--allow-empty", "-qm", "new revision")
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            record_hook_gate_batch(self.target, [self.reuse()])

    def test_failed_latest_record_cannot_fall_back_to_old_success(self):
        self.record_source()
        self.record_source(status="FAIL")
        with self.assertRaisesRegex(ValueError, "latest SUCCESS"):
            record_hook_gate_batch(self.target, [self.reuse()])

    def test_other_session_refused(self):
        self.record_source()
        current = json.loads(self.target.evidence.read_text())
        current["runtime_session"]["session_id"] = "other"
        self.target.evidence.write_text(json.dumps(current))
        with self.assertRaisesRegex(ValueError, "session differs"):
            record_hook_gate_batch(self.target, [self.reuse()])

    def test_authority_review_and_external_gates_are_not_reusable(self):
        for gate in ("config", "request intake", "rollback"):
            with self.subTest(gate=gate), self.assertRaisesRegex(ValueError, "not allowed"):
                record_hook_gate_batch(self.target, [self.reuse(gate)])
        # The hook-owned review gate is dropped before reuse is considered.
        self.assertEqual([], record_hook_gate_batch(self.target, [self.reuse("review hook")]))

    def test_legacy_snapshot_or_stale_ledger_refused(self):
        self.record_source()
        path = gate_evidence_path_for_preflight(self.source.evidence)
        ledger = json.loads(path.read_text())
        del ledger["entries"][-1]["reuse_snapshot"]
        path.write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ValueError, "snapshot is unavailable"):
            record_hook_gate_batch(self.target, [self.reuse()])
        ledger["preflight_evidence_sha256"] = "wrong"
        path.write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ValueError, "latest SUCCESS"):
            record_hook_gate_batch(self.target, [self.reuse()])

    def test_reference_cannot_override_evidence_or_omit_input_attestation(self):
        self.record_source()
        for extra in ({"evidence": "override"}, {"status": "FAIL"}, {"reuse_reason": ""}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                record_hook_gate_batch(self.target, [self.reuse(**extra)])

    def test_bad_reference_does_not_partially_write_batch(self):
        self.record_source()
        with self.assertRaises(ValueError):
            record_hook_gate_batch(self.target, [self.reuse(), self.reuse("config")])
        self.assertFalse(gate_evidence_path_for_preflight(self.target.evidence).exists())

    def test_explicit_input_failure_rejects_entire_batch(self):
        for paths in (["../outside"], ["."], None):
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, "input_paths"):
                record_hook_gate_batch(self.target, [{
                    "gate": "tests", "input_paths": paths,
                    "fields": {"check": "local tests", "result": "7 tests passed, exit 0"},
                }])
            self.assertFalse(gate_evidence_path_for_preflight(self.target.evidence).exists())

    def test_scoped_snapshot_skips_legacy_git_and_shares_only_identical_roots(self):
        import agent_gate_reuse as reuse

        with (patch.object(reuse, "git_state", side_effect=AssertionError),
              patch.object(reuse.EvidenceInputs, "capture", return_value="full") as capture):
            snapshot = reuse._capture_snapshot(self.project, self.project, {}, [])
            capture.assert_called_once_with(self.project, [])
            self.assertEqual(snapshot["states"], {"project": "full", "rules": "full"})
            capture.reset_mock()
            reuse._capture_snapshot(self.project, self.rules, {}, [])
            self.assertEqual(capture.call_count, 2)

    def test_scoped_snapshot_rechecks_stat_keys_and_uses_full_rules_capture(self):
        import agent_gate_reuse as reuse

        target = self.project / "README.md"
        paths = ["README.md"] * 2
        expected = reuse.EvidenceInputs.capture(self.project, paths)
        meta = target.lstat()
        identity = [meta.st_dev, meta.st_ino, meta.st_mode, meta.st_size,
                    *divmod(meta.st_mtime_ns, 10**9), *divmod(meta.st_ctime_ns, 10**9)]
        reply = {"inputs": [[paths[0], identity]], "digest": expected}
        with (patch.object(reuse, "git_state", side_effect=AssertionError),
              patch.object(reuse.NativeProbe, "available", return_value=True),
              patch.object(reuse.NativeProbe, "request", return_value=reply) as probe,
              patch.object(reuse.EvidenceInputs, "capture", wraps=reuse.EvidenceInputs.capture) as capture):
            state = reuse._capture_snapshot(self.project, self.project, {}, paths)
            self.assertEqual(expected, state["states"]["project"])
            capture.assert_called_once_with(self.project, [])
            self.assertEqual(probe.call_args.args[2]["file_inputs"], ["README.md"])
            target.write_text("changed")
            self.assertNotEqual(expected, reuse._scoped_digest(self.project, paths))
            capture.assert_called_with(self.project, paths)
            with self.assertRaises(ValueError):
                reuse._scoped_digest(self.project, ["../outside"])

    def test_explicit_capture_failure_is_bounded_and_does_not_leak_error(self):
        with patch("agent_gate_reuse.EvidenceInputs.capture", side_effect=OSError("private payload")):
            with self.assertRaisesRegex(ValueError, "input_paths snapshot capture failed") as raised:
                record_hook_gate_batch(self.target, [{
                    "gate": "tests", "input_paths": [],
                    "fields": {"check": "local tests", "result": "7 tests passed, exit 0"},
                }])
        self.assertNotIn("private payload", str(raised.exception))
        self.assertFalse(gate_evidence_path_for_preflight(self.target.evidence).exists())

    def test_undeclared_capture_unavailable_keeps_legacy_non_reusable_record(self):
        with patch("agent_gate_reuse.git_state", side_effect=OSError("unavailable")):
            record = self.record_source()
        self.assertNotIn("reuse_snapshot", record)

    def test_explicit_capture_requires_session_binding(self):
        current = json.loads(self.target.evidence.read_text())
        current.pop("runtime_session")
        self.target.evidence.write_text(json.dumps(current))
        with self.assertRaisesRegex(ValueError, "input_paths snapshot requires"):
            record_hook_gate_batch(self.target, [{
                "gate": "tests", "input_paths": [],
                "fields": {"check": "local tests", "result": "7 tests passed, exit 0"},
            }])
        self.assertFalse(gate_evidence_path_for_preflight(self.target.evidence).exists())

    def test_late_capture_failure_keeps_existing_ledger_unchanged(self):
        self.record_source()
        ledger = gate_evidence_path_for_preflight(self.source.evidence)
        original = ledger.read_bytes()
        with self.assertRaisesRegex(ValueError, "input_paths"):
            record_hook_gate_batch(self.source, [{
                "gate": "tests", "fields": {"check": "local tests", "result": "8 tests passed, exit 0"},
            }, {
                "gate": "tests", "input_paths": ["../outside"],
                "fields": {"check": "local tests", "result": "9 tests passed, exit 0"},
            }])
        self.assertEqual(original, ledger.read_bytes())


if __name__ == "__main__":
    unittest.main()
