"""Aggregate Codex rollout accounting without emitting rollout contents.

owner: goal turn usage; allowed imports: standard library; forbidden imports:
provider, Spill, and HQ writes; callers/tests: agent-os-status.py,
tests/test_agent_goal_usage.py; verification: goal usage CLI and unit tests.
"""

from collections import Counter
import json
import math
from statistics import median

from support.native_probe_transport import NativeProbe


def _exact_nested_match(actual, expected):
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(_exact_nested_match(actual[k], expected[k]) for k in expected)
    return actual == expected


def _object(value):
    return value if isinstance(value, dict) else {}


def _tokens(usage, key):
    value = usage.get(key)
    return value if type(value) is int and value >= 0 else 0


def _cohort(turns, *, _use_native=True):
    cost = sorted(turn["freshInput"] + turn["output"] for turn in turns)
    calls = sorted(turn["usageRecords"] for turn in turns)
    top = math.ceil(len(turns) / 10)
    total = sum(cost)
    expected = {
        "turns": len(turns),
        "zeroUsageRecordTurns": calls.count(0),
        "usageRecords": sum(calls),
        "freshInput": sum(turn["freshInput"] for turn in turns),
        "cachedInput": sum(turn["cachedInput"] for turn in turns),
        "cacheWriteInput": sum(turn["cacheWriteInput"] for turn in turns),
        "output": sum(turn["output"] for turn in turns),
        "freshInputPlusOutputMedian": median(cost) if cost else None,
        "freshInputPlusOutputP90": cost[math.ceil(len(cost) * .9) - 1] if cost else None,
        "usageRecordsMedian": median(calls) if calls else None,
        "usageRecordsP90": calls[math.ceil(len(calls) * .9) - 1] if calls else None,
        "topDecileTokenShare": sum(cost[-top:]) / total if total else None,
    }
    if _use_native and len(turns) <= 4096 and total <= (1 << 53):
        rows = [
            {k: int(t.get(k, 0)) for k in ("usageRecords", "freshInput", "cachedInput", "cacheWriteInput", "output")}
            for t in turns
        ]
        reply = NativeProbe.request("--completion-probe", "os-status-goal-usage-policy", {
            "kind": "summarize_cohort", "turns": rows,
        })
        if _exact_nested_match(reply, expected):
            return reply
    return expected


def goal_usage(lines, *, work_type="unknown"):
    """Read one ordered rollout. Use recorded boundaries, never timestamps or prompt content."""
    lines_list = list(lines)
    turns = {}
    active = None
    ordinals = set()
    coverage = Counter({
        "invalidLines": 0, "duplicateRecords": 0, "orphanUsageRecords": 0,
        "unkeyedUsageRecords": 0, "usageWithoutTotals": 0, "supersededTurns": 0,
    })
    cumulative = None

    for line in lines_list:
        try:
            entry = _object(json.loads(line))
        except (ValueError, RecursionError):
            coverage["invalidLines"] += 1
            active = None
            continue
        if entry.get("type") != "event_msg":
            continue
        event = _object(entry.get("payload"))
        kind = event.get("type")
        ordinal = entry.get("ordinal")
        if type(ordinal) is int:
            if ordinal in ordinals:
                if kind == "token_count":
                    coverage["duplicateRecords"] += 1
                continue
            ordinals.add(ordinal)

        turn_id = event.get("turn_id")
        if kind == "task_started" and isinstance(turn_id, str) and turn_id:
            attribution = _object(event.get("turn_attribution"))
            trigger = attribution.get("turn_trigger") if attribution.get("turn_id") == turn_id else None
            cohort = {"goal": "goal", "user": "manual"}.get(str(trigger), "unknown")
            if turn_id not in turns:
                # A rollout is one thread. A new start supersedes an abandoned or truncated turn.
                if active is not None:
                    coverage["supersededTurns"] += 1
                turns[turn_id] = (cohort, Counter())
                active = turn_id
        elif kind in ("task_complete", "turn_aborted") and isinstance(turn_id, str):
            if turn_id == active:
                active = None
        elif kind == "token_count":
            info = _object(event.get("info"))
            last = _object(info.get("last_token_usage"))
            input_tokens = _tokens(last, "input_tokens")
            output = _tokens(last, "output_tokens")
            if not (input_tokens or output):
                continue
            if type(ordinal) is not int:
                coverage["unkeyedUsageRecords"] += 1
                continue
            total = _tokens(_object(info.get("total_token_usage")), "total_tokens")
            if total and total == cumulative:
                coverage["duplicateRecords"] += 1
                continue
            if total:
                cumulative = total
            else:
                coverage["usageWithoutTotals"] += 1
            if active is None:
                coverage["orphanUsageRecords"] += 1
                continue
            counts = turns[active][1]
            cached = min(input_tokens, _tokens(last, "cached_input_tokens"))
            counts.update({
                "usageRecords": 1,
                "freshInput": input_tokens - cached,
                "cachedInput": cached,
                "cacheWriteInput": _tokens(last, "cache_write_input_tokens"),
                "output": output,
            })

    cohorts = {"goal": [], "manual": [], "unknown": []}
    for name, counts in turns.values():
        cohorts[name].append(counts)
    expected = {
        "schemaVersion": 1,
        "workType": work_type,
        "goal": _cohort(cohorts["goal"], _use_native=False),
        "coverage": {
            **coverage,
            "openTurns": int(active is not None),
            "manualTurns": len(cohorts["manual"]),
            "manualUsageRecords": sum(turn["usageRecords"] for turn in cohorts["manual"]),
            "unknownTurns": len(cohorts["unknown"]),
            "unknownUsageRecords": sum(turn["usageRecords"] for turn in cohorts["unknown"]),
        },
    }
    if (
        len(lines_list) <= 4096 and all(isinstance(line, str) for line in lines_list)
        and sum(len(line) for line in lines_list) <= 512 * 1024
        and not any("NaN" in line or "Infinity" in line for line in lines_list)
    ):
        reply = NativeProbe.request("--completion-probe", "os-status-goal-usage-policy", {
            "kind": "aggregate_rollout", "lines": lines_list, "work_type": str(work_type),
        })
        if _exact_nested_match(reply, expected):
            return reply
    return expected
