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

import grok_hook_state  # noqa: E402
from support import grok_plan_usage  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402
from support.runtime_quota import (  # noqa: E402
    BLUE, BOLD, CYAN, GAUGE_EMPTY, GAUGE_FULL, GAUGE_PARTIALS, GAUGE_WIDTH,
    LOW_REMAINING_PERCENT, RED, SEPARATOR, YELLOW, gauge, level_color, paint,
)
from support.statusline import (  # noqa: E402
    _exact_statusline_policy,
    color_enabled,
    location_segment,
    model_segment,
    parse,
    shorten_path,
    session_directory,
)

CONTEXT_WARN_PERCENT = 80


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _finite_number(value: Any) -> bool:
    return type(value) is float and math.isfinite(value)


def _segment_policy_python(mode: str, payload: dict) -> dict:
    if mode == "context":
        used = payload["used"]
        if used is None:
            return {"text": "", "warn": False}
        warn = used >= (payload["threshold"] or CONTEXT_WARN_PERCENT)
        text = f"ctx {round(used)}%"
        return {"text": paint(text, YELLOW) if payload["color"] and warn else text, "warn": warn}
    if mode == "session":
        total = payload["total"] if payload["total"] is not None else (
            payload["ticks"] / 1e10 if payload["ticks"] is not None else None
        )
        tokens = payload["tokens"] or payload["file_tokens"] or 0.0
        return {"total": total, "tokens": tokens, "text": _session_text(payload, None)}
    if mode == "trigger_output":
        return {"refresh_cache": payload["trigger"] == "refresh_interval",
                "write_stdout": bool(payload["line"]), "trailing_newline": True, "exit_code": 0}
    raise ValueError(f"unsupported grok statusline segment mode: {mode}")


def _segment_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_statusline_policy(
        "grok-statusline-segment-policy", {"mode": mode, **payload},
        _segment_policy_python(mode, payload), native=native,
    )


def _render_policy_python(payload: dict) -> dict:
    parsed, color = parse(payload["payload_text"]), bool(payload["color"])
    location = shorten_path(session_directory(parsed), Path(payload["home"]) if payload["home"] else None)
    location = paint(location, BLUE) if color and location else location
    cost_obj, window = parsed.get("cost"), parsed.get("context_window")
    total = _number(cost_obj.get("total_cost_usd")) if isinstance(cost_obj, dict) else None
    tokens = sum(
        n for n in (_number(window.get("session_input_tokens")), _number(window.get("session_output_tokens")))
        if n is not None
    ) if isinstance(window, dict) else 0.0
    usage = parse(payload["usage_raw"]).get("session") if (total is None or not tokens) and parsed.get("transcript_path") and payload["usage_raw"] else None
    usage = usage if isinstance(usage, dict) else {}
    sess = _session_text({"total": total, "tokens": tokens, "ticks": _number(usage.get("costUsdTicks")),
                          "file_tokens": None if tokens else _number(usage.get("totalTokens"))}, None)
    base = SEPARATOR.join(s for s in (model_segment(parsed), location, context_segment(parsed, color=color), sess) if s)
    rec = parse(payload["plan_raw"]) if payload["plan_raw"] else {}
    plan = ""
    if rec.get("data") is not None:
        try:
            if float(payload["now"]) - float(rec.get("fetched_at") or 0) <= grok_plan_usage.MAX_AGE_SECONDS:
                plan = plan_segment(grok_plan_usage.plan_windows(rec["data"]), color=color)
        except (ValueError, TypeError):
            plan = ""
    line = SEPARATOR.join(s for s in (base, payload["limit_text"], plan) if s)
    return {"base": base, "plan": plan, "line": line, "write_stdout": bool(line), "trailing_newline": True, "exit_code": 0}


def _render_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_statusline_policy(
        "grok-statusline-render-policy", payload, _render_policy_python(payload), native=native,
    )


def context_segment(payload: dict, *, color: bool = False) -> str:
    window = payload.get("context_window")
    if not isinstance(window, dict):
        return ""
    used = _number(window.get("used_percentage"))
    if used is None:
        return ""
    threshold = _number(window.get("auto_compact_threshold_percent"))
    return _segment_policy("context", {"used": used, "threshold": threshold, "color": bool(color)}, native=False)["text"]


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

    facts, has_usage = _session_snapshot(payload)
    result = NativeProbe.request("--completion-probe", "grok-session-totals", facts) if has_usage else None
    return _session_text(facts, result)


def _payload_totals(payload: dict) -> tuple[float | None, float]:
    cost = payload.get("cost")
    total = _number(cost.get("total_cost_usd")) if isinstance(cost, dict) else None
    window = payload.get("context_window")
    tokens = 0.0
    if isinstance(window, dict):
        tokens = sum(n for n in (_number(window.get("session_input_tokens")),
                                 _number(window.get("session_output_tokens"))) if n is not None)
    return total, tokens


def _session_snapshot(payload: dict) -> tuple[dict, bool]:
    total, tokens = _payload_totals(payload)
    usage = session_usage_file(payload) if total is None or not tokens else {}
    return {
        "total": total, "tokens": tokens, "ticks": _number(usage.get("costUsdTicks")),
        "file_tokens": None if tokens else _number(usage.get("totalTokens")),
    }, bool(usage)


def _session_text(facts: dict, result: dict | None) -> str:
    total = facts["total"]
    if total is None and facts["ticks"] is not None:
        total = facts["ticks"] / 1e10
    tokens = facts["tokens"] or facts["file_tokens"] or 0.0
    if (isinstance(result, dict) and set(result) == {"total", "tokens"}
            and (result["total"] is None or _finite_number(result["total"]))
            and _finite_number(result["tokens"])
            and (result["total"], result["tokens"]) == (total, tokens)):
        total, tokens = result["total"], result["tokens"]
    parts = []
    if total is not None and total >= 0.005:
        parts.append(f"${total:.2f}")
    if tokens:
        parts.append(f"{_tokens(tokens)} tok")
    return " ".join(parts)


def limit_segment(*, now: float | None = None, color: bool = False) -> str:
    """`limit hit HH:MM` while the last turn failed on Grok's plan limit (see grok_hook_state)."""

    marker = grok_hook_state.rate_limit_marker(now=time.time() if now is None else now)
    return _limit_text(marker, color)


def _limit_text(marker: dict, color: bool) -> str:
    if not marker:
        return ""
    text = f"limit hit {datetime.fromtimestamp(float(marker['at'])).strftime('%H:%M')}"
    return paint(text, YELLOW) if color else text


_WINDOW_COLORS = {"low": BOLD + RED, "caution": YELLOW, "normal": CYAN}


def _decode_window_display(display: object, used: float) -> tuple[int, str, str, str] | None:
    if not isinstance(display, dict) or set(display) != {"remaining", "eighths", "level"}:
        return None
    remaining, eighths, level = display["remaining"], display["eighths"], display["level"]
    if (type(remaining) is not int or remaining != max(0, min(100, round(100 - used)))
            or type(eighths) is not int or eighths != round(remaining / 100 * GAUGE_WIDTH * 8)
            or not isinstance(level, str) or _WINDOW_COLORS.get(level) != level_color(remaining)):
        return None
    full, partial = divmod(eighths, 8)
    bar = GAUGE_FULL * full + (GAUGE_PARTIALS[partial] if partial else "")
    return remaining, bar.ljust(GAUGE_WIDTH, GAUGE_EMPTY), "!" if level == "low" else "", _WINDOW_COLORS[level]


def plan_segment(
    windows: list[tuple[str, float]], *, color: bool = False, display_facts: list[object] | None = None,
) -> str:
    parts = []
    for index, (label, used) in enumerate(windows):
        display = _decode_window_display(display_facts[index], used) if display_facts and index < len(display_facts) else None
        if display is None:
            remaining = max(0, min(100, round(100 - used)))
            mark = "!" if remaining <= LOW_REMAINING_PERCENT else ""
            bar, palette = gauge(remaining), level_color(remaining)
        else:
            remaining, bar, mark, palette = display
        segment = f"{mark}{label} {bar} {remaining:>3}%"
        parts.append(paint(segment, palette) if color else segment)
    return SEPARATOR.join(parts)


def _overlay_replies(jobs: dict) -> dict:
    if not jobs:
        return {}
    if len(jobs) == 1:
        operation, facts = next(iter(jobs.items()))
        return {operation: NativeProbe.request("--completion-probe", operation, facts)}
    result = NativeProbe.request("--completion-probe", "grok-statusline-batch", jobs)
    if (isinstance(result, dict) and result.keys() == jobs.keys()
            and all(isinstance(row, dict) for row in result.values())):
        return result
    return {}


def _overlay_segments(payload: dict, color: bool) -> tuple[str, str, str]:
    """Read once per source and settle a declined batch locally on those same snapshots."""
    session, has_usage = _session_snapshot(payload)
    now = time.time()
    marker, marker_facts = grok_hook_state._marker_snapshot(now)
    cache = grok_plan_usage._cache_snapshot(None, grok_plan_usage.MAX_AGE_SECONDS, display=True)
    jobs = {}
    if has_usage:
        jobs["grok-session-totals"] = session
    if marker_facts:
        jobs["grok-limit-marker"] = marker_facts
    if cache and grok_plan_usage._plan_fields_only(cache["data"]):
        jobs["grok-cached-windows"] = cache
    replies = _overlay_replies(jobs)
    active = grok_hook_state._select_marker(marker, now, replies.get("grok-limit-marker"))
    windows, display = grok_plan_usage._select_windows(cache, replies.get("grok-cached-windows"))
    return (
        _session_text(session, replies.get("grok-session-totals")),
        _limit_text(active, color),
        plan_segment(windows, color=color, display_facts=display),
    )


def render(payload_text: str, *, color: bool = False, binary: str | None = None) -> str:
    payload = parse(payload_text)
    refresh = payload.get("trigger") == "refresh_interval"
    if refresh:
        grok_plan_usage.refresh_cache(binary)
    location = location_segment(payload)
    if color and location:
        location = paint(location, BLUE)
    segments = (
        model_segment(payload),
        location,
        context_segment(payload, color=color),
        *_overlay_segments(payload, color),
    )
    line = SEPARATOR.join(segment for segment in segments if segment)
    # Keep ordinary state updates on their existing overlay probe budget.
    if not refresh:
        return line
    total, tokens = _payload_totals(payload)
    if _finite_number(total) and _finite_number(tokens) and tokens > 0:
        return _exact_statusline_policy(
            "grok-refresh-session",
            {"segments": list(segments[:3] + segments[4:]), "total": total, "tokens": tokens},
            {"line": line},
        )["line"]
    return _exact_statusline_policy(
        "grok-refresh-line", {"segments": list(segments)}, {"line": line},
    )["line"]


def main() -> int:
    try:
        text = sys.stdin.read()
    except (OSError, ValueError):
        text = ""
    try:
        line = render(text, color=color_enabled())
    except Exception:  # noqa: BLE001 - a status line never paints an error
        line = ""
    outcome = _segment_policy("trigger_output", {"trigger": None, "line": line}, native=False)
    if outcome["write_stdout"]:
        sys.stdout.write(line + ("\n" if outcome["trailing_newline"] else ""))
    return outcome["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
