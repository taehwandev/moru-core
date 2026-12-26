"""Conservative document-platform hints, never intake or action authority."""

from __future__ import annotations

from pathlib import Path
import re

from support.native_probe_transport import NativeProbe


_NAMES = {
    "android": r"(?<![\w/])(?:android|안드로이드)(?![a-z_/])",
    "ios": r"(?<![\w/])(?:ios|아이오에스)(?![a-z_/])",
    "swift": r"(?<![\w/])(?:swift|스위프트|macos|mac os|맥os)(?![a-z_/])",
    "kmp": r"(?<![\w/])(?:kmp|kotlin multiplatform)(?![a-z_/])",
    "flutter": r"(?<![\w/])(?:flutter|플러터)(?![a-z_/])",
    "web": r"(?<![\w/])(?:web|웹)(?![a-z_/])",
}
_SCOPE = (
    r"\s*(?:의\s*|에서\s*)?"
    r"(?:앱|코드|모듈|패키지|타겟|프로젝트|서비스|"
    r"app\b|code\b|module\b|package\b|target\b|project\b|service\b)"
)
_UNCERTAIN = r"\b(?:maybe|perhaps|possibly|whether)\b|일지도|인지\s*(?:모르|불명)|아마"
_NEGATIVE = (
    r"\b(?:not|no|never|don't|unrelated|exclude|excluding|except|without)\b|"
    r"아니|제외|무관|관련\s*없|말고|않|금지|하지\s*마|건드리지\s*마"
)
_BEHAVIOR_PRESERVATION = (
    r"\bwithout\s+changing\s+(?:the\s+)?(?:existing\s+)?behaviou?r\b|"
    r"(?:기존\s*)?동작(?:은|을)?\s*바꾸지\s*않고"
)


def infer_platform(request: str, continuation_scope: str = "") -> str | None:
    """Select only one explicitly scoped platform, abstaining on mixed targets.

    This does not inspect repository names, paths, or classification evidence.
    Continuation can supply a document topic only; the caller must validate
    current intake independently before using this hint.
    """
    text = f"{request}\n{continuation_scope}".lower()
    mentions = [platform for platform, name in _NAMES.items() if re.search(name, text)]
    if not mentions:
        return None
    # Mixed targets always abstain, so only a single candidate needs clause scans.
    scoped = excluded = uncertain = False
    if len(mentions) == 1:
        name = _NAMES[mentions[0]]
        scoped = bool(re.search(name + _SCOPE, text))
        for clause in re.split(r"[.!?;\n]", text):
            if not re.search(name, clause):
                continue
            # Behavior preservation alone does not exclude the named platform.
            scope_clause = re.sub(_BEHAVIOR_PRESERVATION, "", clause)
            excluded = bool(re.search(_NEGATIVE, scope_clause))
            uncertain = bool(re.search(_UNCERTAIN, scope_clause))
            if excluded or uncertain:
                break

    expected = mentions[0] if len(mentions) == 1 and scoped and not (excluded or uncertain) else None
    reply = NativeProbe.request("--completion-probe", "workflow-platform-hint", {
        "mentions": mentions, "scoped": scoped, "excluded": excluded, "uncertain": uncertain,
    })
    if type(reply) is dict and reply == {"platform": expected}:
        return reply["platform"]
    return expected


_KMP_DIRECT_LAYOUTS = ("shared/src/commonMain", "composeApp/src/commonMain")
_KMP_NESTED_LAYOUTS = (
    "shared/*/src/commonMain",
    "shared/*/*/src/commonMain",
    "shared/*/*/*/src/commonMain",
    "shared/*/*/*/*/src/commonMain",
)


def infer_project_platform(project_root: Path | None) -> str | None:
    """Detect KMP repositories from bounded Gradle + commonMain markers.

    Used only as a fallback when neither --platform nor explicit request text
    selected a single platform, so KMP repos still route kmp skills on generic
    or Android+iOS requests.
    """
    if project_root is None or not project_root.is_dir():
        return None
    has_gradle = (
        (project_root / "settings.gradle.kts").is_file()
        or (project_root / "settings.gradle").is_file()
    )
    if not has_gradle:
        return None
    if any((project_root / direct).is_dir() for direct in _KMP_DIRECT_LAYOUTS):
        return "kmp"
    if not (project_root / "shared").is_dir():
        return None
    if project_root.is_absolute():
        reply = NativeProbe.request("--workflow-query-probe", "kmp-project-nested-layout", {
            "root": str(project_root),
        })
        if reply is not None and set(reply) == {"found"} and type(reply["found"]) is bool:
            return "kmp" if reply["found"] else None
    for pattern in _KMP_NESTED_LAYOUTS:
        if any(path.is_dir() for path in project_root.glob(pattern)):
            return "kmp"
    return None
