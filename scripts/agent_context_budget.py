"""Bound optional injected context while retaining its full local source.

owner: context size accounting; allowed imports: standard library;
forbidden imports: provider calls and workflow mutation; callers/tests:
agent_sub_run_preflight, agent_lead_keyword, test_agent_context_budget;
verification: python3 -m unittest discover -s tests -p test_agent_context_budget.py.
"""
from __future__ import annotations

import argparse
import codecs
import hashlib
import json
import os
import tempfile
from pathlib import Path

BRIEF_BYTES = 8192
LEAD_BYTES = 8192
DEFAULT_USAGE_BUDGET = {"totalTokens": 25_000_000, "modelCalls": 500}


def sub_run_budget(usage_budget: int | dict | None) -> dict:
    """Routing hints and brief size never raise the caller's usage limits."""
    limits = {**DEFAULT_USAGE_BUDGET, **(usage_budget if isinstance(usage_budget, dict) else
              {"totalTokens": usage_budget} if usage_budget is not None else {})}
    if any(type(limits[key]) is not int or limits[key] <= 0 for key in DEFAULT_USAGE_BUDGET):
        raise ValueError("budget must contain positive token and model call counts")
    return limits


def parse_usage_budget(value: str) -> dict:
    parts = value.split(":")
    if len(parts) not in (1, 2) or any(not part.isdecimal() or int(part) <= 0 for part in parts):
        raise argparse.ArgumentTypeError("budget must be TOKENS[:CALLS], both positive integers")
    if int(parts[0]) < 100_000:
        raise argparse.ArgumentTypeError("minimum 100,000 tokens. Use TOKENS[:CALLS], for example 5000000:200")
    return {**DEFAULT_USAGE_BUDGET, **dict(zip(("totalTokens", "modelCalls"), map(int, parts)))}


def measure(original: str, delivered: str) -> dict:
    return {"originalBytes": len(original.encode("utf-8")),
            "injectedBytes": len(delivered.encode("utf-8"))}


def bounded_context(text: str, directory: Path, limit: int) -> str:
    return bounded_context_with_usage(text, directory, limit)[0]


def bounded_context_with_usage(text: str, directory: Path, limit: int) -> tuple[str, dict[str, int]]:
    """Count the same UTF-8 bytes used for the source file and preview."""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, {"originalBytes": len(encoded), "injectedBytes": len(encoded)}
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(encoded).hexdigest() + ".txt")
    suffix = f"\n\n[Context abbreviated; read the full text at {path}]"
    suffix_bytes = len(suffix.encode("utf-8"))
    remaining = limit - suffix_bytes
    if remaining < 0:
        raise ValueError("context budget is smaller than the reference path")
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(encoded)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    # A non-final decode leaves a partial last code point unconsumed.
    preview, consumed = codecs.utf_8_decode(encoded[:remaining], "strict", False)
    return preview + suffix, {"originalBytes": len(encoded), "injectedBytes": consumed + suffix_bytes}


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure UTF-8 context bytes from a file")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    text = args.file.read_text(encoding="utf-8")
    print(json.dumps(measure(text, text)))


if __name__ == "__main__":
    main()
