#!/usr/bin/env python3
"""Report Moru workflow overhead across local Claude Code sessions.

Owner: the before/after overhead measurement for maintenance audit H10.
Allowed imports: the standard library, claude_transcript_overhead and the
source-bound native overhead adapters.
Forbidden: Moru state, gate records, provider calls and writes other than the
requested --out/--md files. Callers/tests: docs/maintenance-audit.md,
tests/test_moru_overhead_report.py.

Usage:
  python3 -I scripts/moru_overhead_report.py [--days 30] [--since ISO] [--until ISO]
      [--projects-dir ~/.claude/projects] [--timings ~/.moru/timings.jsonl]
      [--moru-root <checkout>] [--alias-root <old checkout>] [--exclude-session ID]
      [--include-subagents] [--out report.json] [--md report.md]

It reads only local transcripts and timing records and prints aggregates. Only
transcript entries inside the window count, so a session that spans a change is
split at the window edge. Rerun with the same window flags after a change to
compare before and after; timings.jsonl is summarized whole.
The isolated CLI uses the matching Rust launcher for supported stdout reports.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_transcript_overhead import measure_session, new_shared_counters, parse_timestamp  # noqa: E402
from support.native_overhead import NativeOverhead  # noqa: E402
from support.native_overhead_report import NativeOverheadReport, native_report_leaders, render_report_pair  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402

_COMPARE_SHARE_KEYS = (
    "lifecycle_share_of_tool_calls_pct",
    "guidance_read_share_of_reads_pct",
    "injected_tokens_vs_new_input_pct",
)
_COMPARE_MEDIAN_KEYS = ("lifecycle_total", "moru_injected_tokens_est")
_DEFAULT_BUDGET_THRESHOLDS = {
    "max_lifecycle_share_pct": 25.0,
    "max_injected_tokens_pct": 20.0,
    "max_hook_p90_ms": 250.0,
}


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_overhead_policy(operation: str, payload: dict, fallback: dict, *, native: bool = True) -> dict:
    if not native or not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _resolve_default_root(checkout_path: str) -> str:
    container = Path(checkout_path).parent
    if container.name.endswith("-worktrees") and len(container.name) > len("-worktrees"):
        return str(container.with_name(container.name[: -len("-worktrees")]))
    return checkout_path


def _plan_cli_policy_python(payload: dict) -> dict:
    default_root = _resolve_default_root(payload["checkout_path"])
    effective = payload["moru_root"] if payload.get("moru_root") is not None else default_root
    normalized = [root.rstrip("/") for root in [effective, *payload["alias_roots"]] if root]
    out, md = payload.get("out") or None, payload.get("md") or None
    eligible = (
        bool(payload["has_loader"]) and bool(payload["isolated"])
        and payload.get("stdout_encoding") == "utf-8"
        and payload["launcher_backend"] in ("auto", "rust")
        and out is None and md is None
    )
    output_mode = (
        "both" if out and md else "json_file" if out else "stdout_and_md" if md else "stdout_only"
    )
    return {
        "default_moru_root": default_root, "effective_moru_root": effective,
        "normalized_roots": normalized, "native_stdout_eligible": eligible, "output_mode": output_mode,
    }


def _plan_cli_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_overhead_policy("overhead-report-cli-plan", payload, _plan_cli_policy_python(payload), native=native)


def _filter_candidates_policy_python(payload: dict) -> dict:
    since, excludes, batch_size = float(payload["since_epoch"]), payload["exclude_sessions"], int(payload["batch_size"])
    eligible: list[str] = []
    skipped: dict[str, int] = {}
    for row in payload["candidates"]:
        if not row["readable"]:
            skipped["unreadable"] = skipped.get("unreadable", 0) + 1
            continue
        if float(row["mtime_epoch"]) < since:
            skipped["before_window"] = skipped.get("before_window", 0) + 1
        elif any(skip in row["basename"] for skip in excludes):
            skipped["excluded_session"] = skipped.get("excluded_session", 0) + 1
        else:
            eligible.append(row["path"])
    batches = [eligible[offset:offset + batch_size] for offset in range(0, len(eligible), batch_size)]
    return {
        "eligible_paths": eligible, "batches": batches, "skipped_counts": dict(sorted(skipped.items())),
        "total_candidates": len(payload["candidates"]), "eligible_count": len(eligible),
    }


def _filter_candidates_policy(payload: dict, *, native: bool = True) -> dict:
    return _exact_overhead_policy(
        "overhead-report-filter-candidates", payload, _filter_candidates_policy_python(payload), native=native,
    )


def _classify_budget_policy_python(payload: dict) -> dict:
    group, latency, limits = payload["group"], payload["hook_latency_ms"], payload["thresholds"]
    sessions = int(group["sessions"])
    if sessions == 0:
        return {"status": "empty", "sessions": 0, "findings": [], "slow_hooks": [], "max_hook_p90_ms": None}
    max_p90: float | None = None
    slow_hooks: list[str] = []
    for hook, stats in latency.items():
        if not stats.get("n"):
            continue
        p90 = stats.get("p90")
        if isinstance(p90, (int, float)) and not isinstance(p90, bool):
            val = float(p90)
            max_p90 = val if max_p90 is None else max(max_p90, val)
            if val > float(limits["max_hook_p90_ms"]):
                slow_hooks.append(hook)
    slow_hooks.sort()
    findings: list[str] = []
    over_budget = False
    if float(group["lifecycle_share_of_tool_calls_pct"]) > float(limits["max_lifecycle_share_pct"]):
        findings.append("lifecycle_share_over_budget")
        over_budget = True
    if float(group["injected_tokens_vs_new_input_pct"]) > float(limits["max_injected_tokens_pct"]):
        findings.append("injected_tokens_over_budget")
        over_budget = True
    if slow_hooks:
        findings.append("hook_p90_latency_over_budget")
        over_budget = True
    if float((group.get("moru_hook_denials") or {}).get("sum") or 0.0) > 0.0:
        findings.append("moru_hook_denials_present")
    if float((group.get("stop_hook_blocks") or {}).get("sum") or 0.0) > 0.0:
        findings.append("stop_hook_blocks_present")
    status = "over_budget" if over_budget else "elevated" if findings else "healthy"
    return {
        "status": status, "sessions": sessions, "findings": findings,
        "slow_hooks": slow_hooks, "max_hook_p90_ms": max_p90,
    }


def _classify_budget_policy(group: dict, hook_latency_ms: dict, *,
                            thresholds: dict | None = None, native: bool = True) -> dict:
    payload = {"group": group, "hook_latency_ms": hook_latency_ms,
               "thresholds": dict(_DEFAULT_BUDGET_THRESHOLDS if thresholds is None else thresholds)}
    return _exact_overhead_policy(
        "overhead-report-budget-classify", payload, _classify_budget_policy_python(payload), native=native,
    )


def _round2_float(diff: float) -> float:
    rounded = round(diff, 2)
    return 0.0 if rounded == 0.0 else float(rounded)


def _project_summary_policy_python(mode: str, payload: dict) -> dict:
    if mode == "summary":
        report = payload["report"]
        counts = {g: int(report[g]["sessions"]) for g in ("all", "moru_core", "other_projects")}
        timings = int(report["timings_jsonl"]["records"])
        return {
            "sessions_by_group": counts, "timings_records": timings, "has_timings": timings > 0,
            "has_leaders": bool(report["top_policy_notes"] or report["top_hook_denials"]),
        }
    if mode == "compare":
        before, after = payload["before"], payload["after"]
        deltas: dict[str, dict[str, Any]] = {}
        for key in _COMPARE_SHARE_KEYS:
            b, a = float(before[key]), float(after[key])
            d = _round2_float(a - b)
            deltas[key] = {"before": b, "after": a, "delta": d,
                           "direction": "improved" if d < 0 else "regressed" if d > 0 else "unchanged"}
        for key in _COMPARE_MEDIAN_KEYS:
            b, a = float(before[key]["median"]), float(after[key]["median"])
            d = _round2_float(a - b)
            deltas[f"{key}_median"] = {"before": b, "after": a, "delta": d,
                                       "direction": "improved" if d < 0 else "regressed" if d > 0 else "unchanged"}
        return {"deltas": deltas}
    raise ValueError(f"unsupported overhead summary mode: {mode}")


def _project_summary_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_overhead_policy(
        "overhead-report-project-summary", {"mode": mode, **payload},
        _project_summary_policy_python(mode, payload), native=native,
    )

NUMERIC = (
    "assistant_turns", "user_prompts", "tool_calls", "lifecycle_total", "policy_notes",
    "hook_denials", "moru_hook_denials", "stop_hook_blocks", "guidance_reads", "guidance_bash_reads",
    "tok_total", "tok_output", "tok_cache_read", "tok_cache_create",
    "moru_injected_tokens_est", "moru_injected_events",
)
MARKDOWN_ROWS = (
    ("assistant turns", "assistant_turns"), ("tool calls", "tool_calls"),
    ("lifecycle (launcher) Bash calls", "lifecycle_total"), ("policy notes", "policy_notes"),
    ("hook denials (all)", "hook_denials"), ("Moru hook denials", "moru_hook_denials"),
    ("guidance doc Reads", "guidance_reads"), ("guidance doc Bash reads", "guidance_bash_reads"),
    ("total tokens", "tok_total"), ("output tokens", "tok_output"),
    ("Moru-injected tokens (chars/4)", "moru_injected_tokens_est"),
)


def _ordered_samples(values):
    n = len(values)
    if 128 <= n <= 4096 and all(type(v) in (int, float) and abs(v) <= 2**53 for v in values):
        try:
            reply = NativeProbe.request("--completion-probe", "overhead-report-sample-order", {"samples": values})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            reply = None
        if type(reply) is dict and set(reply) == {"indices"}:
            indices = reply["indices"]
            # Strict (value, position) order proves uniqueness and stable ties.
            if (type(indices) is list and len(indices) == n
                    and all(type(i) is int and 0 <= i < n for i in indices)
                    and all((values[a], a) < (values[b], b) for a, b in zip(indices, indices[1:]))):
                return [values[i] for i in indices]
    return sorted(values)


def percentile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    return _interpolate(sorted(values), quantile)


def _interpolate(ordered, quantile):
    position = (len(ordered) - 1) * quantile
    low, high = int(position), min(int(position) + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 2)


def summarize(values: list[float]) -> dict[str, Any]:
    values = [value for value in values if value is not None]
    if not values:
        return {"n": 0}
    ordered = _ordered_samples(values)
    return {"n": len(values), "median": _interpolate(ordered, 0.5), "p90": _interpolate(ordered, 0.9),
            "mean": round(statistics.mean(values), 2), "sum": round(sum(values), 2)}


def _share(numerator: float, denominator: float) -> float:
    return round(100 * numerator / (denominator or 1), 2)


def _top_tools(tools: collections.Counter) -> dict:
    top = tools.most_common(25)
    if not 25 < len(tools) <= 4096 or not all(
        type(count) is int and 0 <= count < 2**63 for count in tools.values()
    ):
        return dict(top)
    names = list(tools)
    positions = {name: i for i, name in enumerate(names)}
    expected = {"indices": [positions[name] for name, _ in top]}
    try:
        plan = _exact_overhead_policy(
            "overhead-report-tool-ranking", {"counts": list(tools.values())}, expected,
        )
    except (OSError, ValueError, RuntimeError):
        return dict(top)
    return {names[i]: tools[names[i]] for i in plan["indices"]}


def aggregate(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    native = NativeOverheadReport.aggregate(sessions)
    if native is not None:
        return native
    result: dict[str, Any] = {"sessions": len(sessions)}
    result.update({key: summarize([session[key] for session in sessions]) for key in NUMERIC})
    tools: collections.Counter = collections.Counter()
    lifecycle: collections.Counter = collections.Counter()
    for session in sessions:
        tools.update(session["tools"])
        lifecycle.update(session["lifecycle_calls"])
    result["tool_calls_by_name_total"] = _top_tools(tools)
    result["lifecycle_calls_by_subcommand_total"] = dict(lifecycle.most_common())
    result["sessions_with_lifecycle_calls"] = sum(1 for session in sessions if session["lifecycle_total"])
    if sessions:
        def total(key: str) -> float:
            return sum(session[key] for session in sessions)

        result["lifecycle_share_of_tool_calls_pct"] = _share(total("lifecycle_total"), total("tool_calls"))
        result["guidance_read_share_of_reads_pct"] = _share(total("guidance_reads"), tools.get("Read", 0))
        result["injected_tokens_vs_new_input_pct"] = _share(
            total("moru_injected_tokens_est"), total("tok_input") + total("tok_cache_create"))
    return result


def read_timings(path: str) -> dict[str, Any]:
    native = NativeOverheadReport.timings(path)
    if native is not None:
        return native
    per_hook: dict[str, list[float]] = collections.defaultdict(list)
    status: collections.Counter = collections.Counter()
    records = 0
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                    timings = record.get("timings") or {}
                    value = timings.get("hook_total")
                    if value is None and timings:
                        value = sum(v for v in timings.values() if isinstance(v, (int, float)))
                    per_hook[str(record.get("hook"))].append(float(value))
                except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
                    continue
                status[f"{record.get('hook')}:{record.get('status')}"] += 1
                records += 1
    return {"records": records, "per_hook_ms": {k: summarize(v) for k, v in per_hook.items()},
            "status": dict(status)}


def collect_sessions(args: argparse.Namespace, roots: list[str], since: dt.datetime, until: dt.datetime,
                     shared: dict[str, Any]) -> list[dict[str, Any]]:
    files = glob.glob(os.path.join(args.projects_dir, "*", "*.jsonl"))
    if args.include_subagents:
        files += glob.glob(os.path.join(args.projects_dir, "*", "*", "subagents", "*.jsonl"))
    candidates = []
    for path in files:
        try:
            mtime = dt.datetime.fromtimestamp(os.path.getmtime(path), dt.timezone.utc).timestamp()
            candidates.append({"path": path, "basename": os.path.basename(path), "mtime_epoch": mtime, "readable": True})
        except OSError:
            candidates.append({"path": path, "basename": os.path.basename(path), "mtime_epoch": 0.0, "readable": False})
    plan = _filter_candidates_policy({
        "since_epoch": since.timestamp(), "exclude_sessions": list(args.exclude_session),
        "batch_size": 8, "candidates": candidates,
    }, native=False)
    sessions = []
    for paths in plan["batches"]:
        rows = NativeOverhead.measure_many(paths, roots, shared, (since, until)) if len(paths) > 1 else None
        if rows is None:
            rows = [measure_session(path, roots, shared, (since, until)) for path in paths]
        sessions.extend(row for row in rows if row["assistant_turns"] >= args.min_turns)
    return sessions


def build_report(args: argparse.Namespace, now: dt.datetime) -> dict[str, Any]:
    roots = _plan_cli_policy({
        "checkout_path": str(Path(__file__).resolve().parents[1]),
        "moru_root": args.moru_root, "alias_roots": list(args.alias_root),
        "isolated": bool(sys.flags.isolated), "stdout_encoding": sys.stdout.encoding,
        "launcher_backend": os.environ.get("MORU_LAUNCHER_BACKEND", "auto"),
        "has_loader": __loader__ is not None, "out": args.out, "md": args.md,
    }, native=False)["normalized_roots"]
    until = parse_timestamp(args.until) if args.until else now
    since = parse_timestamp(args.since) if args.since else until - dt.timedelta(days=args.days)
    if until is None or since is None:
        raise SystemExit("--since/--until must be ISO timestamps")
    shared = new_shared_counters()
    sessions = collect_sessions(args, roots, since, until, shared)
    counters = (shared["notes"], shared["denials"])
    analysis = NativeOverheadReport.analyze(
        sessions, shared["hook_latency"], counters=counters, timings_path=args.timings,
    )
    leaders = analysis.pop("leaders", None) if analysis is not None else None
    if analysis is None:
        analysis = {
            "all": aggregate(sessions),
            "moru_core": aggregate([session for session in sessions if session["moru_core"]]),
            "other_projects": aggregate([session for session in sessions if not session["moru_core"]]),
            "moru_hook_latency_ms_from_transcripts": {
                key: summarize(values) for key, values in sorted(shared["hook_latency"].items())},
        }
    timings = analysis.pop("timings_jsonl", None)
    if timings is None:
        timings = read_timings(args.timings)
    if leaders is None:
        leaders = native_report_leaders(*counters)
    if leaders is None:
        leaders = {
            "top_policy_notes": [{"count": c, "message": m} for m, c in shared["notes"].most_common(5)],
            "top_hook_denials": [{"count": c, "message": m} for m, c in shared["denials"].most_common(5)],
        }
    return {
        "generated_at": now.isoformat(),
        "window": {"since": since.isoformat(), "until": until.isoformat()},
        "sources": {"transcript_files_in_window": len(sessions), "include_subagents": args.include_subagents},
        "notes": "tokens sum input, cache read, cache creation and output per unique assistant message; "
                 "moru_injected_tokens_est is chars/4 of Moru hook context, plain-text hook stdout and "
                 "Moru PreToolUse denial reasons, an approximation rather than a tokenizer count.",
        **analysis,
        "timings_jsonl": timings,
        **leaders,
    }


def render_markdown(report: dict[str, Any]) -> str:
    native = NativeOverheadReport.render(report, "markdown")
    if native is not None:
        return native
    lines = ["# Moru workflow overhead", "", f"Generated: {report['generated_at']}  ",
             f"Window: {report['window']['since']} .. {report['window']['until']}", "",
             "Sessions: all={}, moru-core={}, other={}".format(
                 report["all"]["sessions"], report["moru_core"]["sessions"], report["other_projects"]["sessions"]),
             ""]
    for group in ("all", "moru_core", "other_projects"):
        data = report[group]
        lines += [f"## {group} (median / p90 per session)", "", "| metric | median | p90 | n |", "|---|---|---|---|"]
        for label, key in MARKDOWN_ROWS:
            value = data.get(key) or {}
            lines.append(f"| {label} | {value.get('median')} | {value.get('p90')} | {value.get('n', 0)} |")
        lines += ["", f"- lifecycle share of tool calls: {data.get('lifecycle_share_of_tool_calls_pct')}%",
                  f"- injected tokens vs new input: {data.get('injected_tokens_vs_new_input_pct')}%",
                  f"- lifecycle subcommands: {json.dumps(data.get('lifecycle_calls_by_subcommand_total'))}", ""]
    lines += ["## Moru hook latency from transcripts (ms)", "", "| hook | n | median | p90 |", "|---|---|---|---|"]
    for key, value in report["moru_hook_latency_ms_from_transcripts"].items():
        lines.append(f"| {key} | {value.get('n')} | {value.get('median')} | {value.get('p90')} |")
    for title, key in (("Top policy notes", "top_policy_notes"), ("Top hook denials", "top_hook_denials")):
        lines += ["", f"## {title}", ""]
        lines += [f"{i}. ({item['count']}) {item['message']}" for i, item in enumerate(report[key], 1)]
    return "\n".join(lines) + "\n"


def default_moru_root() -> Path:
    """This checkout, or its main checkout when it is a sibling `<name>-worktrees` worktree."""

    checkout = str(Path(__file__).resolve().parents[1])
    plan = _plan_cli_policy({
        "checkout_path": checkout, "moru_root": None, "alias_roots": [],
        "isolated": False, "stdout_encoding": None, "launcher_backend": "auto",
        "has_loader": False, "out": None, "md": None,
    }, native=False)
    return Path(plan["default_moru_root"])


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    home = Path.home()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--projects-dir", default=str(home / ".claude" / "projects"))
    parser.add_argument("--timings", default=str(home / ".moru" / "timings.jsonl"))
    parser.add_argument("--moru-root", default=str(default_moru_root()))
    parser.add_argument("--alias-root", action="append", default=[],
                        help="another checkout path counted as moru-core, such as a pre-rename path")
    parser.add_argument("--exclude-session", action="append", default=[])
    parser.add_argument("--include-subagents", action="store_true")
    parser.add_argument("--min-turns", type=int, default=1)
    parser.add_argument("--out")
    parser.add_argument("--md")
    return parser.parse_args(argv)


def _native_stdout(argv: list[str]) -> int | None:
    plan = _plan_cli_policy({
        "checkout_path": str(Path(__file__).resolve().parents[1]),
        "moru_root": None, "alias_roots": [], "isolated": bool(sys.flags.isolated),
        "stdout_encoding": sys.stdout.encoding,
        "launcher_backend": os.environ.get("MORU_LAUNCHER_BACKEND", "auto"),
        "has_loader": True, "out": None, "md": None,
    }, native=False)
    if not plan["native_stdout_eligible"]:
        return None
    entry = Path.home() / ".moru/bin/moru-hook"
    root = Path(__file__).resolve().parents[1]
    try:
        done = subprocess.run(
            [entry.with_name("moru-hook-native"), entry, "--overhead-probe", "stdout", *argv],
            env={**os.environ, "MORU_HOME": str(root)},
        )
    except OSError:
        return None
    # A clean decline precedes output. A native output failure is final.
    if done.returncode == 125:
        return None
    return done.returncode if done.returncode >= 0 else 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = build_report(args, dt.datetime.now(dt.timezone.utc))
    pair = render_report_pair(report) if args.md else None
    text = pair[0] if pair else NativeOverheadReport.render(report, "json")
    if text is None:
        text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    if args.md:
        Path(args.md).write_text(pair[1] if pair else render_markdown(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    native_code = _native_stdout(sys.argv[1:]) if __loader__ is not None else None
    sys.exit(main() if native_code is None else native_code)
