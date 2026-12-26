#!/usr/bin/env python3
"""Stateless preview of the final review's structural checks.

Owner: changed-source structural preview CLI.
Allowed imports: standard library, shared command runtime, structure review and the local native probe.
Forbidden imports: lifecycle writers, gates, provider runtimes.
Callers/tests: refactor workflow; test_agent_structure_check.py.
Verification: CLI tests against temporary Git projects.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

from agent_command_runtime import run_command
from agent_review_structure import (
    REVIEW_FUNCTION_LINE_LIMIT,
    REVIEW_SOURCE_FILE_LINE_LIMIT,
    structure_review,
)
from support.native_probe_transport import NativeProbe

_REPORT_FIELDS = ("checked_paths", "failures", "warnings", "boundary_note_requirements", "net_deletions")
_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_CLI_FLAGS = ("--help", "--project", "--review-path")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_structure_check_policy(
    operation: str, payload: dict[str, Any], fallback: dict[str, Any],
) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    try:
        reply = NativeProbe.request("--completion-probe", operation, payload)
    except (OSError, TypeError, ValueError):
        return fallback
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_result(
    status: str,
    project: str | None = None,
    review_paths: list[str] | None = None,
    exit_code: int = 0,
    error_kind: str | None = None,
    error_detail: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "project": project,
        "review_paths": [] if review_paths is None else review_paths,
        "exit_code": exit_code,
        "error_kind": error_kind,
        "error_detail": error_detail,
    }


def _match_cli_flag(name: str) -> str | None:
    if len(name) < 3 or not name.startswith("--"):
        return None
    for candidate in _CLI_FLAGS:
        if candidate.startswith(name):
            return candidate
    return None


def _ordinary_option_value(value: str) -> bool:
    return not value.startswith("-") or value == "-" or bool(_NEGATIVE_NUM_RE.match(value))


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any]:
    project: str | None = None
    review_paths: list[str] = []
    extras: list[str] = []
    after_dd = False
    idx = 0
    while idx < len(argv):
        token = argv[idx]
        idx += 1
        if after_dd:
            extras.append(token)
            continue
        if token == "--":
            after_dd = True
            continue
        if token == "-h":
            return _cli_result("help")
        if token.startswith("-h"):
            return _cli_result("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
        opt_name, sep, inline = token.partition("=")
        matched = _match_cli_flag(opt_name)
        if matched == "--help":
            if sep:
                return _cli_result("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            return _cli_result("help")
        if matched in ("--project", "--review-path"):
            if sep:
                val = inline
            elif idx < len(argv) and _ordinary_option_value(argv[idx]):
                val = argv[idx]
                idx += 1
            else:
                return _cli_result("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
            if matched == "--project":
                project = val
            else:
                review_paths.append(val)
        else:
            extras.append(token)
    if extras:
        return _cli_result("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
    return _cli_result("ok", project=project, review_paths=review_paths)


def parse_cli_args(argv: list[str]) -> dict[str, Any]:
    fallback = _parse_cli_args_python(argv)
    if not all(type(item) is str for item in argv):
        return fallback
    return _exact_structure_check_policy("structure-check-cli-parse", {"argv": list(argv)}, fallback)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--review-path", action="append", default=[])
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = parse_cli_args(raw_argv)
    if parsed["status"] == "ok":
        project = Path(parsed["project"]) if parsed["project"] is not None else Path.cwd()
        review_paths = parsed["review_paths"]
    else:
        args = _build_parser().parse_args(raw_argv)
        project, review_paths = args.project, args.review_path
    try:
        report = structure_review(
            project.resolve(), REVIEW_SOURCE_FILE_LINE_LIMIT,
            REVIEW_FUNCTION_LINE_LIMIT, run_command, review_paths or None,
        )
    except (OSError, RuntimeError, ValueError) as error:
        text = str(error)
        return _print_report({"mode": "error", "error": text}, 1, json.dumps({"status": "FAIL", "error": text}))
    fields = {key: report[key] for key in _REPORT_FIELDS}
    status = int(bool(fields["failures"]))
    text = json.dumps({
        "status": "FAIL" if status else "SUCCESS",
        "scope": "Structural preview only; not behavior verification or review approval",
        **fields,
    }, indent=2, ensure_ascii=False)
    payload = {"mode": "cli", "fields": fields}
    if "checked_path_count" in report:
        payload["checked_path_count"] = report["checked_path_count"]
    return _print_report(payload, status, text)


def _print_report(payload: dict, status: int, text: str) -> int:
    # Legacy reports and errors lack discovery counts. Validate both renderers byte for byte.
    operation = "structure-check-preview" if "checked_path_count" in payload else "structure-report"
    result = _exact_structure_check_policy(operation, payload, {"text": text, "exit_code": status})
    print(result["text"])
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
