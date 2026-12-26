#!/usr/bin/env python3
"""Discover the target project for an Moru Core-guided task."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

def _native_cli(argv: list[str]) -> int | None:
    if (os.environ.get("MORU_LAUNCHER_BACKEND") == "python"
            or os.environ.get("MORU_DISCOVERY_NATIVE_DECLINED") == "1"):
        return None
    launcher = Path.home() / ".moru/bin/moru-hook"
    binary = launcher.with_name("moru-hook-native")
    if not binary.is_file():
        return None
    env = {**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[1])}
    try:
        done = subprocess.run(
            [str(binary), str(launcher), "project-discover", "--native-probe", *argv],
            env=env, capture_output=True, timeout=10,
        )
        if done.returncode in (0, 2, 3) and done.stdout and not done.stderr:
            output = done.stdout.decode("utf-8")
        else:
            return None
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None
    sys.stdout.write(output)
    return done.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Discover a target project without editing it.")
    parser.add_argument("--request", required=True, help="Current user request text.")
    parser.add_argument("--cwd", default=str(Path.cwd()), help="Runtime current working directory.")
    parser.add_argument("--registry", help="Project registry JSON path. Defaults to ~/.moru/projects.json.")
    parser.add_argument("--search-root", action="append", default=[], help="Additional directory to scan.")
    parser.add_argument("--max-depth", type=int, default=2, help="Maximum search-root scan depth.")
    parser.add_argument("--include-default-search-roots", action="store_true", help="Also scan common home child directories such as ~/Documents and ~/Downloads.")
    parser.add_argument("--no-default-search-roots", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def _format_cli_output(result, fmt: str, format_text) -> tuple[str, int]:
    from support.native_probe_transport import NativeProbe

    expected_code = 0 if result.status == "selected" else (2 if result.status == "ambiguous" else 3)
    payload = result.to_dict()
    reply = NativeProbe.request("--completion-probe", "project-discover-format-output", {
        "result": payload, "format": fmt,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"output", "exit_code"}
        and type(reply["output"]) is str and type(reply["exit_code"]) is int
        and reply["exit_code"] == expected_code
    ):
        if fmt == "json":
            try:
                if json.loads(reply["output"]) == payload:
                    return reply["output"], reply["exit_code"]
            except ValueError:
                pass
        elif reply["output"].startswith(f"status: {result.status}") and (
            result.status != "selected" or not result.selected
            or f"\nproject: {result.selected.path}" in reply["output"]
        ):
            return reply["output"], reply["exit_code"]
    if fmt == "json":
        return json.dumps(payload, indent=2, sort_keys=True), expected_code
    return format_text(result), expected_code


def _discovery_options(args: argparse.Namespace) -> dict:
    from support.native_probe_transport import NativeProbe

    reply = NativeProbe.request("--completion-probe", "project-discover-cli-options", {
        "cwd": args.cwd, "registry": args.registry, "search_roots": args.search_root,
        "include_default_search_roots": args.include_default_search_roots,
        "no_default_search_roots": args.no_default_search_roots,
    })
    expected = {
        "cwd": str(Path(args.cwd)),
        "registry": str(Path(args.registry)) if args.registry else None,
        "search_roots": [str(Path(item)) for item in args.search_root],
        "include_default_search_roots": args.include_default_search_roots and not args.no_default_search_roots,
    }
    # JSON numbers 0 and 1 compare equal to Python booleans.
    if (not isinstance(reply, dict) or reply != expected
            or type(reply["include_default_search_roots"]) is not bool):
        return expected
    return reply


def _cli_roots(args: argparse.Namespace) -> dict:
    from support.native_probe_transport import NativeProbe

    include = args.include_default_search_roots
    exclude = args.no_default_search_roots
    expected = {
        "roots": list(dict.fromkeys(str(Path(item)) for item in args.search_root)),
        "include_defaults": include and not exclude,
    }
    if os.name != "posix" or not args.search_root:
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "project-discover-cli-roots", {
            "roots": args.search_root, "include": include, "exclude": exclude,
        })
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return expected
    if (type(reply) is dict and reply == expected
            and reply["include_defaults"] is expected["include_defaults"]):
        return reply
    return expected


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    native = _native_cli(argv)
    if native is not None:
        return native
    from agent_project_discovery import discover_projects, format_discovery_text

    options = _discovery_options(args)
    plan = _cli_roots(args)
    result = discover_projects(
        args.request,
        Path(options["cwd"]),
        search_roots=[Path(item) for item in plan["roots"]],
        registry_path=Path(options["registry"]) if options["registry"] else None,
        max_depth=args.max_depth,
        include_default_search_roots=plan["include_defaults"],
    )
    rendered, code = _format_cli_output(result, args.format, format_discovery_text)
    print(rendered)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
