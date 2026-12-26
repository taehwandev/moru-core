"""Tell an agent whether Android or iOS Live is running and whether its save reached the app.

Owner: reading ``<project>/.moru/live-device/events.jsonl``; the Moru app is the
only writer and appends every event a Devices Live plugin reports.
Allowed imports: the standard library, the sibling ``live_web_checks``
(file matching, time parsing, project-relative paths) and ``live_device_arm``
(armed Live, start/open/stop requests), and the bounded native probe transport.
Forbidden imports: the workflow route, the agent lifecycle and hook installers.
Callers/tests: agents following the ``live-device`` card; coverage lives in
``tests/test_live_device.py``.
Verification: run that module, then ``live_device.py status`` and ``check``
against a scratch project with a hand-written log.

A log line is ``{"time", "platform", "device", "event": {"event", "files",
"ms", "reason", "detail", ...}}`` with moru-live-events/1 inside. ``status``
exits 0 while devices run Live, 4 for preparation in progress or failure, and 5
when none does; when Moru offers Live (see ``live_device_arm``) it exits 3 while
a device does not run from this worktree (``start`` brings it here). ``start`` asks Moru to build and run from this worktree, ``open``
shows a deep link in the running app and ``stop`` hands the device back.
``check`` reports, per
device, the newest result for the given files: exit 0 when every device applied
it (or rebuilt and relaunched with it), 4 when one failed or its automatic
rebuild failed, 5 when a device has no result yet or is still rebuilding. Only the tail of a large log is read.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Optional

import live_device_arm
from live_web_checks import _relative, _same_file, _since_epoch, _strings
from support.native_probe_transport import NativeProbe

ARMED_EXIT = 3
PROBLEM_EXIT = 4
MISSING_EXIT = 5
TAIL_BYTES = 128 * 1024
MAX_PROBE_ROWS = 4096
RESULTS = {"applied", "unchanged", "failed", "needs_rebuild"}
_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_SUBCOMMAND_FLAGS: dict[str, tuple[str, ...]] = {
    "status": ("--help", "--project", "--json"),
    "check": ("--help", "--project", "--json", "--files", "--since"),
    "start": ("--help", "--project", "--json", "--platform", "--wait", "--link"),
    "open": ("--help", "--project", "--json", "--link"),
    "stop": ("--help", "--project", "--json"),
}


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_live_device_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _match_cli_flag(name: str, flags: tuple[str, ...]) -> tuple[str, Optional[str]]:
    if len(name) < 3 or not name.startswith("--"):
        return "none", None
    if name in flags:
        return "unique", name
    matches = [flag for flag in flags if flag.startswith(name)]
    return ("unique", matches[0]) if len(matches) == 1 else (("ambiguous", None) if matches else ("none", None))


def _ordinary_val(value: str) -> bool:
    return not value.startswith("-") or value == "-" or bool(_NEGATIVE_NUM_RE.match(value))


def _cli_reply(
    status_value: str, *, command: Optional[str] = None, project: str = ".", as_json: bool = False,
    files: Optional[list[str]] = None, since: Optional[str] = None, platform: Optional[str] = None,
    wait: float = 300.0, link: Optional[str] = None, exit_code: int = 0,
    error_kind: Optional[str] = None, error_detail: Optional[str] = None,
) -> dict[str, Any]:
    return {
        "status": status_value, "command": command, "project": project, "json": as_json,
        "files": list(files or []), "since": since, "platform": platform, "wait": wait, "link": link,
        "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
    }


def _parse_cli_args_python(argv: list[str]) -> Optional[dict[str, Any]]:
    err = lambda kind, detail: _cli_reply("error", exit_code=2, error_kind=kind, error_detail=detail)
    if not argv:
        return err("missing_command", "command")
    first = argv[0]
    if first == "--" or (first.startswith("-h") and first != "-h"):
        return None
    if first == "-h" or (len(first) >= 3 and "--help".startswith(first)):
        return _cli_reply("help")
    head, sep, _ = first.partition("=")
    if sep and len(head) >= 3 and "--help".startswith(head):
        return err("ignored_argument", "-h/--help")
    flags = _SUBCOMMAND_FLAGS.get(first)
    if flags is None:
        return err("invalid_command", first)
    project, as_json, files, since, platform, wait, link = ".", False, [], None, None, 300.0, None
    extras: list[str] = []
    after_dd, idx = False, 1
    while idx < len(argv):
        tok, idx = argv[idx], idx + 1
        if after_dd:
            extras.append(tok)
            continue
        if tok == "--":
            after_dd = True
            continue
        if tok == "-h":
            return _cli_reply("help")
        if tok.startswith("-h"):
            return None
        name, has_eq, inline = tok.partition("=")
        kind, matched = _match_cli_flag(name, flags)
        if kind == "ambiguous":
            return err("ambiguous_option", name)
        if kind == "none":
            extras.append(tok)
            continue
        if matched == "--help":
            return err("ignored_argument", "-h/--help") if has_eq else _cli_reply("help")
        if matched == "--json":
            if has_eq:
                return err("ignored_argument", "--json")
            as_json = True
            continue
        if matched == "--files":
            collected: list[str] = [inline] if has_eq else []
            while not has_eq and idx < len(argv) and _ordinary_val(argv[idx]):
                collected.append(argv[idx])
                idx += 1
            if not collected:
                return err("expected_argument", "--files")
            files = collected
            continue
        if has_eq:
            val = inline
        elif idx < len(argv) and _ordinary_val(argv[idx]):
            val, idx = argv[idx], idx + 1
        else:
            return err("expected_argument", matched)
        if matched == "--project":
            project = val
        elif matched == "--since":
            since = val
        elif matched == "--link":
            link = val
        elif matched == "--platform":
            if val not in ("android", "ios"):
                return err("invalid_choice", "--platform")
            platform = val
        elif matched == "--wait":
            trimmed = val.strip()
            if not trimmed:
                return err("invalid_float", "--wait")
            if "_" in trimmed or not trimmed.isascii() or "inf" in trimmed.lower() or "nan" in trimmed.lower():
                return None
            try:
                parsed_wait = float(trimmed)
            except ValueError:
                return err("invalid_float", "--wait")
            if not math.isfinite(parsed_wait):
                return None
            wait = parsed_wait
    if first == "open" and link is None:
        return err("missing_required", "--link")
    if extras:
        return err("unrecognized_arguments", " ".join(extras))
    return _cli_reply("ok", command=first, project=project, as_json=as_json, files=files, since=since,
                      platform=platform, wait=wait, link=link)


def _parse_cli_args(argv: list[str]) -> Optional[dict[str, Any]]:
    fallback = _parse_cli_args_python(argv)
    return None if fallback is None else _exact_live_device_policy("live-device-cli-parse", {"argv": list(argv)}, fallback)


def _format_entry_body_python(row: dict[str, Any], rebuild_outcome: Optional[str]) -> str:
    kind = str(row.get("event", ""))
    files = ", ".join(_strings(row.get("files"))) or "(no files)"
    text = f"{kind} {row.get('time', '?')} {files}"
    if isinstance(row.get("ms"), int):
        text += f" in {row['ms'] / 1000:.1f}s"
    if kind == "needs_rebuild":
        text += {"ready": "; rebuilt and relaunched", "failed": "; the automatic rebuild failed (see status)"}.get(
            rebuild_outcome, "; rebuilding and relaunching by itself")
    for key in ("reason", "detail"):
        if row.get(key):
            text += f"; {key}: {str(row[key]).splitlines()[0]}"
    return text


def _evaluate_outcome_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "save_result":
        kind = payload.get("kind")
        if kind is None:
            return {"state": "pending", "rebuild_outcome": None}
        if kind == "needs_rebuild":
            outcome = next((str(ev.get("event", "")) for ev in payload.get("later_events", [])
                            if str(ev.get("event", "")) == "ready"
                            or (str(ev.get("event", "")) == "failed" and ev.get("reason") == "prepare")), None)
            return {"state": {"ready": "ok", "failed": "problem"}.get(outcome, "pending"), "rebuild_outcome": outcome}
        return {"state": {"applied": "ok", "unchanged": "ok", "failed": "problem"}.get(kind, "pending"),
                "rebuild_outcome": None}
    if mode == "check_verdict":
        states = set(payload.get("states", []))
        code = PROBLEM_EXIT if "problem" in states else MISSING_EXIT if "pending" in states else 0
        return {"exit_code": code, "status": {0: "ok", PROBLEM_EXIT: "problems", MISSING_EXIT: "pending"}[code]}
    if mode == "status_verdict":
        armed_codes = payload.get("armed_codes")
        if armed_codes is not None:
            return {"exit_code": next((c for c in (PROBLEM_EXIT, ARMED_EXIT) if c in armed_codes), 0)}
        return {"exit_code": PROBLEM_EXIT if payload.get("has_preparation") else 0 if payload.get("has_live") else MISSING_EXIT}
    if mode == "ready_line":
        since = payload["since"]
        for row in reversed(payload.get("entries", [])):
            kind = str(row.get("event", ""))
            if kind == "preparing":
                return {"line": None}
            moment = row.get("moment") or 0.0
            if kind == "ready":
                return {"line": f"ready for {row.get('package', '?')}" if moment >= since else None}
            if kind == "failed" and row.get("reason") == "prepare" and moment >= since:
                return {"line": _format_entry_body_python(row, None)}
        return {"line": None}
    raise ValueError(f"unsupported outcome mode: {mode}")


def _evaluate_outcome_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _exact_live_device_policy("live-device-outcome-policy", {"mode": mode, **payload},
                                     _evaluate_outcome_policy_python(mode, payload))


def _format_describe_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    name = payload["name"]
    if mode == "describe":
        row = payload.get("entry")
        return {"line": f"{name}: no result yet" if row is None else f"{name}: {_format_entry_body_python(row, payload.get('rebuild_outcome'))}"}
    if mode == "live_line":
        prep = payload.get("preparation")
        if prep is not None:
            return {"line": f"{name}: {_format_entry_body_python(prep, None)}"}
        last = payload["last"]
        app = payload["ready_package"] if payload.get("ready_package") is not None else "?"
        return {"line": f"{name}: Live on for {app}, last {last.get('event', '')} {last.get('time', '?')}"}
    raise ValueError(f"unsupported describe mode: {mode}")


def _format_describe_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _exact_live_device_policy("live-device-describe-policy", {"mode": mode, **payload},
                                     _format_describe_policy_python(mode, payload))


def _evaluate_arm_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "describe":
        name = f"{payload.get('platform', '?')} {payload.get('device', '?')}"
        if payload.get("owned"):
            return {"line": f"{name}: Live runs from this worktree ({payload.get('state', '?')})"}
        if payload.get("owner"):
            return {"line": f"{name}: Live runs from {payload['owner']}; run live_device.py start to bring it to this worktree (no reinstall)"}
        return {"line": f"{name}: Live is not running; run live_device.py start to run it from this worktree"}
    if mode == "start_plan":
        flags = payload["owned_flags"]
        if not flags:
            return {"available": False, "action": "unavailable", "fresh": False, "exit_code": MISSING_EXIT,
                    "message": "Live is not available for this project; build and run as usual"}
        fresh = not all(flags)
        return {"available": True, "action": "request_start" if fresh else ("request_open" if payload["has_link"] else "noop"),
                "fresh": fresh, "exit_code": 0, "message": None}
    if mode == "wait_verdict":
        rows = payload["results"]
        lines = [f"{r['name']}: {r.get('result') or 'still preparing'}" for r in rows]
        code = (MISSING_EXIT if any(r.get("result") is None for r in rows)
                else PROBLEM_EXIT if any(str(r.get("result", "")).startswith("failed") for r in rows if r.get("result")) else 0)
        return {"exit_code": code, "lines": lines}
    if mode == "send_plan":
        names = payload["owned_names"]
        if not names:
            return {"allowed": False, "exit_code": MISSING_EXIT,
                    "lines": ["Live does not run from this worktree; run live_device.py start first"]}
        what = f"open {payload.get('link')}" if payload["action"] == "open" else "stop"
        return {"allowed": True, "exit_code": 0, "lines": [f"{n}: asked Moru to {what}" for n in names]}
    raise ValueError(f"unsupported arm mode: {mode}")


def _evaluate_arm_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _exact_live_device_policy("live-device-arm-policy", {"mode": mode, **payload},
                                     _evaluate_arm_policy_python(mode, payload))


def events_log(project: Path) -> Path:
    return project / ".moru" / "live-device" / "events.jsonl"


def read_events(project: Path, tail_bytes: int = TAIL_BYTES) -> list[dict]:
    """The well-formed entries in the last ``tail_bytes`` of the log, oldest first."""
    try:
        with events_log(project).open("rb") as handle:
            start = max(handle.seek(0, os.SEEK_END) - tail_bytes, 0)
            handle.seek(start)
            data = handle.read()
    except OSError:
        return []
    if start > 0:
        data = data.split(b"\n", 1)[1] if b"\n" in data else b""
    entries = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("event"), dict):
            entries.append(entry)
    return entries


def _kind(entry: dict) -> str:
    return str(entry["event"].get("event", ""))


def by_device(entries: list[dict]) -> dict[str, list[dict]]:
    devices: dict[str, list[dict]] = {}
    for entry in entries:
        devices.setdefault(f"{entry.get('platform', '?')} {entry.get('device', '?')}", []).append(entry)
    return devices


def live_devices(entries: list[dict]) -> dict[str, list[dict]]:
    """Devices whose last event is not ``stopped``, with their events."""
    groups = by_device(entries)
    if not 1 < len(groups) <= MAX_PROBE_ROWS:
        return {name: items for name, items in groups.items() if _kind(items[-1]) != "stopped"}
    stopped = [_kind(items[-1]) == "stopped" for items in groups.values()]
    if not any(stopped):
        return groups
    if all(stopped):
        return {}
    expected = [i for i, ended in enumerate(stopped) if not ended]
    try:
        indices = _exact_live_device_policy(
            "live-device-active", {"stopped": stopped}, {"indices": expected},
        )["indices"]
    except OSError:
        indices = expected
    names = list(groups)
    return {names[i]: groups[names[i]] for i in indices}


def _preparation_result(items: list[dict]) -> Optional[dict]:
    """A new preparation owns the session until ready, even after an old ready."""
    for entry in reversed(items):
        kind = _kind(entry)
        if kind == "ready":
            return None
        if kind == "preparing" or (kind == "failed" and entry["event"].get("reason") == "prepare"):
            return entry
    return None


def result_for(items: list[dict], files: list[str], since: Optional[float]) -> tuple[str, Optional[dict]]:
    """(``ok``, ``problem`` or ``pending``, the deciding entry) for one device's events."""
    for index in range(len(items) - 1, -1, -1):
        entry = items[index]
        moment = _since_epoch(entry.get("time", ""))
        if since is not None and (moment is None or moment < since):
            break
        kind = _kind(entry)
        touched = _strings(entry["event"].get("files"))
        if files and not any(_same_file(have, want) for have in touched for want in files):
            continue
        if kind == "applying" or kind in RESULTS:
            return _save_result(items, index)
    return "pending", None


def _save_result(items: list[dict], index: Optional[int]) -> tuple[str, Optional[dict]]:
    if index is None:
        return "pending", None
    entry = items[index]
    kind = _kind(entry)
    if kind == "needs_rebuild":
        # The plugin rebuilds and relaunches by itself.
        outcome = _rebuild_outcome(items[index + 1:])
        return {"ready": "ok", "failed": "problem"}.get(outcome, "pending"), entry
    return {"applied": "ok", "unchanged": "ok", "failed": "problem"}.get(kind, "pending"), entry


def _rebuild_outcome(later: list[dict]) -> Optional[str]:
    """How the plugin's own rebuild after a ``needs_rebuild`` ended: ``ready``, ``failed`` (preparation), or None."""
    for entry in later:
        kind = _kind(entry)
        if kind == "ready" or (kind == "failed" and entry["event"].get("reason") == "prepare"):
            return kind
    return None


def describe(name: str, entry: Optional[dict], items: list[dict]) -> str:
    if entry is None:
        return f"{name}: no result yet"
    row = {"time": entry.get("time", "?"), **entry["event"]}
    outcome = _rebuild_outcome(items[items.index(entry) + 1:]) if _kind(entry) == "needs_rebuild" else None
    return f"{name}: {_format_entry_body_python(row, outcome)}"


def _ready_index(events: list[list[Any]]) -> Optional[int]:
    selected = None
    for index in reversed(range(len(events))):
        kind, current = events[index]
        if kind == "preparing" or (kind == "ready" and not current):
            break
        if current:
            selected = index
            break
    if not events or len(events) > MAX_PROBE_ROWS:
        return selected
    return _exact_live_device_policy(
        "live-device-ready-selection", {"events": events}, {"index": selected},
    )["index"]


def ready_line(project: Path, name: str, since: float) -> Optional[str]:
    """How ``name``'s newest start ended at or after ``since``: ready or failed; None while it prepares."""
    candidates, events = [], []
    for entry in by_device(read_events(project)).get(name, []):
        kind = _kind(entry)
        if kind not in ("ready", "preparing") and not (
            kind == "failed" and entry["event"].get("reason") == "prepare"
        ):
            continue
        candidates.append(entry)
        events.append([kind, (_since_epoch(entry.get("time", "")) or 0.0) >= since])
    index = _ready_index(events)
    if index is None:
        return None
    entry = candidates[index]
    ev = entry["event"]
    if _kind(entry) == "ready":
        return f"ready for {ev.get('package', '?')}"
    return _format_entry_body_python({**ev, "time": entry.get("time", "?")}, None)


def _live_line(name: str, last: dict, ready: Optional[dict], preparation: Optional[dict]) -> str:
    if preparation is not None:
        return describe(name, preparation, [])
    app = ready["event"].get("package", "?") if ready else "?"
    return f"{name}: Live on for {app}, last {_kind(last)} {last.get('time', '?')}"


def _log_absent_or_empty(project: Path) -> bool:
    try:
        metadata = events_log(project).stat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(metadata.st_mode) and metadata.st_size == 0


def armed_status(project: Path, devices: list[dict], *, after_empty_check: bool = False) -> int:
    """``status`` when Moru armed Live: this worktree's devices as before, the others by owner."""
    live = None
    codes = []
    for device in devices:
        name = f"{device.get('platform')} {device.get('device')}"
        mine = live_device_arm.owned_by(device, project)
        if mine and live is None:
            # The app may have appended events during the armed-device lookup.
            live = {} if after_empty_check and _log_absent_or_empty(project) else _status_rows(project)
        if mine and live is not None and name in live:
            last, ready, preparation = live[name]
            print(_live_line(name, last, ready, preparation))
            codes.append(PROBLEM_EXIT if preparation is not None else 0)
        else:
            print(live_device_arm.describe(device, project))
            codes.append(ARMED_EXIT)
    return next((code for code in (PROBLEM_EXIT, ARMED_EXIT) if code in codes), 0)


def _select_rows(operation: str, groups: list, width: int, **query) -> Optional[list[list[Optional[int]]]]:
    if not groups:
        return None
    result = NativeProbe.request("--completion-probe", operation, {"groups": groups, **query})
    if type(result) is not dict or set(result) != {"indices"}:
        return None
    indices = result["indices"]
    if not isinstance(indices, list) or len(indices) != len(groups):
        return None
    for selection, rows in zip(indices, groups):
        if (not isinstance(selection, list) or len(selection) != width
                or any(index is not None and (type(index) is not int or not 0 <= index < len(rows))
                       for index in selection)):
            return None
    return indices


def _status_snapshot(project: Path) -> Optional[dict[str, tuple[dict, Optional[dict], Optional[dict]]]]:
    try:
        if not NativeProbe.available():
            return None
        metadata = events_log(project).stat()
        if not stat.S_ISREG(metadata.st_mode) or not metadata.st_size:
            return None
        reply = NativeProbe.request("--completion-probe", "live-device-status-snapshot", {"project": str(project)})
    except OSError:
        return None
    if type(reply) is not dict or set(reply) != {"devices"} or type(reply["devices"]) is not list:
        return None
    decoded = {}
    for rows in reply["devices"]:
        if (type(rows) is not list or len(rows) != 3 or type(rows[0]) is not str
                or any(line is not None and type(line) is not str for line in rows)):
            return None
        try:
            last, ready, preparation = [json.loads(line) if line is not None else None for line in rows]
        except (ValueError, TypeError, RecursionError):
            return None
        if any(type(entry) is not dict or type(entry.get("event")) is not dict
               or type(entry.get("device", "?")) is not str or type(entry.get("platform", "?")) is not str
               or type(entry["event"].get("event", "")) is not str
               for line, entry in zip(rows, (last, ready, preparation)) if line is not None):
            return None
        name = f"{last.get('platform', '?')} {last.get('device', '?')}"
        if name in decoded or _kind(last) == "stopped":
            return None
        if any(entry.get(key, "?") != last.get(key, "?")
               for entry in (ready, preparation) if entry is not None for key in ("platform", "device")):
            return None
        if ((ready is not None and _kind(ready) != "ready")
                or (preparation is not None and _preparation_result([preparation]) is None)
                or (_kind(last) == "ready" and (rows[0] != rows[1] or preparation is not None))
                or (_preparation_result([last]) is not None and rows[0] != rows[2])):
            return None
        decoded[name] = last, ready, preparation
    return decoded


def _status_rows(project: Path) -> dict[str, tuple[dict, Optional[dict], Optional[dict]]]:
    native = _status_snapshot(project)
    if native is not None:
        return native
    rows = {}
    for name, items in live_devices(read_events(project)).items():
        preparation = _preparation_result(items)
        ready = None if preparation else next((row for row in reversed(items) if _kind(row) == "ready"), None)
        rows[name] = items[-1], ready, preparation
    return rows


def _save_selection(
    live: dict[str, list[dict]], files: list[str], since: Optional[float],
) -> Optional[list[list[Optional[int]]]]:
    if sum(map(len, live.values())) > MAX_PROBE_ROWS:
        return None
    try:
        groups = [[(_kind(row), _since_epoch(row.get("time", "")) if since is not None else None,
                    _strings(row["event"].get("files")) if files else []) for row in rows]
                  for rows in live.values()]
    except (OSError, OverflowError):
        return None
    flags = [[row["event"].get("reason") == "prepare" for row in rows] for rows in live.values()]
    pairs = _select_rows("live-device-check-selection", groups, 2, files=files, since=since, prepare_failed=flags)
    if pairs is None:
        return None
    # Bind to this log snapshot. An in-range stale success can hide a later
    # preparation failure, failed compile, pending save or timestamp cutoff.
    for items, group, (preparation, save) in zip(live.values(), groups, pairs):
        problem = _preparation_result(items)
        if problem is not None:
            if preparation is None or items[preparation] is not problem or save is not None:
                return None
            continue
        if preparation is not None:
            return None
        latest = None
        for i in reversed(range(len(group))):
            kind, moment, touched = group[i]
            if since is not None and (moment is None or moment < since):
                break
            if kind == "applying" or kind in RESULTS:
                if not files or any(_same_file(have, want) for have in touched for want in files):
                    latest = i
                    break
        if latest != save:
            return None
    return pairs


def status(project: Path, args: argparse.Namespace) -> int:
    armed = live_device_arm.armed_devices(project)
    if armed and not args.json:
        return armed_status(project, armed)
    live = _status_rows(project)
    if args.json:
        print(json.dumps({name: last for name, (last, _, _) in live.items()}))
    elif not live:
        print("Live is off")
    else:
        for name, row in live.items():
            print(_live_line(name, *row))
    problem = any(preparation is not None for _, _, preparation in live.values())
    return PROBLEM_EXIT if problem else 0 if live else MISSING_EXIT


def check(project: Path, args: argparse.Namespace) -> int:
    live = live_devices(read_events(project))
    armed = live_device_arm.armed_devices(project)
    if not live and armed and not args.json:
        # Live runs, but not from this worktree: the save cannot have reached the app.
        return armed_status(project, armed, after_empty_check=True)
    if not live:
        print(json.dumps({"status": "off", "devices": {}}) if args.json else "Live is off")
        return MISSING_EXIT
    files = [_relative(project, raw) for raw in args.files]
    since = _since_epoch(args.since) if args.since else None
    indices = _save_selection(live, files, since)
    selected = dict(zip(live, indices)) if indices is not None else {}
    results = {}
    for name, items in live.items():
        if name in selected:
            preparation, save = selected[name]
            results[name] = ("problem", items[preparation]) if preparation is not None else _save_result(items, save)
        else:
            problem = _preparation_result(items)
            results[name] = ("problem", problem) if problem is not None else result_for(items, files, since)
    states = {state for state, _ in results.values()}
    code = PROBLEM_EXIT if "problem" in states else MISSING_EXIT if "pending" in states else 0
    if args.json:
        print(json.dumps({"status": {0: "ok", PROBLEM_EXIT: "problems", MISSING_EXIT: "pending"}[code],
                          "devices": {name: {"state": state, "entry": entry} for name, (state, entry) in results.items()}}))
    else:
        for name, (_, entry) in results.items():
            print(describe(name, entry, live[name]))
    return code


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Android/iOS Live state and save results for agents.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "check", "start", "open", "stop"):
        command = commands.add_parser(name)
        command.add_argument("--project", default=".")
        command.add_argument("--json", action="store_true")
        if name == "check":
            command.add_argument("--files", nargs="+", default=[])
            command.add_argument("--since", default=None)
        if name == "start":
            command.add_argument("--platform", choices=("android", "ios"), default=None)
            command.add_argument("--wait", type=float, default=300.0, help="seconds to wait for ready; 0 returns at once")
        if name in ("start", "open"):
            command.add_argument("--link", required=name == "open", default=None)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv) if (not raw_argv or raw_argv[0] not in ("status", "check")) else None
    if parsed is not None and parsed["status"] == "ok":
        args = argparse.Namespace(
            command=parsed["command"], project=parsed["project"], json=parsed["json"],
            files=parsed["files"], since=parsed["since"], platform=parsed["platform"],
            wait=parsed["wait"], link=parsed["link"],
        )
    else:
        args = parser.parse_args(argv)
    project = Path(args.project).expanduser().resolve()
    if args.command in ("status", "check"):
        return status(project, args) if args.command == "status" else check(project, args)
    if args.command == "start":
        code, lines = live_device_arm.start(project, args.platform, args.link, args.wait,
                                            lambda name, since: ready_line(project, name, since))
    else:
        code, lines = live_device_arm.send(project, args.command, getattr(args, "link", None))
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
