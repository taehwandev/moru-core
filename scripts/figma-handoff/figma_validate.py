#!/usr/bin/env python3
"""CLI entrypoint for network-free Figma handoff validation."""

from __future__ import annotations

import json
import sys

from figma_cli_arguments import _exact_figma_policy
from figma_coverage import coverage_report
from figma_summary_validate import _probe, _validate_summary_reference, validate_summary
from figma_validation_report import _classify_problems_policy, format_report


def _validate_cli_policy_python(mode: str, payload: dict) -> dict:
    if mode == "parse_args":
        argv = list(payload["argv"])
        if len(argv) != 2:
            return {
                "valid": False,
                "exit_code": 2,
                "stderr": "usage: python3 figma_validate.py <design-summary.json>\n",
                "summary_path": None,
            }
        return {"valid": True, "exit_code": 0, "stderr": "", "summary_path": argv[1]}
    if mode == "read_error":
        return {"exit_code": 2, "stderr": f"ERROR: cannot read summary: {payload['error']}\n"}
    if mode == "cli_receipt_guard":
        receipt = payload["receipt"]
        valid = (
            type(receipt) is dict
            and set(receipt) == {"code", "stdout", "stderr"}
            and type(receipt["code"]) is int
            and receipt["code"] in (0, 1, 2)
            and type(receipt["stdout"]) is str
            and type(receipt["stderr"]) is str
        )
        return {"valid": valid, "exit_code": receipt["code"] if valid else None}
    if mode == "loaded_receipt_guard":
        receipt = payload["receipt"]
        valid = (
            type(receipt) is dict
            and set(receipt) == {"report", "code"}
            and type(receipt["report"]) is str
            and type(receipt["code"]) is int
            and receipt["code"] in (0, 1)
        )
        return {"valid": valid, "exit_code": receipt["code"] if valid else None}
    if mode == "report_envelope_guard":
        rows = payload["rows"]
        valid = (
            type(rows) is list
            and len(rows) == 1
            and type(rows[0]) is str
            and rows[0].startswith("# Figma Handoff Validation Report\n\n## ")
            and "\n\n## Fidelity Coverage\n" in rows[0]
            and rows[0].endswith("\n")
        )
        return {"valid": valid}
    raise ValueError(f"unsupported validate cli policy mode: {mode}")


def _validate_cli_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_figma_policy(
        "figma-validate-cli-policy",
        {"mode": mode, **payload},
        _validate_cli_policy_python(mode, payload),
        native=native,
    )


def _native_report(path: str) -> dict | None:
    if _probe is None:
        return None
    result = _probe("figma-validate-cli", path, __file__)
    if not _validate_cli_policy("cli_receipt_guard", {"receipt": result}, native=False)["valid"]:
        return None
    return result


def _native_loaded_report(summary: object) -> tuple[str, int] | None:
    if _probe is None:
        return None
    result = _probe("figma-validate-loaded", summary, __file__)
    if not _validate_cli_policy("loaded_receipt_guard", {"receipt": result}, native=False)["valid"]:
        return None
    return result["report"], result["code"]


def main(argv: list[str]) -> int:
    if all(type(arg) is str for arg in argv):
        parsed = _validate_cli_policy("parse_args", {"argv": list(argv)}, native=False)
        if not parsed["valid"]:
            sys.stderr.write(parsed["stderr"])
            return parsed["exit_code"]
    elif len(argv) != 2:
        print("usage: python3 figma_validate.py <design-summary.json>", file=sys.stderr)
        return 2
    result = _native_report(argv[1]) if type(argv[1]) is str else None
    if result is not None:
        sys.stdout.write(result["stdout"])
        sys.stderr.write(result["stderr"])
        return result["code"]
    try:
        with open(argv[1], encoding="utf-8") as handle:
            summary = json.load(handle)
    except (OSError, ValueError) as error:
        formatted = _validate_cli_policy("read_error", {"error": str(error)}, native=False)
        sys.stderr.write(formatted["stderr"])
        return formatted["exit_code"]
    loaded = _native_loaded_report(summary)
    if loaded is not None:
        report, code = loaded
        print(report)
        return code
    problems = _validate_summary_reference(summary)
    print(format_report(problems, coverage_report(summary)))
    return _classify_problems_policy(problems, native=False)["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
