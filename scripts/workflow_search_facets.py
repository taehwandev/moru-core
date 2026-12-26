"""Natural-language query facets for Moru Core document search."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable


FACET_BOOST = 30

QUERY_FACETS: tuple[dict[str, object], ...] = (
    {
        "name": "code_cleanup",
        "patterns": (
            r"\b(refactor|cleanup|clean up|clean-up|simplify)\b",
            r"\bcode\b.*\b(clean|cleanup|simplify)\b",
            r"코드.*정리", r"리팩터", r"단순화",
        ),
        "terms": ("refactor", "cleanup", "simplification", "behavior-preserving", "ownership", "equivalence", "verification", "testing"),
        "docs": ("workflows/skills/refactor-cleanup/SKILL.md", "common/skills/refactoring/SKILL.md", "common/skills/code-structure-ownership/SKILL.md", "common/skills/testing/SKILL.md", "common/skills/verification-policy/SKILL.md"),
    },
    {
        "name": "change_review",
        "patterns": (
            r"\b(review|inspect|check|verify)\b.*\b(diff|changes?|patch|working tree|worktree|work)\b",
            r"\b(diff|changes?|patch|working tree|worktree)\b.*\b(review|inspect|check|verify)\b",
            r"변경사항.*(검토|확인|체크)", r"작업.*(검토|확인|체크)",
        ),
        "terms": ("review", "diff", "risk", "verification", "worktree", "commit readiness"),
        "docs": ("workflows/skills/review-and-commit/SKILL.md", "workflows/skills/multi-perspective-review/SKILL.md", "common/skills/code-review/SKILL.md", "common/skills/worktree-hygiene/SKILL.md", "common/skills/verification-policy/SKILL.md"),
    },
    {
        "name": "verification",
        "patterns": (r"\b(run|execute)\s+(tests?|checks?)\b", r"\bverify\b.*\b(tests?|checks?)\b", r"\bverification\b", r"테스트.*(실행|검증|확인)", r"검증"),
        "terms": ("testing", "scenario", "verification", "evidence", "definition of done"),
        "docs": ("common/skills/testing/SKILL.md", "common/skills/scenario-driven-testing/SKILL.md", "common/skills/verification-policy/SKILL.md", "common/skills/definition-of-done/SKILL.md"),
    },
    {
        "name": "android_compose_ui",
        "patterns": (
            r"\bandroid\b.*\b(screen|screens|ui|layout|list|lists|favorite|favorites|navigation|tab|compose)\b",
            r"\bcompose\b.*\b(screen|screens|ui|layout|list|lists|favorite|favorites)\b",
            r"(안드로이드|android).*(화면|목록|리스트|즐겨찾기|탭|네비|내비|컴포즈)",
            r"(compose|컴포즈).*(screen|ui|화면|작성|구성|구현)",
        ),
        "terms": ("android", "compose", "screen", "state", "viewmodel", "ui", "preview", "performance"),
        "docs": (
            "platforms/android/skills/android-compose-ui/SKILL.md", "platforms/android/skills/android-module-structure/SKILL.md",
            "platforms/android/skills/android-viewmodel-state/SKILL.md", "platforms/android/skills/android-state-data/SKILL.md",
            "platforms/android/skills/android-review/SKILL.md", "platforms/android/skills/android-external-skill-source-coverage/SKILL.md",
            "platforms/android/skills/source-coverage/references/compose-performance-source-map.md",
        ),
    },
    {
        "name": "web_service_rn_python",
        "patterns": (
            r"(?=.*\b(react native|rn|expo)\b)(?=.*\b(python|fastapi|pydantic|starlette)\b)(?=.*\b(web\s*service|api|backend|server|endpoint|skill|skills|pack|card)\b)",
            r"(?=.*(?:리액트\s*네이티브|리액트네이티브|엑스포|(?<![A-Za-z0-9_])(?:RN|Expo)(?![A-Za-z0-9_])))(?=.*(?:파이썬|패스트api|(?<![A-Za-z0-9_])(?:Python|FastAPI)(?![A-Za-z0-9_])))(?=.*(?:웹\s*서비스|웹서비스|백엔드|서버|엔드포인트|스킬|카드|팩|(?<![A-Za-z0-9_])(?:API|pack)(?![A-Za-z0-9_])))",
        ),
        "terms": ("react", "react native", "python", "fastapi", "web service", "api", "branch router", "source map"),
        "docs": (
            "common/skills/web-service-rn-python/SKILL.md",
            "platforms/react-native/skills/react-native-app/SKILL.md",
            "platforms/python/skills/python-web-service/SKILL.md",
            "platforms/web/skills/web-react-ui/SKILL.md",
            "platforms/server/skills/server-api-implementation/SKILL.md",
        ),
    },
    {
        "name": "react_rn_external_skill_source_coverage",
        "patterns": (
            r"(?=.*\b(react native|rn|expo|react)\b)(?=.*\b(external skills?|agent skills?|skill bundle|source coverage|source manifest|skill snapshot)\b)",
            r"(?=.*(?:리액트\s*네이티브|리액트네이티브|리액트|엑스포|(?<![A-Za-z0-9_])(?:RN|React|Expo)(?![A-Za-z0-9_])))(?=.*(?:외부\s*스킬|에이전트\s*스킬|스킬\s*번들|스킬\s*문서|소스\s*커버리지|소스\s*매니페스트|최신\s*스킬))",
        ),
        "terms": ("react", "react native", "external skills", "source coverage", "source manifest", "snapshot", "no omission"),
        "docs": (
            "common/skills/react-rn-external-skill-source-coverage/SKILL.md",
            "platforms/web/skills/web-react-ui/SKILL.md",
            "platforms/react-native/skills/react-native-app/SKILL.md",
        ),
    },
    {
        "name": "ui_feature",
        "patterns": (
            r"\b(screen|screens|ui|layout|list|lists|favorite|favorites|navigation|tab|page|component)\b.*\b(build|create|implement|design|add|make)\b",
            r"\b(build|create|implement|design|add|make)\b.*\b(screen|screens|ui|layout|list|lists|favorite|favorites|navigation|tab|page|component)\b",
            r"(화면|목록|리스트|즐겨찾기|탭|네비|내비).*(구성|구현|만들|작성|추가|짜줘)",
            r"(첫|1|one).*화면.*(두|2|two).*화면",
        ),
        "terms": ("ui", "screen", "state", "structure", "review", "visual verification", "performance"),
        "docs": ("common/skills/ui-visual-verification/SKILL.md", "common/skills/performance-verification/SKILL.md", "platforms/web/skills/web-react-ui/SKILL.md", "platforms/web/skills/web-state-data/SKILL.md", "platforms/flutter/skills/flutter-widget-ui/SKILL.md", "platforms/ios/skills/ios-swiftui-ui/SKILL.md", "platforms/kmp/skills/kmp-compose-ui/SKILL.md", "platforms/application/skills/application-command-ui/SKILL.md"),
    },
    {
        "name": "skill_docs",
        "patterns": (
            r"\b(skill cards?|skill docs?|skill anatomy|agent skills?|skill bundles?|SKILL\.md|references?)\b",
            r"\b(source[- ]of[- ]truth|duplicate|dedupe|fragmented|misplaced|canonical)\b.*\b(skills?|docs?|documents?|references?)\b",
            r"스킬\s*문서",
            r"스킬\s*카드",
            r"(스킬|references?|레퍼런스).*(구조|폴더|중복|파편|위치|source-of-truth)",
        ),
        "terms": ("skill", "card", "bundle", "references", "canonical", "duplicate", "anatomy", "progressive disclosure", "source"),
        "docs": (
            "common/skills/agent-skill-card-anatomy/SKILL.md",
            "docs/skills/moru-skill-bundle-migration/SKILL.md",
            "workflows/skills/documentation-update/SKILL.md",
            "common/skills/source-driven-development/SKILL.md",
        ),
    },
    {
        "name": "natural_language_doc_routing",
        "patterns": (
            r"\b(natural language|semantic|document routing|doc routing|doc-route|route docs|required docs|hook|hooks?)\b",
            r"\b(search|retrieval)\b.*\b(docs?|documents?|skills?)\b",
            r"(자연어|의미).*(검색|문서|라우팅)",
            r"(문서|스킬).*(검색|라우팅|불러|읽)",
            r"(훅|hook).*(문서|검색|읽)",
        ),
        "terms": ("workflow", "routing", "required docs", "reference docs", "source-driven", "task intake", "skill card"),
        "docs": ("workflows/skills/scripted-agent-workflow/SKILL.md", "workflows/skills/agent-task-lifecycle/SKILL.md", "common/skills/task-intake-effort-routing/SKILL.md", "common/skills/source-driven-development/SKILL.md", "common/skills/agent-skill-card-anatomy/SKILL.md", "common/skills/tool-failure-recovery/SKILL.md"),
    },
)


_BUILTIN_FACETS = QUERY_FACETS
_COMPOUND = {"web_service_rn_python": "stack", "react_rn_external_skill_source_coverage": "coverage"}


def query_terms(query: str) -> tuple[list[str], list[str], list[str], dict[str, int]]:
    raw, expanded, names, groups, scores = _query_plan(query)
    return raw, expanded, names, facet_boosts(groups) if scores is None else scores


def query_groups(query: str) -> tuple[list[str], list[str], list[str], list[tuple[int, set[str]]]]:
    return _query_plan(query)[:4]


def _query_plan(query: str):
    normalized = " ".join(query.strip().split())
    compound = (QUERY_FACETS is _BUILTIN_FACETS and normalized.isascii() and len(normalized) <= 8192
                and re.search(r"\b(react|rn|expo)\b", normalized, re.I))
    expansions: list[str] = []
    matched_facets: list[str] = []
    rows = []
    candidates = []
    slots = {}
    groups = []

    for facet in QUERY_FACETS:
        patterns = tuple(str(pattern) for pattern in facet.get("patterns", ()))
        matched = any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)
        if not matched and not (compound and facet["name"] in _COMPOUND):
            continue
        name = str(facet["name"])
        docs = facet_docs(name)
        terms = [str(term) for term in facet.get("terms", ())]
        if compound:
            members = [slots.setdefault(doc, len(slots)) for doc in docs]
            rows.append([_COMPOUND.get(name, "matched"), " ".join(terms), members])
            candidates.append((name, docs, matched))
        if matched:
            matched_facets.append(name)
            groups.append((FACET_BOOST, docs))
            expansions.extend(terms)
    expanded = " ".join(expansions)
    if compound:
        plan = _native_facets(normalized, expanded, rows, candidates)
        if plan is not None:
            return plan
        terms = None
    else:
        terms = _native_terms(normalized, expanded)
    raw_terms, expanded_terms = terms if terms is not None else (tokenize(normalized), tokenize(expanded))
    return raw_terms, expanded_terms, matched_facets, groups, None


def _native_facets(raw, expanded, rows, candidates):
    """Verify ordinals, weights and both term groups together before using any projection."""
    try:
        from support.native_probe_transport import NativeProbe

        if not NativeProbe.available():
            return None
        reply = NativeProbe.request("--workflow-query-probe", "match-query-facets", {
            "raw": raw, "rows": rows, "weight": FACET_BOOST})
    except (ImportError, OSError, RuntimeError, ValueError, TypeError):
        return None
    if type(reply) is not dict or set(reply) != {"matched", "scores", "terms"}:
        return None
    for key in ("matched", "scores"):
        if type(reply[key]) is not list or any(type(i) is not int for i in reply[key]):
            return None
    if reply["matched"] != [i for i, (_, _, hit) in enumerate(candidates) if hit]:
        return None
    names = [candidates[i][0] for i in reply["matched"]]
    groups = [(FACET_BOOST, candidates[i][1]) for i in reply["matched"]]
    expected = facet_boosts(groups)
    if reply["scores"] != list(expected.values()):
        return None
    terms = _checked_terms(raw, expanded, reply["terms"])
    if terms is not None:
        return (*terms, names, groups, dict(zip(expected, reply["scores"])))
    return None


_SEPARATORS = str.maketrans(",/|()", "     ")


def _native_terms(raw: str, expanded: str) -> tuple[list[str], list[str]] | None:
    """Keep raw and expanded order independent: the scorer weights them differently."""
    if not (raw or expanded) or len(raw) + len(expanded) > 32768:
        return None
    try:
        from support.native_probe_transport import NativeProbe

        if not NativeProbe.available() or len(raw.encode()) + len(expanded.encode()) > 32768:
            return None
        reply = NativeProbe.request("--workflow-query-probe", "normalize-query-terms", {
            "raw": raw, "expanded": expanded, "unicode_version": unicodedata.unidata_version})
    except (ImportError, OSError, RuntimeError, ValueError, TypeError):
        return None
    return _checked_terms(raw, expanded, reply)


def _checked_terms(raw, expanded, reply):
    if type(reply) is not dict or set(reply) != {"raw", "expanded"}:
        return None
    for key, source in (("raw", raw), ("expanded", expanded)):
        # Replay first occurrences, including contextual lowercase, without trusting
        # a reordered, truncated or cross-group reply to change result scores.
        words = source.translate(_SEPARATORS).split()
        if type(reply[key]) is not list or reply[key] != list(dict.fromkeys(map(str.lower, words))):
            return None
    return reply["raw"], reply["expanded"]


def facet_boosts(groups: Iterable[tuple[int, set[str]]]) -> dict[str, int]:
    doc_boosts: dict[str, int] = {}
    for weight, paths in groups:
        for doc in paths:
            doc_boosts[doc] = doc_boosts.get(doc, 0) + weight
    return doc_boosts


def facet_docs(name: str) -> set[str]:
    for facet in QUERY_FACETS:
        if facet.get("name") == name:
            return {str(doc) for doc in facet.get("docs", ())}
    return set()


def tokenize(text: str) -> list[str]:
    return dedupe(t.lower() for t in re.split(r"[\s,/|()]+", text.strip()) if t)


def dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result
