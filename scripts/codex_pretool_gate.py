#!/usr/bin/env python3
"""Run Moru's shared pre-mutation policy for a Codex PreToolUse event."""

from __future__ import annotations

import os
import runpy
from pathlib import Path


def auto_start_eligible(probe, *, code: str, tool: str, mutating: bool, publishes: bool, expected: bool) -> bool:
    """Require exact agreement with the shared gate before using a native decision."""
    if probe is None:
        return expected
    try:
        reply = probe.request("--completion-probe", "codex-pretool-auto-start", {
            "code": code, "tool": tool, "mutating": mutating, "publishes": publishes,
        })
    except Exception:  # noqa: BLE001 - optional native transport
        return expected
    if type(reply) is dict and reply.keys() == {"eligible"} and reply["eligible"] is expected:
        return reply["eligible"]
    return expected


if __name__ == "__main__":
    os.environ["MORU_PRETOOL_RUNTIME"] = "codex"
    runpy.run_path(str(Path(__file__).with_name("claude_pretool_gate.py")), run_name="__main__")
