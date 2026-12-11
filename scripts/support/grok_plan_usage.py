"""Grok plan-usage windows for the status line, fetched rarely and read from a cache.

Owner: Grok plan-usage cache and tolerant parsing. Allowed imports: stdlib and the private native probe transport.
Forbidden imports: status-line rendering, setup and lifecycle modules.
Callers/tests: scripts/grok_statusline.py; tests/test_grok_statusline.py.
Verification: python3 -m unittest tests.test_grok_statusline.

Grok's status-line payload carries no plan rate limits; the plan limit comes from
`grok usage --json`, which needs Grok's background service and a login. Grok re-runs
a status-line script on every state change, so the network-backed command runs only
on a `refresh_interval` run and every other run reads the cache. Its JSON shape is
not documented, so `plan_windows` recognises windows by the fields they must carry
and returns nothing for a shape it cannot read: no plan segment beats a wrong one.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe

# The status line itself is killed at 10 seconds; leave room for the render.
FETCH_TIMEOUT_SECONDS = 4.0
# A reading older than this is no longer drawn: a stale budget reads as a current one.
MAX_AGE_SECONDS = 3600
MAX_WINDOWS = 3
_USED_PERCENT_KEYS = ("used_percentage", "used_percent", "usedPercent", "usedPercentage", "percent_used",
                      "percentUsed", "percent", "utilization")
_FRACTION_KEYS = ("used_fraction", "usedFraction", "fraction", "ratio")
_REMAINING_PERCENT_KEYS = ("remaining_percentage", "remaining_percent", "remainingPercent", "percentRemaining")
_USED_KEYS = ("used", "usage", "consumed", "spent")
_LIMIT_KEYS = ("limit", "max", "quota", "allowance", "total")
_MINUTE_KEYS = ("window_minutes", "windowMinutes", "period_minutes", "periodMinutes")
_NAME_KEYS = ("name", "window", "period", "kind", "label", "type")
_NUMBER_FIELDS = frozenset(_USED_PERCENT_KEYS + _FRACTION_KEYS + _REMAINING_PERCENT_KEYS
                           + _USED_KEYS + _LIMIT_KEYS + _MINUTE_KEYS)
_WINDOW_NAMES = frozenset(("five_hour", "5_hour", "5h", "seven_day", "7_day", "week", "weekly", "7d",
                           "month", "monthly", "30d", "day", "daily", "1d", "24h", "hour", "hourly", "1h"))
_WINDOW_GROUPS = _WINDOW_NAMES | {"limits", "rate_limits", "windows", "data"}


def cache_path() -> Path:
    return Path.home() / ".moru" / "grok-statusline" / "plan-usage.json"


def grok_binary() -> str:
    found = shutil.which("grok")
    if found:
        return found
    candidate = Path.home() / ".grok" / "bin" / "grok"
    return str(candidate) if os.access(candidate, os.X_OK) else ""


def fetch_plan_usage(binary: str | None = None, timeout: float = FETCH_TIMEOUT_SECONDS) -> Any:
    """`grok usage --json` parsed, or None when it is unavailable or not JSON."""

    command = binary if binary is not None else grok_binary()
    if not command:
        return None
    try:
        done = subprocess.run([command, "usage", "--json"], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    try:
        return json.loads(done.stdout)
    except ValueError:
        return None


def refresh_cache(binary: str | None = None, now: float | None = None) -> None:
    """Fetch once and record the result; a failed fetch keeps the last good reading."""

    data = fetch_plan_usage(binary)
    if data is None:
        return
    target = cache_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps({"fetched_at": time.time() if now is None else now, "data": data}),
                             encoding="utf-8")
        os.replace(temporary, target)
    except OSError:
        return


def cached_windows(now: float | None = None, max_age: float = MAX_AGE_SECONDS) -> list[tuple[str, float]]:
    return _cached_windows(now, max_age)[0]


def cached_window_display() -> tuple[list[tuple[str, float]], list[object] | None]:
    return _cached_windows(None, MAX_AGE_SECONDS, display=True)


def _cached_windows(
    now: float | None, max_age: float, *, display: bool = False,
) -> tuple[list[tuple[str, float]], list[object] | None]:
    payload = _cache_snapshot(now, max_age, display=display)
    result = None
    if payload and _plan_fields_only(payload["data"]):
        result = NativeProbe.request("--completion-probe", "grok-cached-windows", payload)
    return _select_windows(payload, result)


def _plan_fields_only(value: Any, depth: int = 0) -> bool:
    """Keep unknown API fields and free text local to the tolerant Python parser."""
    if depth > 4 or not isinstance(value, (list, dict)) or len(value) > 32:
        return False
    if isinstance(value, list):
        return all(_plan_fields_only(item, depth + 1) for item in value)
    for key, item in value.items():
        if key in _NUMBER_FIELDS:
            if type(item) in (int, float):
                continue
            if isinstance(item, str) and len(item) <= 32 and item.isascii() and _number(item) is not None:
                continue
        elif key in _NAME_KEYS and isinstance(item, str) and item.lower() in _WINDOW_NAMES:
            continue
        elif key in _WINDOW_GROUPS and _plan_fields_only(item, depth + 1):
            continue
        return False
    return True


def _cache_snapshot(now: float | None, max_age: float, *, display: bool) -> dict | None:
    try:
        record = json.loads(cache_path().read_text(encoding="utf-8"))
        fetched = float(record.get("fetched_at") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    current = time.time() if now is None else now
    data = record.get("data")
    payload = {
        "now": current, "max_age": max_age, "fetched": fetched, "data": data,
    }
    if display:
        payload["display"] = True
    return payload


def _select_windows(payload: dict | None, result: dict | None) -> tuple[list[tuple[str, float]], list[object] | None]:
    if payload is None:
        return [], None
    display = payload.get("display")
    windows = None
    if isinstance(result, dict) and (set(result) == {"windows"} or (display and set(result) == {"windows", "display"})):
        windows = result["windows"]
    if (isinstance(windows, list) and len(windows) <= MAX_WINDOWS
            and all(isinstance(row, list) and len(row) == 2
                    and isinstance(row[0], str) and 0 < len(row[0]) <= 8
                    and type(row[1]) is float and math.isfinite(row[1])
                    and 0 <= row[1] <= 100 for row in windows)
            and len({row[0] for row in windows}) == len(windows)):
        facts = result.get("display") if display else None
        if not isinstance(facts, list) or len(facts) != len(windows):
            facts = None
        return [(label, used) for label, used in windows], facts
    if payload["now"] - payload["fetched"] > payload["max_age"]:
        return [], None
    return plan_windows(payload["data"]), None


def plan_windows(data: Any) -> list[tuple[str, float]]:
    """Every recognisable usage window as (label, percent used), at most MAX_WINDOWS."""

    found: dict[str, float] = {}
    for key, entry in _candidates(data, "", 0):
        used = _used_percent(entry)
        label = _label(key, entry)
        if used is None or not label or label in found:
            continue
        found[label] = max(0.0, min(100.0, used))
        if len(found) >= MAX_WINDOWS:
            break
    return list(found.items())


def _candidates(value: Any, key: str, depth: int):
    if depth > 4:
        return
    if isinstance(value, dict):
        if _used_percent(value) is not None:
            yield key, value
            return
        for child_key, child in value.items():
            yield from _candidates(child, str(child_key), depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from _candidates(child, key, depth + 1)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().rstrip("%"))
        except ValueError:
            return None
    return None


def _first_number(entry: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        number = _number(entry.get(key))
        if number is not None:
            return number
    return None


def _used_percent(entry: dict) -> float | None:
    used = _first_number(entry, _USED_PERCENT_KEYS)
    if used is not None:
        return used
    fraction = _first_number(entry, _FRACTION_KEYS)
    if fraction is not None and 0 <= fraction <= 1:
        return fraction * 100
    remaining = _first_number(entry, _REMAINING_PERCENT_KEYS)
    if remaining is not None:
        return 100 - remaining
    amount, limit = _first_number(entry, _USED_KEYS), _first_number(entry, _LIMIT_KEYS)
    if amount is not None and limit:
        return amount / limit * 100
    return None


def _label(key: str, entry: dict) -> str:
    minutes = _first_number(entry, _MINUTE_KEYS)
    if minutes and minutes > 0:
        return _minutes_label(round(minutes))
    names = [str(entry.get(name) or "") for name in _NAME_KEYS] + [key]
    for name in (item.lower() for item in names if item):
        if "five_hour" in name or "5h" in name or "5_hour" in name:
            return "5h"
        if "seven_day" in name or "week" in name or "7d" in name or "7_day" in name:
            return "7d"
        if "month" in name or "30d" in name:
            return "30d"
        if "day" in name or "daily" in name or "24h" in name:
            return "1d"
        if "hour" in name:
            return "1h"
    name = next((item for item in names if item), "")
    return name[:8] if name and name.replace("_", "").isalnum() else ""


def _minutes_label(minutes: int) -> str:
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"
