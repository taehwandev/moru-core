"""Tests for structured test gate fields, upfront remaining-gate previews, and hook invocation guidance."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_command_runtime import run_command
from agent_finish_gate_doc_test_validators import validate_tests
from agent_finish_gate_policy import validate_gate_evidence
from agent_gate_evidence import (
    missing_structured_gate_fields,
    record_gate_evidence,
    reset_gate_evidence_ledger,
    synthesize_gate_evidence,
)
from agent_hook_gate_records import (
    _normalize_gate_record_fields,
    _remaining_gate_requirement_lines,
)
from agent_review_hook import _review_remaining_gate_lines
from agent_review_structure import (
    REVIEW_FUNCTION_LINE_LIMIT,
    REVIEW_SOURCE_FILE_LINE_LIMIT,
    structure_review,
)
from agent_review_structure_preview import structure_review_preview
from claude_pretool_publication import open_run_publication_hold


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _load_agent_hook():
    spec = importlib.util.spec_from_file_location("agent_hook_structured_test", SCRIPTS / "agent-hook.py")
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class StructuredTestsGateTests(unittest.TestCase):
    def test_inline_example_survives_skips_and_file_option_redirects(self):
        hook = _load_agent_hook()
        for reused in (False, True):
            lines = hook._structured_gate_field_lines(["tests"], reused=reused)
            raw = next(line.split("'", 2)[1] for line in lines if "example: gate-batch" in line)
            fields = _normalize_gate_record_fields("tests", json.loads(raw)["fields"])
            evidence, errors = synthesize_gate_evidence("tests", "", fields)
            self.assertFalse(errors)
            self.assertFalse(validate_gate_evidence({"tests": evidence}, ["tests"], gate_fields={"tests": fields}))
        for prefix in (' {"', "[ {"):
            with self.assertRaisesRegex(argparse.ArgumentTypeError, "--gate-record"):
                hook._gate_file(prefix + "x" * 500)
        self.assertEqual(ROOT.resolve(), hook._gate_file(str(ROOT)))

    def test_structured_counts_with_some_skipped_pass(self) -> None:
        fields = {
            "check": "swift test",
            "executed": "10",
            "passed": "8",
            "failed": "0",
            "skipped": "2",
            "exit_code": "0",
        }
        self.assertEqual([], missing_structured_gate_fields("tests", "", fields))
        evidence, synthesis_failures = synthesize_gate_evidence("tests", "", fields)
        self.assertEqual([], synthesis_failures)
        self.assertEqual([], validate_tests(evidence))
        self.assertEqual([], validate_gate_evidence({"tests": evidence}, ["tests"], gate_fields={"tests": fields}))

    def test_structured_counts_with_json_integers_and_result_mentioning_skipped_pass(self) -> None:
        normalized = _normalize_gate_record_fields(
            "tests",
            {
                "check": "python3 -m unittest tests/test_sample.py",
                "executed": 12,
                "passed": 10,
                "failed": 0,
                "skipped": 2,
                "exit_code": 0,
                "result": "10 passed, 0 failed, 2 skipped",
            },
        )
        self.assertEqual("10", normalized["passed"])
        self.assertEqual("2", normalized["skipped"])
        evidence, failures = synthesize_gate_evidence("tests", "", normalized)
        self.assertEqual([], failures)
        self.assertEqual([], validate_tests(evidence))

    def test_structured_counts_zero_skipped_pass(self) -> None:
        fields = {
            "check": "pytest tests/test_core.py",
            "executed": "5",
            "passed": "5",
            "failed": "0",
            "skipped": "0",
            "exit_code": "0",
        }
        evidence, failures = synthesize_gate_evidence("tests", "", fields)
        self.assertEqual([], failures)
        self.assertEqual([], validate_tests(evidence))

    def test_negative_all_skipped_refuses(self) -> None:
        for executed in ("5", "0"):
            with self.subTest(executed=executed):
                fields = {
                    "check": "swift test",
                    "executed": executed,
                    "passed": "0",
                    "failed": "0",
                    "skipped": "5",
                    "exit_code": "0",
                }
                evidence, _ = synthesize_gate_evidence("tests", "", fields)
                self.assertTrue(validate_tests(evidence))

    def test_negative_any_failure_or_nonzero_exit_refuses(self) -> None:
        cases = [
            {"check": "swift test", "executed": "10", "passed": "9", "failed": "1", "skipped": "0", "exit_code": "0"},
            {"check": "swift test", "executed": "10", "passed": "10", "failed": "0", "skipped": "0", "exit_code": "1"},
            {"check": "swift test", "executed": "5", "passed": "8", "failed": "0", "skipped": "0", "exit_code": "0"},
            {"check": "swift test", "executed": "10", "passed": "10", "failed": "0", "skipped": "-1", "exit_code": "0"},
            {"check": "swift test", "executed": "ten", "passed": "8", "failed": "0", "skipped": "2", "exit_code": "0"},
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                evidence, _ = synthesize_gate_evidence("tests", "", fields)
                self.assertTrue(validate_tests(evidence))

    def test_negative_partial_structured_fields_and_booleans_refuse(self) -> None:
        missing = missing_structured_gate_fields(
            "tests",
            "",
            {"check": "swift test", "executed": "10", "passed": "8", "skipped": "2"},
        )
        self.assertEqual(["failed", "exit_code"], missing)
        with self.assertRaises(ValueError):
            _normalize_gate_record_fields("tests", {"check": "swift test", "passed": True})

    def test_negative_prose_only_skipped_and_contradictory_result_still_refuse(self) -> None:
        self.assertTrue(validate_tests("swift test: 2 skipped"))
        fields = {
            "check": "swift test",
            "executed": "10",
            "passed": "8",
            "failed": "0",
            "skipped": "2",
            "exit_code": "0",
            "result": "1 failure",
        }
        evidence, _ = synthesize_gate_evidence("tests", "", fields)
        self.assertTrue(validate_tests(evidence))


class UpfrontRequirementsPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _git(self.root, "init", "-q")
        _git(self.root, "config", "user.email", "t@example.com")
        _git(self.root, "config", "user.name", "t")
        (self.root / "over300.py").write_text("".join(f"A_{i} = {i}\n" for i in range(320)), encoding="utf-8")
        (self.root / "over500.py").write_text("".join(f"B_{i} = {i}\n" for i in range(510)), encoding="utf-8")
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_structure_review_and_preview_report_paths_and_exact_line_counts(self) -> None:
        with (self.root / "over300.py").open("a", encoding="utf-8") as handle:
            handle.write("EXTRA_A = 1\n")
        with (self.root / "over500.py").open("a", encoding="utf-8") as handle:
            handle.write("EXTRA_B = 1\n")

        structure = structure_review(
            self.root, REVIEW_SOURCE_FILE_LINE_LIMIT, REVIEW_FUNCTION_LINE_LIMIT, run_command
        )
        by_path = {item["path"]: item for item in structure["structure_review_files"]}
        self.assertEqual(321, by_path["over300.py"]["line_count"])
        self.assertEqual(300, by_path["over300.py"]["limit"])
        self.assertEqual(511, by_path["over500.py"]["line_count"])
        self.assertEqual(500, by_path["over500.py"]["limit"])

        preview = structure_review_preview(self.root)
        self.assertEqual(1, len(preview))
        self.assertIn("over300.py (321 lines, >300)", preview[0])
        self.assertIn("over500.py (511 lines, >500)", preview[0])

    def test_start_advertises_structured_tests_and_loaded_canonical_skill_slugs(self) -> None:
        agent_hook = _load_agent_hook()
        route = {
            "command": "feature",
            "gates": ["tests", "review hook", "retrospective check"],
            "required_docs": [
                "common/skills/agent-operating-skill/SKILL.md",
                "workflows/skills/review-and-commit/SKILL.md",
            ],
        }
        rendered = "\n".join(agent_hook._structured_gate_field_lines(route["gates"], route))
        self.assertIn("executed, passed, failed, skipped, exit_code", rendered)
        self.assertIn("agent_operating_skill", rendered)
        self.assertIn("review_and_commit", rendered)
        self.assertIn("no_reusable_gap|no_skill_used|reusable_gap", rendered)
        self.assertIn("not_needed|recorded", rendered)

    def test_gate_and_review_previews_include_remaining_fields_slugs_and_structure_files(self) -> None:
        with (self.root / "over500.py").open("a", encoding="utf-8") as handle:
            handle.write("EXTRA_C = 1\n")
        evidence_path = self.root / ".moru" / "preflight.json"
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        preflight = {
            "project": str(self.root),
            "rules": str(ROOT),
            "route": {
                "command": "feature",
                "gates": ["boundary plan", "tests", "review hook", "retrospective check"],
                "required_docs": [
                    "common/skills/agent-operating-skill/SKILL.md",
                    "workflows/skills/review-and-commit/SKILL.md",
                ],
            },
        }
        evidence_path.write_text(json.dumps(preflight), encoding="utf-8")
        reset_gate_evidence_ledger(evidence_path, preflight)

        args = argparse.Namespace(project=self.root, evidence=evidence_path, hook="gate-batch")
        gate_lines = "\n".join(
            _remaining_gate_requirement_lines(
                args, {"remaining_gates": ["tests", "review hook", "retrospective check"]}
            )
        )
        self.assertIn("Remaining route gates: ['tests', 'review hook', 'retrospective check']", gate_lines)
        self.assertIn("executed, passed, failed, skipped, exit_code", gate_lines)
        self.assertIn("agent_operating_skill, review_and_commit", gate_lines)
        self.assertIn("over500.py (511 lines, >500)", gate_lines)

        record_gate_evidence(
            evidence_path=evidence_path,
            preflight=preflight,
            gate="boundary plan",
            fields={"scope": "over500.py", "verification": "unittest"},
            status="SUCCESS",
        )
        record_gate_evidence(
            evidence_path=evidence_path,
            preflight=preflight,
            gate="tests",
            fields={"check": "unittest", "executed": "2", "passed": "2", "failed": "0", "skipped": "0", "exit_code": "0"},
            status="SUCCESS",
        )
        record_gate_evidence(
            evidence_path=evidence_path,
            preflight=preflight,
            gate="review hook",
            evidence="review hook completed successfully",
            status="SUCCESS",
            source="review",
        )
        review_lines = "\n".join(_review_remaining_gate_lines(args))
        self.assertIn("Remaining route gates: ['retrospective check']", review_lines)
        self.assertIn("agent_operating_skill, review_and_commit", review_lines)
        self.assertIn("no_reusable_gap|no_skill_used|reusable_gap", review_lines)


class HookInvocationGuidanceAndPublicationSafetyTests(unittest.TestCase):
    def test_publication_wrapper_refusal_is_preserved_and_plain_hook_call_is_allowed(self) -> None:
        self.assertEqual("unreadable", open_run_publication_hold('$HOOK finish --project /tmp/repo'))
        self.assertEqual("unreadable", open_run_publication_hold('bash -c "$CMD"'))
        self.assertEqual(
            "",
            open_run_publication_hold(
                '/opt/moru/bin/moru-hook gate-batch --project /tmp/repo --gate-record "[]"'
            ),
        )

    def test_worker_guidance_documents_single_command_absolute_hook_calls(self) -> None:
        lifecycle = (ROOT / "common/skills/agent-operating-skill/references/entrypoint-lifecycle.md").read_text(
            encoding="utf-8"
        )
        delegated = (ROOT / "common/skills/delegated-lab-workflow/SKILL.md").read_text(encoding="utf-8")
        for doc in (lifecycle, delegated):
            self.assertIn("<MORU_LAUNCHER>", doc)
            self.assertIn("wrapper refusal", doc)
            self.assertNotIn("/Users/", doc)


if __name__ == "__main__":
    unittest.main()
