"""Report and remove finished run evidence that nothing can still resume.

Owner: the command line over the run-evidence retention policy.
Allowed imports: the standard library, ``agent_run_evidence`` and bounded local
native probe transport. This file delegates retention rules to that module and
its guarded policy probes, printing what was planned and applying when asked.
Callers/tests: run by hand for a one-off report; the same policy runs
unattended from ``agent_os_maintenance``. Coverage lives in
``tests/test_runs_prune.py`` and ``tests/test_runs_prune_policy_native.py``.
Verification: run this script with no ``--apply`` and compare its report
against the directory.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from agent_run_evidence import (
    CLAIM_HOLDING_STATES,
    DEFAULT_ABANDONED_AFTER_SECONDS,
    DEFAULT_KEEP,
    DEFAULT_ORPHAN_AFTER_SECONDS,
    FINISHED_PHASES,
    RUN_ID_LENGTH,
    SETTLED_STATES,
    apply_plan,
    directory_bytes,
    phase_of,
    plan,
    runs_dir,
)
from support.native_probe_transport import NativeProbe

_NEGATIVE_NUM_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)\n?\Z")
_CLI_FLAGS = ("--help", "--project", "--keep", "--abandoned-after-seconds", "--orphan-after-seconds", "--apply")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_runs_prune_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _match_cli_flag(name: str) -> tuple[str, str | None]:
    if len(name) < 3 or not name.startswith("--"):
        return "none", None
    if name in _CLI_FLAGS:
        return "unique", name
    matches = [flag for flag in _CLI_FLAGS if flag.startswith(name)]
    return ("unique", matches[0]) if len(matches) == 1 else (("ambiguous", None) if matches else ("none", None))


def _ordinary_val(value: str) -> bool:
    return not value.startswith("-") or value == "-" or bool(_NEGATIVE_NUM_RE.match(value))


def _cli_reply(
    status: str, *, project: str | None = None, keep: int = DEFAULT_KEEP,
    abandoned: int = DEFAULT_ABANDONED_AFTER_SECONDS, orphan: int = DEFAULT_ORPHAN_AFTER_SECONDS,
    apply: bool = False, exit_code: int = 0, error_kind: str | None = None, error_detail: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status, "project": project, "keep": keep,
        "abandoned_after_seconds": abandoned, "orphan_after_seconds": orphan,
        "apply": apply, "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
    }


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any]:
    project: str | None = None
    keep, abandoned, orphan = DEFAULT_KEEP, DEFAULT_ABANDONED_AFTER_SECONDS, DEFAULT_ORPHAN_AFTER_SECONDS
    apply = after_dd = False
    extras: list[str] = []
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        idx += 1
        if after_dd:
            extras.append(tok)
            continue
        if tok == "--":
            after_dd = True
            continue
        if tok == "-h":
            return _cli_reply("help")
        if tok.startswith("-h"):
            return _cli_reply("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
        name, sep, inline = tok.partition("=")
        kind, matched = _match_cli_flag(name)
        if kind == "ambiguous":
            return _cli_reply("error", exit_code=2, error_kind="ambiguous_option", error_detail=name)
        if kind == "none":
            extras.append(tok)
            continue
        if matched == "--help":
            return (_cli_reply("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                    if sep else _cli_reply("help"))
        if matched == "--apply":
            if sep:
                return _cli_reply("error", exit_code=2, error_kind="ignored_argument", error_detail="--apply")
            apply = True
            continue
        if sep:
            val = inline
        elif idx < len(argv) and _ordinary_val(argv[idx]):
            val, idx = argv[idx], idx + 1
        else:
            return _cli_reply("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
        if matched == "--project":
            project = val
        else:
            try:
                parsed_int = int(val)
            except ValueError:
                return _cli_reply("error", exit_code=2, error_kind="invalid_int", error_detail=matched)
            if matched == "--keep":
                keep = parsed_int
            elif matched == "--abandoned-after-seconds":
                abandoned = parsed_int
            else:
                orphan = parsed_int
    if extras:
        return _cli_reply("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
    return _cli_reply("ok", project=project, keep=keep, abandoned=abandoned, orphan=orphan, apply=apply)


def _parse_cli_args(argv: list[str]) -> dict[str, Any]:
    fallback = _parse_cli_args_python(argv)
    if not all(type(x) is str for x in argv):
        return fallback
    return _exact_runs_prune_policy("runs-prune-cli-parse", {
        "argv": list(argv), "default_keep": DEFAULT_KEEP,
        "default_abandoned_after_seconds": DEFAULT_ABANDONED_AFTER_SECONDS,
        "default_orphan_after_seconds": DEFAULT_ORPHAN_AFTER_SECONDS,
    }, fallback)


def _is_run_dir_name(name: str, is_dir: bool, is_symlink: bool, run_id_length: int) -> bool:
    return is_dir and not is_symlink and len(name) == run_id_length and all(c in "0123456789abcdef" for c in name)


def _classify_retention_policy(
    entries: list[dict[str, Any]], *, registry_states: dict[str, str] | None, registry_uncertain: bool,
    protected: list[str], keep: int, cutoff: float, orphan_cutoff: float,
    holding_states: list[str] | None = None, settled_states: list[str] | None = None,
    finished_phases: list[str] | None = None, run_id_length: int = RUN_ID_LENGTH,
) -> dict[str, list[int]]:
    holding = sorted(CLAIM_HOLDING_STATES) if holding_states is None else list(holding_states)
    settled = sorted(SETTLED_STATES) if settled_states is None else list(settled_states)
    fin_phases = sorted(FINISHED_PHASES) if finished_phases is None else list(finished_phases)
    held_set, hold_set, settled_set, fin_set = set(protected), set(holding), set(settled), set(fin_phases)
    finished_rows, unfinished, abandoned, orphaned, rem_orphans, unclassified = [], [], [], [], [], []
    for idx, entry in enumerate(entries):
        if not _is_run_dir_name(entry["name"], entry["is_dir"], entry["is_symlink"], run_id_length):
            unclassified.append(idx)
            continue
        state = None if registry_states is None else registry_states.get(entry["name"])
        if registry_uncertain or entry["name"] in held_set or state in hold_set:
            unfinished.append(idx)
        elif registry_states is not None and state is None:
            orphaned.append(idx)
            if entry["mtime"] < orphan_cutoff:
                rem_orphans.append(idx)
        elif entry["phase"] in fin_set or state in settled_set:
            finished_rows.append((idx, entry["mtime"]))
        elif entry["phase"] and entry["mtime"] < cutoff:
            abandoned.append(idx)
        else:
            unfinished.append(idx)
    finished_rows.sort(key=lambda item: item[1], reverse=True)
    finished = [idx for idx, _ in finished_rows]
    keep_n = max(0, int(keep))
    fallback = {
        "finished": finished, "unfinished": unfinished, "abandoned": abandoned, "orphaned": orphaned,
        "unclassified": unclassified, "kept": finished[:keep_n], "removable": [*finished[keep_n:], *abandoned, *rem_orphans],
    }
    return _exact_runs_prune_policy("runs-prune-classify", {
        "entries": entries, "registry_states": registry_states, "registry_uncertain": registry_uncertain,
        "protected": list(protected), "keep": keep, "cutoff": cutoff, "orphan_cutoff": orphan_cutoff,
        "holding_states": holding, "settled_states": settled, "finished_phases": fin_phases, "run_id_length": run_id_length,
    }, fallback)


def _evaluate_apply_guard(
    candidates: list[dict[str, Any]], *, is_removal_candidates: bool, run_id_length: int = RUN_ID_LENGTH,
) -> dict[str, Any]:
    approved, skipped, expected_bytes = [], [], 0
    for idx, row in enumerate(candidates):
        if not is_removal_candidates:
            skipped.append({"index": idx, "reason": "unplanned_path_list"})
        elif not row["in_live_removable"]:
            skipped.append({"index": idx, "reason": "not_in_live_removable"})
        elif not _is_run_dir_name(row["name"], row["is_dir"], row["is_symlink"], run_id_length):
            skipped.append({"index": idx, "reason": "not_run_directory"})
        elif not row["has_observed_identity"]:
            skipped.append({"index": idx, "reason": "missing_identity"})
        elif not row["identity_matches"]:
            skipped.append({"index": idx, "reason": "identity_changed"})
        else:
            approved.append(idx)
            expected_bytes += row["observed_regular_bytes"]
    fallback = {"approved_indices": approved, "skipped": skipped,
                "expected_freed_bytes": expected_bytes, "all_approved": not skipped}
    return _exact_runs_prune_policy("runs-prune-apply-guard", {
        "is_removal_candidates": is_removal_candidates, "run_id_length": run_id_length, "candidates": candidates,
    }, fallback)


def _report_reads(report: dict[str, Any]) -> dict[str, Any]:
    """Plan display reads only. The original candidates remain authoritative for apply."""
    counts = {key: len(report[key]) for key in ("unfinished", "unclassified", "removable")}
    return _exact_runs_prune_policy("runs-prune-report-reads", counts, {
        "preview_count": min(5, counts["unfinished"]),
        "measure_unclassified": bool(counts["unclassified"]),
        "measure_removable": bool(counts["removable"]),
    })


def _format_missing_report(directory: str) -> dict[str, Any]:
    fallback = {"lines": [f"no run directory at {directory}"], "exit_code": 0}
    return _exact_runs_prune_policy("runs-prune-report-format", {"mode": "missing", "directory": directory}, fallback)


def _format_prune_report(
    directory: str, report: dict[str, Any], *, unclassified_bytes: int, unfinished_preview: list[dict[str, str]],
    removable_bytes: int | None, apply: bool, removed_count: int | None,
) -> dict[str, Any]:
    fin_n, unf_n = len(report["finished"]), len(report["unfinished"])
    ab_n, orph_n, unc_n = len(report["abandoned"]), len(report["orphaned"]), len(report["unclassified"])
    kept_n, rem_n = len(report["kept"]), len(report["removable"])
    lines = [f"runs: {directory}", f"finished: {fin_n}  unfinished: {unf_n}  abandoned: {ab_n}  orphaned: {orph_n}"]
    if unc_n:
        lines.append(f"not named like a run id, never removed: {unc_n} ({unclassified_bytes} bytes)")
    lines.append(f"keeping the newest {kept_n} finished; removable: {rem_n}")
    if unf_n:
        lines.append("unfinished runs are kept while they can still be resumed:")
        for item in unfinished_preview[:5]:
            lines.append(f"    {item['name']}  phase={item['phase'] or 'unreadable'}")
        if unf_n > 5:
            lines.append(f"    ... and {unf_n - 5} more")
    if rem_n == 0:
        lines.append("nothing to remove")
        exit_code = 0
    else:
        lines.append(f"bytes to free: {removable_bytes}")
        if not apply:
            lines.append("report only; pass --apply to remove them")
            exit_code = 0
        else:
            lines.append(f"removed {removed_count} run(s)")
            exit_code = 0 if removed_count == rem_n else 1
    payload = {
        "mode": "report", "directory": directory, "finished_count": fin_n, "unfinished_count": unf_n,
        "abandoned_count": ab_n, "orphaned_count": orph_n, "unclassified_count": unc_n,
        "unclassified_bytes": unclassified_bytes, "kept_count": kept_n, "removable_count": rem_n,
        "unfinished_preview": unfinished_preview, "removable_bytes": removable_bytes,
        "apply": apply, "removed_count": removed_count,
    }
    return _exact_runs_prune_policy("runs-prune-report-format", payload, {"lines": lines, "exit_code": exit_code})


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    parser.add_argument(
        "--abandoned-after-seconds", type=int, default=DEFAULT_ABANDONED_AFTER_SECONDS,
        help="an unfinished run untouched for this long has been abandoned rather than paused, and becomes removable",
    )
    parser.add_argument(
        "--orphan-after-seconds", type=int, default=DEFAULT_ORPHAN_AFTER_SECONDS,
        help="a run the registry no longer records, untouched for this long, becomes removable",
    )
    parser.add_argument("--apply", action="store_true", help="remove the runs listed as removable; without it, only report")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv)
    if parsed["status"] == "ok":
        project = Path(parsed["project"]) if parsed["project"] is not None else Path.cwd()
        keep, abandoned = parsed["keep"], parsed["abandoned_after_seconds"]
        orphan, apply = parsed["orphan_after_seconds"], parsed["apply"]
    else:
        args = _build_parser().parse_args(raw_argv)
        project, keep, abandoned, orphan, apply = (
            args.project, args.keep, args.abandoned_after_seconds, args.orphan_after_seconds, args.apply,
        )

    directory = runs_dir(project)
    if not directory.is_dir():
        missing = _format_missing_report(str(directory))
        for line in missing["lines"]:
            print(line)
        return missing["exit_code"]

    report = plan(project, keep=keep, abandoned_after_seconds=abandoned, orphan_after_seconds=orphan)
    reads = _report_reads(report)
    unclassified_bytes = directory_bytes(report["unclassified"]) if reads["measure_unclassified"] else 0
    unfinished_preview = [
        {"name": path.name, "phase": phase_of(path)}
        for path in report["unfinished"][:reads["preview_count"]]
    ]
    freed = directory_bytes(report["removable"]) if reads["measure_removable"] else None
    removed = apply_plan(report["removable"]) if (apply and report["removable"]) else None
    rendered = _format_prune_report(
        str(directory), report, unclassified_bytes=unclassified_bytes, unfinished_preview=unfinished_preview,
        removable_bytes=freed, apply=apply, removed_count=removed,
    )
    for line in rendered["lines"]:
        print(line)
    return rendered["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
