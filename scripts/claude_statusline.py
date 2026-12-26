#!/usr/bin/env python3
"""Claude Code's entry point to the shared Moru status line.

Claude Code renders a status line by running this on every draw and printing
whatever it writes, handing it the session as JSON on stdin. Everything the line
is made of lives in `support.statusline`, which Antigravity renders from too;
what belongs here is only how this runtime calls it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support.native_probe_transport import NativeProbe  # noqa: E402
from support.runtime_quota import read_windows  # noqa: E402
from support.statusline import (  # noqa: E402
    _chained_output_plan,
    _exact_statusline_policy,
    _render_policy_python,
    color_enabled,
    model_segment,
    parse,
    render,
    run_chained,
    session_directory,
)


def _is_chain_flag(flag: str) -> bool:
    return len(flag) >= 3 and "--chain".startswith(flag)


def _ordinary_option_value(value: str) -> bool:
    if not value.startswith("-") or value == "-":
        return True
    number = value[1:]
    if number.endswith("\n"):
        number = number[:-1]
    if "." in number:
        whole, fraction = number.split(".", 1)
        return (not whole or whole.isdecimal()) and bool(fraction) and fraction.isdecimal()
    return bool(number) and number.isdecimal()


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
                if not _ordinary_option_value(nxt):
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
    raise ValueError(f"unsupported claude statusline cli mode: {mode}")


def _cli_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_statusline_policy(
        "claude-statusline-cli-policy",
        {"mode": mode, **payload},
        _cli_policy_python(mode, payload),
        native=native,
    )


def _render_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_statusline_policy(
        "claude-statusline-render-policy",
        payload,
        _render_policy_python(payload),
        native=native,
    )


def _quota_plan(raw: str, color: bool, expected: dict) -> dict:
    try:
        if not NativeProbe.available():
            return expected
        data = parse(raw)
        windows = read_windows(data.get("rate_limits"))
        if not windows:
            return expected
        fields = {
            "model": model_segment(data),
            "directory": session_directory(data),
            "home": str(Path.home()),
            "color": color,
            "windows": [list(pair) for pair in windows],
        }
        return _exact_statusline_policy("claude-statusline-quota", fields, expected)
    except (OSError, ValueError, RuntimeError):
        return expected


def main(argv: list[str] | None = None) -> int:
    raw_args = sys.argv[1:] if argv is None else list(argv)
    fast = _cli_policy("parse_chain", {"argv": raw_args}, native=False)
    if fast["parsed"]:
        chain = fast["chain"]
    else:
        parser = argparse.ArgumentParser(
            description="Render the Moru status line for Claude Code."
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
    outcome = _chained_output_plan("claude-statusline-output", render(raw, color=color), chained)
    if not chain and outcome["write_stdout"]:
        outcome = _quota_plan(raw, color, outcome)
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
