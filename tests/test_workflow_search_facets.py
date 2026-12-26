"""Regression tests for natural-language workflow search facets."""

from __future__ import annotations

import sys
import unittest
import unicodedata
from unittest.mock import patch
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from workflow_search_facets import query_terms
import workflow_search_facets as facets
from support.native_probe_transport import NativeProbe


COMBINED_FACET = "web_service_rn_python"
REACT_NATIVE_DOC = "platforms/react-native/skills/react-native-app/SKILL.md"
PYTHON_SERVICE_DOC = "platforms/python/skills/python-web-service/SKILL.md"
SERVER_API_DOC = "platforms/server/skills/server-api-implementation/SKILL.md"
COVERAGE_FACET = "react_rn_external_skill_source_coverage"
COVERAGE_DOC = "common/skills/react-rn-external-skill-source-coverage/SKILL.md"


class WorkflowSearchFacetTests(unittest.TestCase):
    def test_compound_facets_share_one_probe_and_preserve_overlapping_scores(self):
        cases = (
            ("RN Python API source manifest", [0, 1]),
            ("react native FastAPI webservice", [0]),
            ("Expo external skill", [1]),
            ("RN Python api_key", []),
            ("React Python API", []),
            ("React Native external skillset", []),
            ("React Native Python API source manifest refactor", [0, 1, 2]),
        )
        for query, matched in cases:
            with self.subTest(query=query), patch.object(NativeProbe, "available", return_value=False):
                raw, expanded, names, boosts = query_terms(query)
                reference = facets.query_groups(query)
            reply = {"matched": matched, "scores": list(boosts.values()),
                     "terms": {"raw": raw, "expanded": expanded}}
            with self.subTest(query=query), patch.object(NativeProbe, "available", return_value=True), patch.object(
                    NativeProbe, "request", return_value=reply) as probe, patch.object(
                    facets, "tokenize", side_effect=AssertionError("unexpected fallback")):
                self.assertEqual(query_terms(query), (raw, expanded, names, boosts))
                probe.assert_called_once()
                protocol, operation, body = probe.call_args.args
                self.assertEqual((protocol, operation), ("--workflow-query-probe", "match-query-facets"))
                self.assertEqual(body["weight"], 30)
                self.assertEqual(body["raw"], query)
                self.assertTrue(all(type(slot) is int for _, _, row in body["rows"] for slot in row))
                self.assertEqual(facets.query_groups(query), reference)
                if COMBINED_FACET in names and COVERAGE_FACET in names:
                    self.assertEqual(boosts[REACT_NATIVE_DOC], 60)

    def test_compound_decline_or_bad_scores_restore_the_whole_query(self):
        query = "RN Python API source manifest"
        with patch.object(NativeProbe, "available", return_value=False):
            expected = query_terms(query)
        valid = {"matched": [0, 1], "scores": list(expected[3].values()),
                 "terms": {"raw": expected[0], "expanded": expected[1]}}
        for reply in (None, OSError("missing"), {}, dict(valid, matched=[False, 1]),
                      dict(valid, matched=[1, 0]), dict(valid, matched=[0]), dict(valid, terms={}),
                      dict(valid, scores=[True] + valid["scores"][1:]),
                      dict(valid, scores=[999] + valid["scores"][1:])):
            with self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True), patch.object(
                    NativeProbe, "request", side_effect=[reply]) as probe, patch.object(
                    facets, "tokenize", wraps=facets.tokenize) as fallback:
                self.assertEqual(expected, query_terms(query))
                probe.assert_called_once()
                self.assertEqual(2, fallback.call_count)

    def test_unicode_stack_keeps_python_patterns(self):
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=None) as probe:
            self.assertIn(COMBINED_FACET, query_terms("RN 파이썬 웹 서비스")[2])
            self.assertEqual(probe.call_args.args[1], "normalize-query-terms")

    def test_native_terms_preserve_order_and_independent_facet_weights(self):
        catalog = (
            {"name": "one", "patterns": ("alpha",), "terms": ("ALPHA/B", "İ"), "docs": ("a.md",)},
            {"name": "two", "patterns": ("한글",), "terms": ("b|C", "Α"), "docs": ("a.md",)},
        )
        query = "  ALPHA,alpha\x1cΟΣ/Α|(한글)\u00a0İ A-B  "
        with patch.object(facets, "QUERY_FACETS", catalog), patch.object(NativeProbe, "available") as available:
            available.return_value = False
            expected = query_terms(query)
            self.assertEqual(expected, (["alpha", "ος", "α", "한글", "i\u0307", "a-b"],
                                        ["alpha", "b", "i\u0307", "c", "α"], ["one", "two"], {"a.md": 60}))
            available.return_value = True
            reply = {"raw": expected[0], "expanded": expected[1]}
            with patch.object(NativeProbe, "request", return_value=reply) as probe, patch.object(
                    facets, "tokenize", side_effect=AssertionError("unexpected fallback")):
                self.assertEqual(expected, query_terms(query))
                probe.assert_called_once_with("--workflow-query-probe", "normalize-query-terms", {
                    "raw": "ALPHA,alpha ΟΣ/Α|(한글) İ A-B", "expanded": "ALPHA/B İ b|C Α",
                    "unicode_version": unicodedata.unidata_version})

    def test_bad_or_declined_terms_restore_both_groups(self):
        with patch.object(NativeProbe, "available", return_value=False):
            expected = query_terms("Refactor / Cleanup")
        valid = {"raw": expected[0], "expanded": expected[1]}
        self.assertTrue(valid["expanded"])
        for reply in (None, OSError("missing"), {}, dict(valid, extra=1), dict(valid, expanded=[]),
                      dict(valid, raw=["cleanup", "refactor"]), dict(valid, raw=[False]),
                      dict(valid, raw=expected[0] * 2), dict(valid, expanded=expected[0])):
            with self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True), patch.object(
                    NativeProbe, "request", side_effect=[reply]), patch.object(facets, "tokenize", wraps=facets.tokenize) as local:
                self.assertEqual(expected, query_terms("Refactor / Cleanup"))
                self.assertEqual(2, local.call_count)

    def test_unsupported_queries_do_not_launch_a_probe(self):
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as probe:
            for query in ("", "\ud800", "한" * 11000, "x" * 32769):
                self.assertIsNone(facets._native_terms(query, ""))
            probe.assert_not_called()

    def test_single_runtime_requests_do_not_match_combined_stack(self) -> None:
        cases = (
            ("Fix a FastAPI endpoint", (REACT_NATIVE_DOC,)),
            ("Add a React Native screen", (PYTHON_SERVICE_DOC, SERVER_API_DOC)),
            ("Create a Python export API schema", (REACT_NATIVE_DOC,)),
        )

        for request, unrelated_docs in cases:
            with self.subTest(request=request):
                _, _, facets, boosts = query_terms(request)
                self.assertNotIn(COMBINED_FACET, facets)
                for doc in unrelated_docs:
                    self.assertNotIn(doc, boosts)

    def test_combined_runtime_stack_intent_matches_combined_facet(self) -> None:
        for request in (
            "Add a React Native client for the Python web service",
            "Create an RN React Python skill pack",
        ):
            with self.subTest(request=request):
                _, _, facets, boosts = query_terms(request)
                self.assertIn(COMBINED_FACET, facets)
                self.assertIn(REACT_NATIVE_DOC, boosts)
                self.assertIn(PYTHON_SERVICE_DOC, boosts)

    def test_external_react_rn_skill_snapshot_matches_coverage_facet(self) -> None:
        for request in (
            "Audit the React and React Native external skill source manifest",
            "리액트와 RN 외부 스킬 문서 최신 소스 커버리지를 확인해줘",
        ):
            with self.subTest(request=request):
                _, _, facets, boosts = query_terms(request)
                self.assertIn(COVERAGE_FACET, facets)
                self.assertIn(COVERAGE_DOC, boosts)

    def test_ordinary_react_work_does_not_match_coverage_facet(self) -> None:
        _, _, facets, boosts = query_terms("Add a React Native screen")

        self.assertNotIn(COVERAGE_FACET, facets)
        self.assertNotIn(COVERAGE_DOC, boosts)


if __name__ == "__main__":
    unittest.main()
