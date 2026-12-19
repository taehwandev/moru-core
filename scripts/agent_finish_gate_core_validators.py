"""Core finish gate evidence validators."""

from __future__ import annotations

from support.native_probe_transport import NativeProbe


_AMBIGUITY_GROUPS = (
    (
        "no blocker", "no blocking", "blockers resolved", "asked", "clarified", "assumption",
        "not ambiguous",
    ),
)
_ALIGNMENT_GROUPS = {
    "shared understanding": (
        "same understanding", "shared understanding", "aligned", "explicit goal", "confirmed fact",
        "같은 이해", "같이 이해", "명시된 목표", "확인된 사실",
    ),
    "possible differences": (
        "may differ", "different understanding", "could differ", "possible difference",
        "possible differences", "possible mismatch", "uncertain scope", "다를 수", "다른 이해", "불확실한 범위",
    ),
    "unsupported assumptions/unknowns or minimal blocker questions": (
        "assumption", "unknown", "unsupported", "no evidence", "default", "blocker question",
        "minimal question", "가정", "근거 없음", "미확인", "질문",
    ),
    "user-visible checkpoint": (
        "user-visible", "told the user", "told user", "presented to the user", "presented to user",
        "reported to the user", "reported to user", "asked the user", "asked user",
        "choice question", "choices presented", "presented choices", "confirmed with user",
        "shared with user", "sent to user", "before edits", "before editing",
        "사용자에게", "유저에게", "전달", "물어", "확인받",
        "수정 전", "작업 전",
    ),
}


def phrase_checks(evidence: dict[str, str]) -> dict:
    tables = {"ambiguity check": _AMBIGUITY_GROUPS, "alignment brief": tuple(_ALIGNMENT_GROUPS.values())}
    return {gate: {"text": evidence[gate].lower(), "groups": groups}
            for gate, groups in tables.items() if evidence.get(gate)}


def _missing_groups(operation: str, text: str, groups: tuple[tuple[str, ...], ...], result=None) -> list[int]:
    if result is None:
        result = NativeProbe.request("--completion-probe", operation, {"text": text, "groups": groups})
    if isinstance(result, dict) and set(result) == {"missing"}:
        missing = result["missing"]
        if (isinstance(missing, list)
                and all(type(index) is int and 0 <= index < len(groups) for index in missing)
                and missing == sorted(set(missing))):
            return missing
    return [index for index, phrases in enumerate(groups) if not any(phrase in text for phrase in phrases)]


def validate_ambiguity(evidence: str, *, receipt=None) -> list[str]:
    text = evidence.lower()
    if not text or not _missing_groups("finish-ambiguity-evidence", text, _AMBIGUITY_GROUPS, receipt):
        return []
    return [
        "ambiguity check evidence must state no blockers, blockers resolved, "
        "questions asked, clarified decisions, or explicit safe assumptions"
    ]


def validate_alignment_brief(evidence: str, *, receipt=None) -> list[str]:
    text = evidence.lower()
    if not text:
        return []
    missing = _missing_groups("finish-alignment-evidence", text, tuple(_ALIGNMENT_GROUPS.values()), receipt)
    if not missing:
        return []
    labels = tuple(_ALIGNMENT_GROUPS)
    return [
        "alignment brief evidence must state shared understanding, possible differences, "
        "unsupported assumptions/unknowns or minimal blocker questions, and the user-visible "
        "checkpoint before requirements analysis or modification work. Missing: "
        + "; ".join(labels[index] for index in missing)
    ]
