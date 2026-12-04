"""Deterministic format normalizers for compact start arguments (intent slug & decision-source aliases).

Owner: pure string-format normalization without widening route, effect, or approval authority.
Allowed imports: Python standard library only.
Forbidden imports: network, provider SDKs, subprocesses, approval/effect mutation.
Callers/tests: `agent-hook.py` compact start normalization, `tests/test_agent_input_normalizer.py`.
Verification: `python3 -m unittest tests.test_agent_input_normalizer`.
"""

from __future__ import annotations

import re

MAX_INTENT_SLUG_LEN = 40
_SAFE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_NON_SLUG_CHARS = re.compile(r"[^a-z0-9_-]+")
_MULTI_UNDERSCORE = re.compile(r"_+")

_DECISION_SOURCE_ALIASES = {
    "user": "request",
    "prompt": "conversation",
    "chat": "conversation",
    "file": "repo",
    "code": "repo",
    "git": "repo",
}


def coerce_safe_intent_slug(raw: str) -> tuple[str, str | None]:
    """Normalize a slug-like `--intent` value into `^[a-z][a-z0-9_-]{1,40}$`.

    Returns `(normalized_slug, note)`. If `raw` is empty, already valid, or a multi-word
    natural-language sentence (which must still be rejected as prose, not a slug), returns
    it unchanged with `note=None`.
    """
    text = str(raw or "").strip()
    if not text:
        return "", None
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
    canonical = _DECISION_SOURCE_ALIASES.get(prefix.strip().lower())
    if not canonical or not rest.strip():
        return text, None
    normalized = f"{canonical}:{rest.strip()}"
    return normalized, f"decision-source alias normalized `{prefix.strip()}:` -> `{canonical}:`"
