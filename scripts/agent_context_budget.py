"""Bound optional injected context while retaining its full local source.

owner: context size accounting; allowed imports: standard library;
forbidden imports: provider calls and workflow mutation; callers/tests:
agent_sub_run_preflight, agent_lead_keyword, test_agent_context_budget;
verification: python3 -m unittest discover -s tests -p test_agent_context_budget.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

BRIEF_BYTES = 8192
LEAD_BYTES = 8192
DEFAULT_USAGE_BUDGET = {"totalTokens": 25_000_000, "modelCalls": 500}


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
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(encoded).hexdigest() + ".txt")
    suffix = f"\n\n[Context abbreviated; read the full text at {path}]"
    remaining = limit - len(suffix.encode("utf-8"))
    if remaining < 0:
        raise ValueError("context budget is smaller than the reference path")
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(encoded)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return encoded[:remaining].decode("utf-8", errors="ignore") + suffix


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure UTF-8 context bytes from a file")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    text = args.file.read_text(encoding="utf-8")
    print(json.dumps(measure(text, text)))


if __name__ == "__main__":
    main()
