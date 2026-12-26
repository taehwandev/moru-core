"""Bound optional injected context while retaining its full local source.

owner: context size accounting; allowed imports: standard library and NativeProbe;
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
from typing import Any

try:
    from support.native_probe_transport import NativeProbe
except ModuleNotFoundError as error:
    if error.name not in ("support", "support.native_probe_transport"):
        raise
    NativeProbe = None  # type: ignore[assignment]

BRIEF_BYTES = 8192
LEAD_BYTES = 8192
DEFAULT_USAGE_BUDGET = {"totalTokens": 25_000_000, "modelCalls": 500}
_TEXT_MEASURE_LIMIT = 16_384


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_budget_policy(operation: str, payload: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    if NativeProbe is None:
        return expected
    try:
        native = NativeProbe.request("--completion-probe", operation, payload)
    except (OSError, ValueError, RuntimeError):
        return expected
    return native if isinstance(native, dict) and _same_json(native, expected) else expected


def sub_run_budget(usage_budget: int | dict | None) -> dict:
    """Routing hints and brief size never raise the caller's usage limits."""
    limits = {**DEFAULT_USAGE_BUDGET, **(usage_budget if isinstance(usage_budget, dict) else
              {"totalTokens": usage_budget} if usage_budget is not None else {})}
    if any(type(limits[key]) is not int or limits[key] <= 0 for key in DEFAULT_USAGE_BUDGET):
        raise ValueError("budget must contain positive token and model call counts")
    return limits


def parse_usage_budget(value: str) -> dict:
    parts = value.split(":")
    error: str | None = None
    budget: dict[str, int] | None = None
    if len(parts) not in (1, 2) or any(not part.isdecimal() or int(part) <= 0 for part in parts):
        error = "budget must be TOKENS[:CALLS], both positive integers"
    elif int(parts[0]) < 100_000:
        error = "minimum 100,000 tokens. Use TOKENS[:CALLS], for example 5000000:200"
    else:
        budget = {**DEFAULT_USAGE_BUDGET, **dict(zip(("totalTokens", "modelCalls"), map(int, parts)))}
    decision = _exact_budget_policy(
        "context-budget-parse-usage",
        {"value": value},
        {"valid": error is None, "error": error, "budget": budget},
    )
    if not decision["valid"]:
        raise argparse.ArgumentTypeError(decision["error"])
    return decision["budget"]


def measure(original: str, delivered: str) -> dict:
    orig_bytes = len(original.encode("utf-8"))
    deliv_bytes = len(delivered.encode("utf-8"))
    expected = {"originalBytes": orig_bytes, "injectedBytes": deliv_bytes}
    payload: dict[str, Any] = (
        {"kind": "text", "original": original, "delivered": delivered}
        if orig_bytes + deliv_bytes <= _TEXT_MEASURE_LIMIT
        else {"kind": "sizes", "original_bytes": orig_bytes, "delivered_bytes": deliv_bytes}
    )
    return _exact_budget_policy("context-budget-measure", payload, expected)


def bounded_context(text: str, directory: Path, limit: int) -> str:
    return bounded_context_with_usage(text, directory, limit)[0]


def bounded_context_with_usage(text: str, directory: Path, limit: int) -> tuple[str, dict[str, int]]:
    """Count the same UTF-8 bytes used for the source file and preview."""
    encoded = text.encode("utf-8")
    sizes = {"original_bytes": len(encoded), "limit": limit}
    if len(encoded) <= limit:
        usage = {"originalBytes": len(encoded), "injectedBytes": len(encoded)}
        decision = _exact_budget_policy("context-budget-preview", sizes, {"fits": True, "usage": usage})
        return text, decision["usage"]
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(encoded).hexdigest() + ".txt")
    suffix = f"\n\n[Context abbreviated; read the full text at {path}]"
    suffix_bytes = len(suffix.encode("utf-8"))
    remaining = limit - suffix_bytes
    if remaining < 0:
        plan_expected: dict[str, Any] = {
            "valid": False, "error": "context budget is smaller than the reference path",
            "suffix": None, "consumed_bytes": 0, "usage": None,
        }
        tail: list[int] = []
    else:
        preview, consumed = codecs.utf_8_decode(encoded[:remaining], "strict", False)
        plan_expected = {
            "valid": True, "error": None, "suffix": suffix, "consumed_bytes": consumed,
            "usage": {"originalBytes": len(encoded), "injectedBytes": consumed + suffix_bytes},
        }
        tail = list(encoded[max(0, remaining - 4):remaining])
    plan = _exact_budget_policy(
        "context-budget-preview",
        {**sizes, "path": str(path), "preview_tail": tail},
        {"fits": False, **plan_expected},
    )
    if not plan["valid"]:
        raise ValueError(plan["error"])
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(encoded)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return preview + plan["suffix"], plan["usage"]


def _cli_summary(text: str) -> str:
    # The direct CLI delivers the entire file, already newline-normalized by read_text.
    size = len(text.encode("utf-8"))
    expected = json.dumps({"originalBytes": size, "injectedBytes": size})
    try:
        return _exact_budget_policy(
            "context-budget-summary", {"normalized_bytes": size}, {"line": expected},
        )["line"]
    except (OSError, ValueError, RuntimeError):
        return expected


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure UTF-8 context bytes from a file")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    text = args.file.read_text(encoding="utf-8")
    print(_cli_summary(text))


if __name__ == "__main__":
    main()
