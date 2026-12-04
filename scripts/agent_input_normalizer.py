"""Deterministic format normalizers for compact start arguments (intent slug & decision-source aliases).

Owner: pure string-format normalization without widening route, effect, or approval authority.
Allowed imports: Python standard library and `support.native_probe_transport`.
Forbidden imports: network, provider SDKs, subprocesses, approval/effect mutation.
Callers/tests: `agent-hook.py` compact start normalization, `tests/test_agent_input_normalizer.py`.
Verification: `python3 -m unittest tests.test_agent_input_normalizer`.
"""

from __future__ import annotations

import re

from support.native_probe_transport import NativeProbe

MAX_INTENT_SLUG_LEN = 40
MAX_NATIVE_SLUG_INPUT_LEN = 128
MAX_NATIVE_ALIAS_LEN = 32
_SAFE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_NON_SLUG_CHARS = re.compile(r"[^a-z0-9_-]+")
_MULTI_UNDERSCORE = re.compile(r"_+")
_NATIVE_SLUG_INPUT_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
_NATIVE_ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_DECISION_SOURCE_ALIASES = {
    "user": "request",
    "prompt": "conversation",
    "chat": "conversation",
    "file": "repo",
    "code": "repo",
    "git": "repo",
}
_CANONICAL_DECISION_SOURCES = frozenset(_DECISION_SOURCE_ALIASES.values())


def _native_coerce_intent_slug(raw: object, text: str) -> tuple[str, str | None] | None:
    if (
        not isinstance(raw, str)
        or not text
        or len(text) > MAX_NATIVE_SLUG_INPUT_LEN
        or not _NATIVE_SLUG_INPUT_RE.fullmatch(text)
    ):
        return None
    try:
        result = NativeProbe.request(
            "--completion-probe",
            "input-normalizer-intent-slug",
            {"text": text},
        )
    except (OSError, RuntimeError):
        return None
    if (
        result is None
        or set(result) != {"slug", "normalized"}
        or type(result["slug"]) is not str
        or type(result["normalized"]) is not bool
    ):
        return None
    slug = result["slug"]
    if result["normalized"]:
        if 2 <= len(slug) <= MAX_INTENT_SLUG_LEN and _SAFE_SLUG_RE.fullmatch(slug):
            return slug, f"intent slug normalized from `{text}` to `{slug}`"
        return None
    if slug == text or (slug == text.replace("-", "_") and _SAFE_SLUG_RE.fullmatch(slug)):
        return slug, None
    return None


def _native_decision_source_alias(
    raw: object,
    text: str,
    trimmed_prefix: str,
    trimmed_rest: str,
) -> tuple[str, str | None] | None:
    if (
        not isinstance(raw, str)
        or not trimmed_prefix
        or len(trimmed_prefix) > MAX_NATIVE_ALIAS_LEN
        or not _NATIVE_ALIAS_RE.fullmatch(trimmed_prefix)
    ):
        return None
    try:
        result = NativeProbe.request(
            "--completion-probe",
            "input-normalizer-decision-source-alias",
            {"alias": trimmed_prefix, "has_rest": bool(trimmed_rest)},
        )
    except (OSError, RuntimeError):
        return None
    if result is None or set(result) != {"canonical"}:
        return None
    canonical = result["canonical"]
    if canonical is None:
        return text, None
    if type(canonical) is str and canonical in _CANONICAL_DECISION_SOURCES and trimmed_rest:
        return (
            f"{canonical}:{trimmed_rest}",
            f"decision-source alias normalized `{trimmed_prefix}:` -> `{canonical}:`",
        )
    return None


def coerce_safe_intent_slug(raw: str) -> tuple[str, str | None]:
    """Normalize a slug-like `--intent` value into `^[a-z][a-z0-9_-]{1,40}$`.

    Returns `(normalized_slug, note)`. If `raw` is empty, already valid, or a multi-word
    natural-language sentence (which must still be rejected as prose, not a slug), returns
    it unchanged with `note=None`.
    """
    text = str(raw or "").strip()
    if not text:
        return "", None
    native = _native_coerce_intent_slug(raw, text)
    if native is not None:
        return native
    folded = text.replace("-", "_")
    if _SAFE_SLUG_RE.fullmatch(folded):
        return folded, None
    # Refuse to mask multi-word prose sentences (e.g. 4+ space-separated words) as slugs.
    if len(text.split()) >= 4:
        return text, None

    slug = text.lower().replace("-", "_").replace(" ", "_").replace("/", "_").replace(".", "_")
    slug = _NON_SLUG_CHARS.sub("_", slug)
    slug = _MULTI_UNDERSCORE.sub("_", slug).strip("_")
    if not slug:
        return text, None
    if not slug[0].isalpha():
        slug = f"task_{slug}"
    if len(slug) > MAX_INTENT_SLUG_LEN:
        slug = slug[:MAX_INTENT_SLUG_LEN].rstrip("_")
    if len(slug) < 2 or not _SAFE_SLUG_RE.fullmatch(slug):
        return text, None
    return slug, f"intent slug normalized from `{text}` to `{slug}`"


def normalize_decision_source_alias(raw: str) -> tuple[str, str | None]:
    """Map unambiguous `--decision-source` kind aliases while keeping invalid/assumed kinds rejected."""
    text = str(raw or "").strip()
    if ":" not in text:
        return text, None
    prefix, rest = text.split(":", 1)
    trimmed_prefix = prefix.strip()
    trimmed_rest = rest.strip()
    native = _native_decision_source_alias(raw, text, trimmed_prefix, trimmed_rest)
    if native is not None:
        return native
    canonical = _DECISION_SOURCE_ALIASES.get(trimmed_prefix.lower())
    if not canonical or not trimmed_rest:
        return text, None
    normalized = f"{canonical}:{trimmed_rest}"
    return normalized, f"decision-source alias normalized `{trimmed_prefix}:` -> `{canonical}:`"
