#!/usr/bin/env python3
"""Antigravity's entry point to the shared Moru status line.

Antigravity renders a status line by running this on every draw and printing
whatever it writes, handing it the session as JSON on stdin. Everything the line
is made of lives in `support.statusline`, which Claude Code renders from too;
what belongs here is only how this runtime calls it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support.statusline import _exact_statusline_policy, color_enabled, render, run_chained  # noqa: E402


def _is_chain_flag(flag: str) -> bool:
    return len(flag) >= 3 and "--chain".startswith(flag)


def _is_dash_value(value: str) -> bool:
    if value == "-":
        return True
    if not value.startswith("-") or len(value) < 2:
        return False
    rest = value[1:]
    return any(ch.isnumeric() for ch in rest) and all(ch == "." or ch.isnumeric() for ch in rest)


def _cli_policy_python(mode: str, payload: dict) -> dict:
    if mode == "parse_chain":
        argv = list(payload["argv"])
        chain = ""
        index = 0
        while index < len(argv):
            token = argv[index]
            if "=" in token:
                flag, inline = token.split("=", 1)
                if _is_chain_flag(flag):
                    chain = inline
                    index += 1
                    continue
                return {"parsed": False, "chain": None}
            if _is_chain_flag(token):
                if index + 1 >= len(argv):
                    return {"parsed": False, "chain": None}
                nxt = argv[index + 1]
                if nxt.startswith("-") and not _is_dash_value(nxt):
                    return {"parsed": False, "chain": None}
                chain = nxt
                index += 2
                continue
            return {"parsed": False, "chain": None}
        return {"parsed": True, "chain": chain}
    if mode == "color_enabled":
        return {"color": not payload["no_color"].strip()}
    if mode == "output_plan":
        return {"write_stdout": bool(payload["line"]), "exit_code": 0}
    raise ValueError(f"unsupported agy statusline cli mode: {mode}")


def _cli_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_statusline_policy(
        "agy-statusline-cli-policy", {"mode": mode, **payload},
        _cli_policy_python(mode, payload), native=native,
    )


def _output_plan(mine: str, chained: str) -> dict:
    line = "  ".join(part for part in (mine, chained) if part)
    fallback = {"line": line, **_cli_policy_python("output_plan", {"line": line})}
    if not chained:
        return fallback
    try:
        return _exact_statusline_policy(
            "agy-statusline-output", {"mine": mine, "chained": chained}, fallback,
        )
    except (OSError, ValueError, RuntimeError):
        return fallback


def main(argv: list[str] | None = None) -> int:
    raw_args = sys.argv[1:] if argv is None else list(argv)
    fast = _cli_policy("parse_chain", {"argv": raw_args}, native=False)
    if fast["parsed"]:
        chain = fast["chain"]
    else:
        parser = argparse.ArgumentParser(
            description="Render the Moru status line for Antigravity (AGY)."
        )
        parser.add_argument(
            "--chain",
            default="",
            help="shell command that previously held the status line; it is given "
            "the same payload and its output is kept",
        )
        chain = parser.parse_args(raw_args).chain

    raw = _read_stdin()
    color = color_enabled()
    chained = run_chained(chain, raw) if chain else ""
    outcome = _output_plan(render(raw, color=color), chained)
    if outcome["write_stdout"]:
        sys.stdout.write(outcome["line"])
    return outcome["exit_code"]


def _read_stdin() -> str:
    try:
        return sys.stdin.read()
    except (OSError, ValueError):
        return ""


if __name__ == "__main__":
    raise SystemExit(main())
