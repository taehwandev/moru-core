"""Atomic adapter for the private native transcript session tally.

Owner: NativeOverhead. Allowed imports: stdlib and NativeProbe. Forbidden:
transcript parsing, provider calls, state writes, installers. Callers/tests:
claude_transcript_overhead; native overhead parity and refusal tests.
"""
from __future__ import annotations

import collections
import datetime as dt
import os

from support.native_probe_transport import NativeProbe


class NativeOverhead:
    @staticmethod
    def measure(path, roots, shared, window):
        rows = NativeOverhead.measure_many([path], roots, shared, window)
        return rows[0] if rows is not None else None

    @staticmethod
    def measure_many(paths, roots, shared, window):
        if (type(paths) is not list or not 1 <= len(paths) <= 8 or any(type(p) is not str for p in paths)
                or type(roots) is not list
                or any(type(root) is not str for root in roots)
                or type(shared) is not dict or set(shared) != {"notes", "denials", "hook_latency"}
                or any(type(shared[key]) is not collections.Counter for key in ("notes", "denials"))
                or type(shared["hook_latency"]) is not collections.defaultdict
                or shared["hook_latency"].default_factory is not list
                or any(type(v) is not list for v in shared["hook_latency"].values())
                or any(type(k) is not str or type(v) is not int
                       for name in ("notes", "denials") for k, v in shared[name].items())
                or type(window) is not tuple or len(window) != 2):
            return None
        stamps = []
        for value in window:
            if value is not None and (type(value) is not dt.datetime
                    or (value.tzinfo is not None and type(value.tzinfo) is not dt.timezone)):
                return None
            stamps.append(value.isoformat() if value is not None else None)
        single = len(paths) == 1
        selection = {"path": paths[0]} if single else {"paths": paths}
        value = NativeProbe.request("--overhead-probe", "session",
                                    {**selection, "roots": roots, "window": stamps})
        if single:
            values = [value]
        elif type(value) is dict and set(value) == {"sessions"}:
            values = value["sessions"]
        else:
            return None
        if type(values) is not list or len(values) != len(paths):
            return None
        validated = []
        for path, item in zip(paths, values):
            if (not single and type(item) is dict and set(item) == {"fallback"}
                    and type(item["fallback"]) is int and item["fallback"] == len(validated)):
                validated.append(None)
                continue
            result = NativeOverhead._validate(item)
            if result is None:
                return None
            row, delta = result
            if not single and (row["file"] != os.path.basename(path)
                               or row["project_dir"] != os.path.basename(os.path.dirname(path))):
                return None
            validated.append((row, delta))
        # Validate the entire response before touching counters. Replay only
        # explicit declines in position so tied leaders keep encounter order.
        rows = []
        for path, result in zip(paths, validated):
            if result is None:
                from claude_transcript_overhead import measure_session
                rows.append(measure_session(path, roots, shared, window))
                continue
            row, delta = result
            rows.append(row)
            for name in ("notes", "denials"):
                shared[name].update(delta[name])
            for key, values in delta["hook_latency"].items():
                shared["hook_latency"][key].extend(values)
        return rows

    @staticmethod
    def _validate(value):
        from claude_transcript_overhead import COUNTERS
        if type(value) is not dict or set(value) != {"row", "shared"}:
            return None
        row, delta = value["row"], value["shared"]
        keys = set(COUNTERS) | {"file", "project_dir", "cwd", "first_ts", "last_ts", "tools",
                               "lifecycle_calls", "tok_total", "moru_injected_tokens_est", "moru_core"}
        if type(row) is not dict or set(row) != keys or type(delta) is not dict:
            return None
        if set(delta) != {"notes", "denials", "hook_latency"}:
            return None
        if (any(type(row[k]) is not int for k in (*COUNTERS, "tok_total", "moru_injected_tokens_est"))
                or any(type(row[k]) is not str for k in ("file", "project_dir"))
                or (row["cwd"] is not None and type(row["cwd"]) is not str)
                or type(row["moru_core"]) is not bool):
            return None
        for mapping in (row["tools"], row["lifecycle_calls"], delta["notes"], delta["denials"]):
            if type(mapping) is not dict or any(type(k) is not str or type(v) is not int for k, v in mapping.items()):
                return None
        if type(delta["hook_latency"]) is not dict or any(
                type(k) is not str or type(v) is not list or any(type(n) not in (int, float) for n in v)
                for k, v in delta["hook_latency"].items()):
            return None
        row = row.copy()
        for key in ("first_ts", "last_ts"):
            if row[key] is not None:
                if type(row[key]) is not str:
                    return None
                try:
                    row[key] = dt.datetime.fromisoformat(row[key])
                except ValueError:
                    return None
        for key in ("tools", "lifecycle_calls"):
            row[key] = collections.Counter(row[key])
        return row, delta
