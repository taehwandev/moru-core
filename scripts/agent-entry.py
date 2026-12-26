#!/usr/bin/env python3
"""Build a startup manifest for Moru Core-aware agent runtimes."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from agent_project_discovery import build_entry_manifest, format_entry_text
from support.native_probe_transport import NativeProbe

_ENTRY_FLAGS = (
    "--help", "--request", "--cwd", "--runtime", "--command", "--registry",
    "--search-root", "--max-depth", "--include-default-search-roots",
    "--no-default-search-roots", "--format",
)
_ENTRY_RUNTIMES = ("codex", "claude", "antigravity", "grok", "generic")
_ENTRY_FORMATS = ("text", "json")
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_entry_cli_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "agent-entry-cli-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _parse_entry_cli_ref(argv: list[str], default_cwd: str) -> dict[str, Any]:
    def _res(status: str, *, code: int = 0, kind: str | None = None, detail: str | None = None,
             request: str | None = None, cwd: str | None = None, runtime: str | None = None,
             command: str | None = None, registry: str | None = None,
             search_roots: list[str] | None = None, max_depth: int = 2,
             include_default: bool = False, fmt: str | None = None) -> dict[str, Any]:
        return {
            "status": status, "request": request, "cwd": cwd, "runtime": runtime,
            "command": command, "registry": registry, "search_roots": search_roots or [],
            "max_depth": max_depth, "include_default_search_roots": include_default,
            "format": fmt, "exit_code": code, "error_kind": kind, "error_detail": detail,
        }

    request = registry = None
    cwd, runtime, command, fmt = default_cwd, "generic", "task", "text"
    search_roots: list[str] = []
    max_depth, include_default, no_default = 2, False, False
    extras: list[str] = []
    after_dd, idx = False, 0
    while idx < len(argv):
        tok = argv[idx]
        idx += 1
        if after_dd or tok == "--":
            after_dd = True
            extras.append(tok)
            continue
        if tok == "-h":
            return _res("help")
        if tok.startswith("-h"):
            return _res("error", code=2, kind="ignored_argument", detail="-h/--help")
        name, sep, inline = tok.partition("=")
        hits = [f for f in _ENTRY_FLAGS if len(name) >= 3 and name.startswith("--") and f.startswith(name)]
        if len(hits) > 1:
            return _res("error", code=2, kind="ambiguous_option", detail=", ".join(hits))
        if not hits:
            extras.append(tok)
            continue
        flag = hits[0]
        if flag == "--help":
            return _res("error", code=2, kind="ignored_argument", detail="-h/--help") if sep else _res("help")
        if flag in ("--include-default-search-roots", "--no-default-search-roots"):
            if sep:
                return _res("error", code=2, kind="ignored_argument", detail=flag)
            if flag == "--include-default-search-roots":
                include_default = True
            else:
                no_default = True
            continue
        if sep:
            val = inline
        elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
            val = argv[idx]
            idx += 1
        else:
            return _res("error", code=2, kind="expected_argument", detail=flag)
        if flag == "--request":
            request = val
        elif flag == "--cwd":
            cwd = val
        elif flag == "--runtime":
            if val not in _ENTRY_RUNTIMES:
                return _res("error", code=2, kind="invalid_choice", detail="--runtime")
            runtime = val
        elif flag == "--command":
            command = val
        elif flag == "--registry":
            registry = val
        elif flag == "--search-root":
            search_roots.append(val)
        elif flag == "--max-depth":
            try:
                max_depth = int(val.strip())
            except ValueError:
                return _res("error", code=2, kind="invalid_int", detail="--max-depth")
        elif flag == "--format":
            if val not in _ENTRY_FORMATS:
                return _res("error", code=2, kind="invalid_choice", detail="--format")
            fmt = val
    if request is None:
        return _res("error", code=2, kind="missing_required", detail="--request")
    if extras:
        return _res("error", code=2, kind="unrecognized_arguments", detail=" ".join(extras))
    return _res(
        "ok", request=request, cwd=cwd, runtime=runtime, command=command, registry=registry,
        search_roots=search_roots, max_depth=max_depth,
        include_default=include_default and not no_default, fmt=fmt,
    )


def validate_entry_cli_args(argv: list[str], *, default_cwd: str | None = None) -> dict[str, Any]:
    """Fail-closed CLI classification mirroring build_parser()."""
    cwd = str(Path.cwd()) if default_cwd is None else default_cwd
    fallback = _parse_entry_cli_ref(list(argv), cwd)
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_entry_cli_policy({"mode": "parse_cli", "argv": list(argv), "default_cwd": cwd}, fallback)


def _entry_exit_code(status: str) -> int:
    return 0 if status == "selected" else (2 if status == "ambiguous" else 3)


def _entry_text_result(manifest: dict[str, object]) -> dict[str, Any]:
    expected = {
        "text": format_entry_text(manifest),
        "exit_code": _entry_exit_code(str(manifest.get("status") or "")),
    }
    try:
        reply = NativeProbe.request("--completion-probe", "agent-entry-text-result", manifest)
    except (OSError, ValueError, RuntimeError):
        return expected
    return reply if _same_json(reply, expected) else expected


def _plan_entry_exit_and_output(
    manifest: dict[str, object], fmt: str, native_report_text: str | None,
) -> dict[str, Any]:
    status = str(manifest.get("status") or "")
    runtime = str(manifest.get("runtime") or "")
    selected = manifest.get("selected_project")
    selected_path = str(selected["path"]) if isinstance(selected, dict) and isinstance(selected.get("path"), str) else None
    exit_code = _entry_exit_code(status)
    if fmt == "json":
        fallback: dict[str, Any] = {"exit_code": exit_code, "output_mode": "json", "use_native_text": False}
    else:
        header = f"status: {status}\nruntime: {runtime}"
        header_ok = isinstance(native_report_text, str) and (
            native_report_text == header or native_report_text.startswith(header + "\n")
        ) and (
            status != "selected" or selected_path is None or f"\nproject: {selected_path}" in native_report_text
        )
        fallback = {
            "exit_code": exit_code,
            "output_mode": "native_text" if header_ok else "fallback_text",
            "use_native_text": header_ok,
        }
    return _exact_entry_cli_policy({
        "mode": "exit_and_output_plan", "status": status, "runtime": runtime,
        "selected_path": selected_path, "format": fmt,
        "native_report_text": native_report_text if isinstance(native_report_text, str) else None,
    }, fallback)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Resolve project entry context for a runtime bridge.")
    parser.add_argument("--request", required=True, help="Current user request text.")
    parser.add_argument("--cwd", default=str(Path.cwd()), help="Runtime current working directory.")
    parser.add_argument(
        "--runtime",
        choices=("codex", "claude", "antigravity", "grok", "generic"),
        default="generic",
        help="Runtime requesting the entry manifest.",
    )
    parser.add_argument("--command", default="task", help="Moru Core workflow command hint.")
    parser.add_argument("--registry", help="Project registry JSON path. Defaults to ~/.moru/projects.json.")
    parser.add_argument("--search-root", action="append", default=[], help="Additional directory to scan.")
    parser.add_argument("--max-depth", type=int, default=2, help="Maximum search-root scan depth.")
    parser.add_argument("--include-default-search-roots", action="store_true", help="Also scan common home child directories such as ~/Documents and ~/Downloads.")
    parser.add_argument("--no-default-search-roots", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def main(argv: list[str]) -> int:
    if isinstance(argv, list) and all(type(item) is str for item in argv):
        validate_entry_cli_args(argv)
    args = build_parser().parse_args(argv)
    manifest = build_entry_manifest(
        args.request,
        Path(args.cwd),
        runtime=args.runtime,
        command=args.command,
        search_roots=[Path(item) for item in args.search_root],
        registry_path=Path(args.registry) if args.registry else None,
        max_depth=args.max_depth,
        include_default_search_roots=args.include_default_search_roots and not args.no_default_search_roots,
    )
    if args.format == "json":
        plan = _plan_entry_exit_and_output(manifest, args.format, None)
        print(json.dumps(manifest, indent=2, sort_keys=True))
    else:
        plan = _entry_text_result(manifest)
        print(plan["text"])
    return plan["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
