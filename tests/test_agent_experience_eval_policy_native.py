"""Focused parity, negative-control, and fallback tests for agent_experience_eval native policy probes."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_experience_eval as evaluator  # noqa: E402
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402

SHA_A = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


class AgentExperienceEvalPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_experience_eval_policy_ops(self) -> None:
        expected = {
            "experience-eval-differences",
            "experience-eval-totals",
            "experience-eval-cli-parse",
            "experience-eval-validate-observation",
            "experience-eval-validate-report-packet",
            "experience-eval-classify-report",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_difference_batch_keeps_sorted_ids_and_excludes_listing_totals(self):
        op = "experience-eval-differences"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        observations = [
            ({"id": "one", "category": "listing", "expected_relevant": []}, [], ["b"], ["한"]),
            ({"id": "two", "category": "retrieval", "expected_relevant": ["e", "a", "c"]},
             ["private"], ["d", "c", "b"], ["private", "x", "y"]),
        ]
        reference = evaluator._python_metrics(observations)
        totals = {"retrieval_case_count": 1, "total_payload_characters": 10, "metrics": {
            "payload_characters": 9, "misses": 2, "irrelevant_selections": 2,
            "expected": 3, "rendered": 3, "relevant_rendered": 1,
        }}
        valid = {"totals": totals, "differences": [[[1], []], [[1, 3], [0, 4]]]}
        for reply in (valid, None, FileNotFoundError(), dict(valid, extra=True),
                      dict(valid, totals=dict(totals, retrieval_case_count=True)),
                      dict(valid, differences=[[[True], []], [[1, 3], [0, 4]]]),
                      dict(valid, differences=[[[1], []], [[3, 1], [0, 4]]])):
            with (mock.patch.object(NativeProbe, "available", return_value=True),
                  mock.patch.object(evaluator, "_python_metrics", return_value=reference),
                  mock.patch.object(NativeProbe, "request", side_effect=[None, reply]) as probe):
                actual = evaluator._native_metrics(iter(observations))
            self.assertEqual(json.dumps(reference), json.dumps(actual))
            self.assertEqual(actual is reference, reply is not valid)
            probe.assert_called_with("--completion-probe", op, {
                "rows": [[True, [1], [], 1], [False, [3, 2, 1], [4, 0, 2], 9]],
            })

    def test_compact_totals_after_decline_keep_listing_and_retrieval_separate(self):
        op = "experience-eval-totals"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        observations = [
            ({"id": "one", "category": "listing", "expected_relevant": []}, [], ["a"], ["한🙂"]),
            ({"id": "two", "category": "retrieval", "expected_relevant": ["a", "b"]},
             ["a", "c"], ["a", "c"], ["private", "x"]),
        ]
        expected = evaluator._python_metrics(observations)
        totals = {"retrieval_case_count": 1, "total_payload_characters": 10, "metrics": {
            "payload_characters": 8, "misses": 1, "irrelevant_selections": 1,
            "expected": 2, "rendered": 2, "relevant_rendered": 1,
        }}
        for reply in (totals, None, OSError(), dict(totals, retrieval_case_count=True),
                      dict(totals, extra=True), dict(totals, metrics=dict(totals["metrics"], misses=0))):
            with mock.patch.object(NativeProbe, "available", return_value=True), mock.patch.object(
                NativeProbe, "request", side_effect=[None, reply]
            ) as request:
                actual = evaluator._native_metrics(iter(observations))
                self.assertEqual(json.dumps(expected), json.dumps(actual))
                request.assert_called_with("--completion-probe", op, {
                    "rows": [[True, 0, 1, 0, 2], [False, 1, 2, 2, 8]],
                })

    def test_absent_launcher_and_oversized_totals_keep_python_reference(self):
        row = ({"id": "empty", "category": "retrieval", "expected_relevant": []}, [], [], [])
        with mock.patch.object(NativeProbe, "available", return_value=False), mock.patch.object(
            NativeProbe, "request"
        ) as request:
            result = evaluator._native_metrics([row])
            self.assertIsNone(result["metrics"]["precision"])
            self.assertIsNone(result["metrics"]["recall"])
            with mock.patch.object(NativeProbe, "available", return_value=True):
                large = evaluator._python_metrics([row] * 4097)
                self.assertIs(large, evaluator._compact_totals(large))
            request.assert_not_called()

    def test_cli_parse_covers_prefixes_dash_values_ambiguity_errors_and_forgeries(self) -> None:
        cases = [
            ([], False, "run", True),
            (["--f", "old.json", "--fix=-2", "--e=/hist"], False, "run", False),
            (["--fixture", "-.5"], False, "run", True),
            (["--hel", "--", "--=x"], True, "help", None),
            (["--help", "--=x"], True, "ambiguous_option", None),
            (["--help", "--=x"], False, "help", None),
            (["--fi"], False, "missing_value", None),
            (["--unsupported"], False, "unrecognized_option", None),
        ]
        for argv, prescan, action, default_engine in cases:
            with self.subTest(argv=argv, prescan=prescan):
                expected = evaluator._parse_cli_policy_python(argv, "/repo/scripts", "/repo/fixture.json", prescan)
                self.assertEqual((expected["action"], expected["use_default_engine"]), (action, default_engine))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(
                        evaluator._parse_cli_policy(argv, default_engine_root="/repo/scripts",
                                                    default_fixture="/repo/fixture.json",
                                                    prescan_ambiguity=prescan),
                        expected,
                    )
                req.assert_called_once_with("--completion-probe", "experience-eval-cli-parse", {
                    "argv": argv, "default_engine_root": "/repo/scripts",
                    "default_fixture": "/repo/fixture.json", "prescan_ambiguity": prescan,
                })

        forged = {"status": "ok", "action": "run", "engine_root": "/repo/scripts",
                  "fixture": "/repo/fixture.json", "use_default_engine": True, "error": None}
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=forged)):
            res = evaluator._parse_cli_policy(["--unsupported"], default_engine_root="/repo/scripts",
                                              default_fixture="/repo/fixture.json")
            self.assertEqual(res["action"], "unrecognized_option")

    def test_validate_observation_prioritizes_duplicates_and_wires_observe(self) -> None:
        for rendered, ok, err in (
            (["a"], True, None),
            (["z", "z"], False, "engine rendered duplicate ids"),
            (["b"], False, "engine rendered an unknown fixture id"),
        ):
            with self.subTest(rendered=rendered):
                expected = evaluator._validate_observation_policy_python(["a"], rendered)
                self.assertEqual((expected["valid"], expected["error"]), (ok, err))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"valid": not ok, "error": None,
                                                                              "duplicate_ids": [], "unknown_ids": []}) as req):
                    self.assertEqual(evaluator._validate_observation_policy(["a"], rendered), expected)
                req.assert_called_once_with("--completion-probe", "experience-eval-validate-observation",
                                            {"record_ids": ["a"], "rendered_ids": rendered})

        engine = SimpleNamespace(
            _recall=lambda *a, **kw: [{"id": "a"}],
            recall_lines=lambda *a, **kw: ['- {"id": "a"}', '- {"id": "a"}'],
        )
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=None) as req,
              self.assertRaisesRegex(ValueError, "engine rendered duplicate ids")):
            list(evaluator._observe(engine, [{"id": "c1", "expected_relevant": ["a"]}], ROOT, [{"id": "a"}], native=True))
        req.assert_called_once_with("--completion-probe", "experience-eval-validate-observation",
                                    {"record_ids": ["a"], "rendered_ids": ["a", "a"]})

    def test_validate_report_packet_covers_metrics_provenance_and_packets(self) -> None:
        report_text = json.dumps({
            "synthetic": True, "evaluation_date": "2026-12-26", "case_count": 2,
            "cases": [{"id": "mixed"}, {"id": "목록"}],
            "inputs": {
                "engine": {"path": "/repo/scripts/agent_project_memory.py", "sha256": SHA_A},
                "fixture": {"path": "/tmp/custom.json", "sha256": SHA_A},
            },
        })
        cases = [
            ("metrics_response", {"expected_count": 1, "result": {
                "case_count": 1, "retrieval_case_count": 1, "total_payload_characters": 5,
                "metrics": {}, "cases": [{"id": "c1"}],
            }}, True, None),
            ("metrics_response", {"expected_count": 2, "result": {
                "case_count": 1, "retrieval_case_count": 1, "total_payload_characters": 5,
                "metrics": {}, "cases": [{"id": "c1"}],
            }}, False, "case_count_mismatch"),
            ("input_provenance", {"result": {
                "engine": {"path": "/abs/e.py", "sha256": SHA_A},
                "fixture": {"path": "rel/f.json", "sha256": SHA_A},
            }}, False, "invalid_entry"),
            ("report_packet", {
                "today": "2026-12-26", "observed_today": "2026-12-26",
                "expected_fixture_path": "/tmp/custom.json",
                "expected_engine_path": "/repo/scripts/agent_project_memory.py",
                "expected_ids": None, "custom_fixture": True,
                "result": {"text": report_text, "case_count": 2, "evaluation_date": "2026-12-26",
                           "case_ids": ["mixed", "목록"]},
            }, True, None),
            ("report_packet", {
                "today": "2026-12-26", "observed_today": "2026-12-26",
                "expected_fixture_path": "/tmp/custom.json",
                "expected_engine_path": "/repo/scripts/agent_project_memory.py",
                "expected_ids": None, "custom_fixture": True,
                "result": {"text": report_text, "case_count": 2, "evaluation_date": "2026-12-26",
                           "case_ids": ["목록", "mixed"]},
            }, False, "case_order_mismatch"),
        ]
        for mode, payload, expected_ok, reason in cases:
            with self.subTest(mode=mode, reason=reason):
                expected = evaluator._validate_report_packet_policy_python(mode, payload)
                self.assertEqual((expected["valid"], expected["reason"]), (expected_ok, reason))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"valid": not expected_ok, "reason": None}) as req):
                    self.assertEqual(evaluator._validate_report_packet_policy(mode, payload), expected)
                req.assert_called_once_with("--completion-probe", "experience-eval-validate-report-packet",
                                            {"mode": mode, **payload})

    def test_classify_report_handles_real_fixture_verdicts_and_edge_states(self) -> None:
        fixture = evaluator.load_fixture(evaluator.DEFAULT_FIXTURE)
        engine = evaluator.load_engine(SCRIPTS)
        report = evaluator.evaluate(engine, fixture, ROOT, native=False)
        classified = evaluator._classify_report_policy(report, native=False)
        self.assertEqual(classified["case_count"], len(fixture["cases"]))
        self.assertEqual(set(classified["limitation_case_ids"]), {"generic_overlap", "zero_overlap_paraphrase"})

        for sample, status in (
            ({"case_count": 1, "retrieval_case_count": 0,
              "metrics": {"irrelevant_selections": 0, "misses": 0, "precision": None, "recall": None},
              "cases": [{"id": "l1", "category": "listing", "irrelevant_selections": 0, "misses": 0}]},
             "empty_retrieval"),
            ({"case_count": 1, "retrieval_case_count": 1,
              "metrics": {"irrelevant_selections": 0, "misses": 0, "precision": None, "recall": None},
              "cases": [{"id": "u1", "category": "retrieval", "irrelevant_selections": 0, "misses": 0}]},
             "unknown_denominators"),
            ({"case_count": 1, "retrieval_case_count": 1,
              "metrics": {"irrelevant_selections": 0, "misses": 0, "precision": 1.0, "recall": 1.0},
              "cases": [{"id": "p1", "category": "retrieval", "irrelevant_selections": 0, "misses": 0}]},
             "perfect"),
        ):
            with self.subTest(status=status):
                expected = evaluator._classify_report_policy_python(sample)
                self.assertEqual(expected["overall_status"], status)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"overall_status": "forged"}) as req):
                    self.assertEqual(evaluator._classify_report_policy(sample), expected)
                req.assert_called_once_with("--completion-probe", "experience-eval-classify-report", sample)


if __name__ == "__main__":
    unittest.main()
