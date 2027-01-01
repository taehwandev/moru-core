"""Declared current-failure verdicts in finish test-gate evidence.

owner: tests-gate failure verdict grammar; allowed imports: re;
forbidden imports: gate validators, filesystem, lifecycle state;
callers/tests: agent_finish_gate_doc_test_validators.failing_verdict_failures,
tests/test_finish_test_gate_fail_verdict.py;
verification: python3 -m unittest tests/test_finish_test_gate_fail_verdict.py
"""

from __future__ import annotations

import re


# A verdict written where the outcome belongs decides the record; counts such as
# "0 failed" elsewhere cannot overturn it. The verdict opens a clause, optionally
# behind a check-name/version subject. Only subject words are skipped, so
# "previous suite FAIL" stays history. "failed: 0" and "실패: 0" stay counts.
# Mirrored by finish_test_gate_verdict.rs.
_VERDICT_BOUNDARY_RE = re.compile(
    r"^|[;,\n(!?|—–→]|\.(?=\s)|\s-(?=\s)|->|=>|\bresult\s*[:=]|\b(?:and|but|yet|however)\b"
)
_VERDICT_DECOR = r"[\s*_`'\"\[\]🐱🔴]*"
_VERDICT_SUBJECT = (
    r"(?:(?:module|모듈)(?:\s+(?!(?:failed|fail|실패|suite|module|모듈)(?![\w]))[\w.-]+)?"
    r"|(?:python|py|v)?[0-9]+(?:\.[0-9]+)+"
    r"|[\w.-]*/[\w./-]*(?:::[\w-]+)*"
    r"|[\w-]+\.(?:py|rs|ts|tsx|js|mjs|kt|swift|sh)"
    r"|pytest|unittest|jest|vitest|mocha|rspec|phpunit|cargo|gradlew|gradle|xcodebuild"
    r"|swift|go|npm|yarn|pnpm|mvn|make|ruff|mypy|tsc|eslint|detekt|ktlint|vibeguard"
    r"|python|py[0-9]+|rust|node|kotlin|native|ci|precheck|suites|suite|tests|test"
    r"|checks|check|run|build|lint|smoke|unit|integration|regression|e2e|full|whole"
    r"|entire|overall|final|current|results|result|status|verdict|outcome"
    r"|테스트|검사|스위트|빌드|전체|최종|결과|판정)(?![\w/-])"
)
_VERDICT_TAIL_RE = re.compile(
    _VERDICT_DECOR
    + r"(?:" + _VERDICT_SUBJECT + _VERDICT_DECOR + r"(?:[:=]" + _VERDICT_DECOR + r")?)*"
    r"(?:failed|fail|실패)"
    r"(?=[*`]*\s*(?:[:(\[\])—–!;,.1-9]|-\s|$))"
    # A zero that opens "0 failed" belongs to that phrase, not to this label.
    r"(?![*`]*\s*[:(]?\s*(?:0(?!\d)(?!\s+(?:failed|failures?|errors?)\b)|\[\s*\]|none\b|없))"
)
_QUOTED_SPAN_RE = re.compile(
    r"(?<![a-z0-9_])([\"'`])(?:(?!\1)[^\n])*\1(?![a-z0-9_])|“[^”\n]*”|‘[^’\n]*’"
)
_INLINE_OUTCOME_RE = re.compile(r"\b(failed|exit_code)\s*=\s*([^\s;,]+)")


def declares_failure(evidence: str) -> bool:
    """True when the evidence states a current failure, whatever else it counts."""

    text = evidence.lower()
    spans = [match.span() for match in _QUOTED_SPAN_RE.finditer(text)]

    def quoted(index: int) -> bool:
        return any(start < index < end for start, end in spans)

    if any(
        not quoted(mark.start()) and _VERDICT_TAIL_RE.match(text, mark.end())
        for mark in _VERDICT_BOUNDARY_RE.finditer(text)
    ):
        return True
    # The latest inline value is the current one, even when separate structured
    # fields claim success: a rerun may follow a failure, never contradict it.
    latest = {
        match[1]: match[2]
        for match in _INLINE_OUTCOME_RE.finditer(text)
        if not quoted(match.start())
    }
    return any(re.match(r"0*[1-9]", value) for value in latest.values())
