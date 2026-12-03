#!/usr/bin/env python3
"""Grok Build's entry point to the Moru status line.

Owner: Grok status-line composition. Allowed imports: support.statusline,
support.runtime_quota, support.native_probe_transport, support.grok_plan_usage and grok_hook_state (limit marker). Forbidden imports: lifecycle,
registry and setup modules. Callers/tests: `[ui.status_line] command` written by
support.grok_setup (`moru-hook grok-statusline`); tests/test_grok_statusline.py.
Verification: python3 -m unittest tests.test_grok_statusline.

Grok runs the command on every state change with the session as JSON on stdin and,
with `refresh_interval` set, also on a timer (`"trigger": "refresh_interval"`). The
payload carries the model, workspace, context window, session tokens and cost but no
plan limits, so the plan windows come from a cached `grok usage --json` that only a
timer run refreshes; outside the TUI that command currently reports no plan usage,
so the plan segment is usually absent. Every read degrades to a shorter line, never an error.
"""

from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from grok_hook_state import rate_limit_marker  # noqa: E402
from support import grok_plan_usage  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402
from support.runtime_quota import (  # noqa: E402
    BLUE, LOW_REMAINING_PERCENT, SEPARATOR, YELLOW, gauge, level_color, paint,
)
from support.statusline import color_enabled, location_segment, model_segment, parse  # noqa: E402

CONTEXT_WARN_PERCENT = 80


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _finite_number(value: Any) -> bool:
    return type(value) is float and math.isfinite(value)


def context_segment(payload: dict, *, color: bool = False) -> str:
    window = payload.get("context_window")
    if not isinstance(window, dict):
        return ""
    used = _number(window.get("used_percentage"))
    if used is None:
        return ""
    threshold = _number(window.get("auto_compact_threshold_percent")) or CONTEXT_WARN_PERCENT
    text = f"ctx {round(used)}%"
    return paint(text, YELLOW) if color and used >= threshold else text


def _tokens(count: float) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{round(count / 1_000)}k"
    return str(round(count))


def session_usage_file(payload: dict) -> dict:
    """Grok's own session totals (`usage.json` beside `transcript_path`), or {}."""

    transcript = str(payload.get("transcript_path") or "")
    if not transcript:
        return {}
    try:
        data = json.loads((Path(transcript).parent / "usage.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    session = data.get("session") if isinstance(data, dict) else None
    return session if isinstance(session, dict) else {}


def session_segment(payload: dict) -> str:
    """Session cost when Grok knows it, then the session's billed tokens.

    The payload is read first; a payload without them (an older Grok, or one whose
    usage ledger was unreadable when the row ran) falls back to the session's
    `usage.json`, whose cost is in ticks of 1e-10 USD.
    """

    cost = payload.get("cost")
    total = _number(cost.get("total_cost_usd")) if isinstance(cost, dict) else None
    window = payload.get("context_window")
    tokens = 0.0
    if isinstance(window, dict):
        tokens = sum(n for n in (_number(window.get("session_input_tokens")),
                                 _number(window.get("session_output_tokens"))) if n is not None)
    if total is None or not tokens:
        usage = session_usage_file(payload)
        ticks = _number(usage.get("costUsdTicks"))
        file_tokens = None if tokens else _number(usage.get("totalTokens"))
        result = NativeProbe.request("--completion-probe", "grok-session-totals", {
            "total": total, "tokens": tokens, "ticks": ticks, "file_tokens": file_tokens,
        }) if usage else None
        if (result is not None and set(result) == {"total", "tokens"}
                and (result["total"] is None or _finite_number(result["total"]))
                and _finite_number(result["tokens"])):
            total, tokens = result["total"], result["tokens"]
        else:
            if total is None and ticks is not None:
                total = ticks / 1e10
            if not tokens:
                tokens = file_tokens or 0.0
    parts = []
    if total is not None and total >= 0.005:
        parts.append(f"${total:.2f}")
    if tokens:
        parts.append(f"{_tokens(tokens)} tok")
    return " ".join(parts)


def limit_segment(*, now: float | None = None, color: bool = False) -> str:
    """`limit hit HH:MM` while the last turn failed on Grok's plan limit (see grok_hook_state)."""

    marker = rate_limit_marker(now=time.time() if now is None else now)
    if not marker:
        return ""
    text = f"limit hit {datetime.fromtimestamp(float(marker['at'])).strftime('%H:%M')}"
    return paint(text, YELLOW) if color else text


def plan_segment(windows: list[tuple[str, float]], *, color: bool = False) -> str:
    parts = []
    for label, used in windows:
        remaining = max(0, min(100, round(100 - used)))
        mark = "!" if remaining <= LOW_REMAINING_PERCENT else ""
        segment = f"{mark}{label} {gauge(remaining)} {remaining:>3}%"
        parts.append(paint(segment, level_color(remaining)) if color else segment)
    return SEPARATOR.join(parts)


def render(payload_text: str, *, color: bool = False, binary: str | None = None) -> str:
    payload = parse(payload_text)
    if payload.get("trigger") == "refresh_interval":
        grok_plan_usage.refresh_cache(binary)
    location = location_segment(payload)
    if color and location:
        location = paint(location, BLUE)
    segments = (
        model_segment(payload),
        location,
        context_segment(payload, color=color),
        session_segment(payload),
        limit_segment(color=color),
        plan_segment(grok_plan_usage.cached_windows(), color=color),
    )
    return SEPARATOR.join(segment for segment in segments if segment)


def main() -> int:
    try:
        text = sys.stdin.read()
    except (OSError, ValueError):
        text = ""
    try:
        line = render(text, color=color_enabled())
    except Exception:  # noqa: BLE001 - a status line never paints an error
        line = ""
    if line:
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
