"""Focused regression tests for finish-gate evidence validators."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_gate_doc_test_validators import validate_tests
from agent_finish_gate_skip_policy import validate_required_gate_not_skipped
from agent_finish_gate_validators import (
    validate_documentation_impact_evidence,
    validate_documentation_source_to_artifact_evidence,
    validate_platform_selection_evidence,
    validate_prd_draft_evidence,
    validate_product_reentry_evidence,
    validate_review_readiness_evidence,
    validate_source_docs_evidence,
)
from support.native_probe_transport import NativeProbe


class PlatformSelectionEvidenceValidatorTests(unittest.TestCase):
    def test_rejects_python_prose_without_platform_card_evidence(self) -> None:
        for evidence in (
            "Python code was read before architecture",
            "selected platform: python; python-only code before architecture",
        ):
            with self.subTest(evidence=evidence):
                self.assertTrue(validate_platform_selection_evidence(evidence))

    def test_accepts_explicit_python_platform_card_evidence(self) -> None:
        evidence = (
            "selected platform: python; loaded "
            "platforms/python/skills/python-web-service/SKILL.md "
            "before architecture"
        )

        self.assertEqual([], validate_platform_selection_evidence(evidence))

    def test_guard_validators_dispatch_native_and_reject_malformed_replies(self) -> None:
        cases = (
            ("skip", lambda: validate_required_gate_not_skipped("review", "skipped because busy", {"tests"}),
             {"kind": "skip", "gate": "review", "evidence": "skipped because busy", "skip_allowed_gates": ["tests"]}),
            ("prd_draft", lambda: validate_prd_draft_evidence("drafted notes only"),
             {"kind": "prd_draft", "evidence": "drafted notes only"}),
            ("product_reentry", lambda: validate_product_reentry_evidence("build the roadmap"),
             {"kind": "product_reentry", "evidence": "build the roadmap"}),
            ("platform_selection", lambda: validate_platform_selection_evidence("python only"),
             {"kind": "platform_selection", "evidence": "python only"}),
            ("review_readiness", lambda: validate_review_readiness_evidence("looks fine"),
             {"kind": "review_readiness", "evidence": "looks fine"}),
        )
        for name, call, expected_payload in cases:
            with self.subTest(name=name):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value={"failures": ["native"]}) as probe,
                ):
                    self.assertEqual(["native"], call())
                    probe.assert_called_once_with("--completion-probe", "finish-gate-guard-validate", expected_payload)
                    for malformed in (None, {"failures": [True]}, {"failures": [""]}, {"bad": []}):
                        probe.return_value = malformed
                        self.assertTrue(call())

    def test_doc_validators_dispatch_native_and_reject_malformed_replies(self) -> None:
        cases = (
            ("source_docs", lambda: validate_source_docs_evidence("read notes", required_docs=["AGENTS.md"]),
             {"kind": "source_docs", "evidence": "read notes", "required_docs": ["AGENTS.md"]}),
            ("documentation_impact", lambda: validate_documentation_impact_evidence("no docs; public contract changed"),
             {"kind": "documentation_impact", "evidence": "no docs; public contract changed"}),
            ("source_to_artifact", lambda: validate_documentation_source_to_artifact_evidence("none found", "unchanged"),
             {"kind": "source_to_artifact", "source_evidence": "none found", "impact_evidence": "unchanged"}),
        )
        for name, call, expected_payload in cases:
            with self.subTest(name=name):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value={"failures": ["native-doc"]}) as probe,
                ):
                    self.assertEqual(["native-doc"], call())
                    probe.assert_called_once_with("--completion-probe", "finish-gate-doc-validate", expected_payload)
                    for malformed in (None, {"failures": [1]}, {"failures": [""]}, {"other": []}):
                        probe.return_value = malformed
                        self.assertTrue(call())


class TestsEvidenceValidatorTests(unittest.TestCase):
    def test_accepts_real_creative_and_script_check_evidence(self) -> None:
        for evidence in (
            "35 captured stills, 0 console and contract errors, 14/14 exact sampled frames",
            "node tools/choreo-check.mjs -> 0 finding(s)",
            "node _shots/p13/tools/verify13.cjs --scene alley --play -> failed []",
            "check: node tools/shot.cjs --out out; result: 35 captured stills, 0 console and contract errors, 14/14 exact sampled frames",
            "python3 scripts/verify_rig.py --strict -> exit 0",
            "bash tools/smoke_render.sh -> 12 checks passed",
            "verification: failed []",
            "check: zero console failures",
            "audit: 0 findings",
            "1/1 tests passed",
            "14/14 frames",
            "7 animations exported",
            "node tools/check.mjs passed",
            "python3 scripts/verify_rig.py --strict passed",
            "./tools/smoke_render.sh ok",
            "검증 0건 오류",
            "오류 0건",
            "실패 0건",
            "18 / 18 checks passed",
        ):
            with self.subTest(evidence=evidence):
                self.assertEqual([], validate_tests(evidence), evidence)

    def test_rejects_unfalsifiable_zero_run_and_failing_claims(self) -> None:
        for evidence in (
            "tests ran",
            "looks good",
            "verified",
            "tests passed",
            "all tests pass",
            "unit tests green",
            "tests passed on release 26/09",
            "test; passed",
            "tests pass 3 times",
            "tests passed in 5 seconds",
            "tests pass, see PR 12 review",
            "verified 2 things",
            "checked 1 thing",
            "passed 1 time",
            "tests passed on 2 machines",
            "tests passed 0/0",
            "0/5 passed",
            "3/3",
            "14/14 seconds",
            "14/14 times",
            "1/1 pr",
            "frames 3/3",
            "tests passed 1/1",
            "1/2 passed",
            "0 console errors (page never loaded)",
            "0 failures because nothing ran",
            "0 errors (page not loaded)",
            "0 failures (tests did not run)",
            "tests passed 5/5 but 2 skipped",
            "0 failures (skipped)",
            "검증 2건 오류",
            "오류 1건",
            "tests passed, 0 run",
            "ran tests, 0 tests run",
            "verified, 0 problems",
            "ran ./foo.sh",
            "tests pass node a/b.js",
            "ran bash x/y.sh",
            "passed, sh a/b.c",
            "3 failures",
            "tests failed: 3 failures",
            "ran 5 tests, 2 failed",
            "pytest failed with 3 errors",
            "tests passed 2026-11-25",
            "tests passed v1 2",
        ):
            with self.subTest(evidence=evidence):
                self.assertTrue(validate_tests(evidence), evidence)

    def test_a_digit_after_a_path_word_is_not_an_exit_status(self):
        for path in ("src2", "/tmp/pf2tzrc3/tests", "lib/arc42"):
            evidence = f"python3 -m unittest discover {path}: 2 tests passed, exit 0"
            self.assertEqual([], validate_tests(evidence), evidence)
        # A path that ends in rc0 proves nothing about a result.
        self.assertTrue(validate_tests("checked the sources under src0"))
        for status in ("rc=1", "rc 2", "rc1", "my_rc=1", "testrc=3", "exit 1", "exit1",
                       "exit code 2", "returncode: 7", "exitstatus=4", "status 5"):
            evidence = f"python3 -m unittest discover src2: 2 tests passed, {status}"
            self.assertTrue(validate_tests(evidence), evidence)


if __name__ == "__main__":
    unittest.main()
