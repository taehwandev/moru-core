"""Fold a lesson candidate inbox down to one record per lesson.

Owner: the global lesson store's maintenance boundary.
Allowed imports: the standard library, and the store's own merge rules, record
reader, and lock -- compaction must not invent a second definition of what a
merged candidate is, which files belong to a lesson, or how a lesson is locked.
Forbidden imports: the workflow route, the agent lifecycle, and anything that
would let a maintenance pass change what a lesson means.
Callers/tests: run by hand; coverage lives in
``tests/test_lessons_compact.py``.
Verification: run that module's merge and refusal tests, then this script with
no `--apply` against a real store and compare its report to the store.

The writer already keeps one record per lesson: it writes
``inbox/<lesson_id>.json`` and removes that lesson's older files. But it only
does so when that lesson recurs, so a lesson that stopped happening keeps
whatever files it had. On the reference machine that left 824 legacy
timestamped files beside 80 canonical ones -- 904 records for 296 lessons,
read in full by every preflight.

Folding them cannot be a plain delete. A lesson's occurrence count is the sum
across its records, so dropping the older ones would silently reduce it. This
merges by the store's own rules and then removes what it merged.

The same pass triages what no longer matters: a lesson unseen for the stale
window is marked `stale` (kept, with its count, so a return keeps counting and
the writer reopens it). Lock files are never removed: unlinking one that looks
unheld lets a process still holding the old inode and one creating a new file
both believe they hold the lock, and the files are tiny. Without `--apply` it
only reports.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_block_lessons import STALE_AFTER, is_stale  # noqa: E402
from agent_lesson_files import _read_lesson_records  # noqa: E402
from agent_lesson_store import (  # noqa: E402
    OCCURRENCE_KEY_HISTORY_LIMIT,
    RECENT_OCCURRENCE_DAYS,
    _merged_occurrence_keys,
    merged_recent_occurrences,
)
from agent_state_lock import state_lock  # noqa: E402
from support.global_state import global_state_dir  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402


def inbox_path(state_home: Path) -> Path:
    return state_home / "lessons" / "inbox"


def read_records(inbox: Path) -> tuple[dict[str, list[tuple[Path, dict]]], list[Path]]:
    """Group readable records by lesson id, and report the ones that are not."""

    result = NativeProbe.request("--completion-probe", "lesson-compaction-inbox", {
        "inbox": str(inbox), "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
    })
    if result is not None and result.keys() == {"groups", "unreadable"}:
        try:
            groups = {
                lesson: [(_record_path(inbox, name), json.loads(raw)) for name, raw in items]
                for lesson, items in result["groups"]
            }
            return groups, [_record_path(inbox, name) for name in result["unreadable"]]
        except (TypeError, ValueError):
            pass

    groups: dict[str, list[tuple[Path, dict]]] = {}
    unreadable: list[Path] = []
    for path in sorted(inbox.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            unreadable.append(path)
            continue
        if not isinstance(record, dict):
            unreadable.append(path)
            continue
        lesson_id = str(record.get("lesson_id") or "")
        if not lesson_id:
            unreadable.append(path)
            continue
        groups.setdefault(lesson_id, []).append((path, record))
    return groups, unreadable


def _exact_policy_reply(reply, expected):
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[key]) is type(expected[key]) for key in expected)
    ):
        return reply
    return expected


def _safe_policy_probe(operation: str, payload: dict, expected: dict) -> dict:
    try:
        reply = NativeProbe.request("--completion-probe", operation, payload)
    except (TypeError, ValueError):
        return expected
    return _exact_policy_reply(reply, expected)


def _record_path(inbox: Path, name: str) -> Path:
    if not isinstance(name, str) or Path(name).name != name or not name.endswith(".json"):
        raise ValueError("invalid lesson inbox record name")
    return inbox / name


def _merge_timeline(records):
    times = []
    for item in records:
        created = str(item.get("created_at") or "")
        times.append([created, str(item.get("first_seen_at") or created),
                      str(item.get("last_seen_at") or created)])
    first = min(row[1] for row in times)
    last = max(row[2] for row in times)
    if 2 <= len(times) <= 4096:
        try:
            reply = NativeProbe.request("--completion-probe", "lesson-compaction-timeline", {"times": times})
        except (OSError, TypeError, ValueError, RuntimeError):
            reply = None
        if (type(reply) is dict and set(reply) == {"order", "first", "last"}
                and reply["first"] == first and reply["last"] == last):
            order = reply["order"]
            # Strictly increasing (time, index) proves both uniqueness and stable ties.
            if (type(order) is list and len(order) == len(times)
                    and all(type(i) is int and 0 <= i < len(times) for i in order)
                    and all((times[a][0], a) < (times[b][0], b) for a, b in zip(order, order[1:]))):
                return reply
    return {"order": sorted(range(len(times)), key=lambda i: times[i][0]), "first": first, "last": last}


def merge_group(records: list[dict]) -> dict:
    """Merge one lesson's records the way the store's own writer would.

    The count is the sum across records, because that is what
    ``upsert_retrospective_candidate`` reads from the inbox; the newest record
    supplies every other field, and the keys are merged in first-seen order by
    the store's own helper.
    """

    if not records:
        raise IndexError("list index out of range")
    timeline = _merge_timeline(records)
    ordered = [records[i] for i in timeline["order"]]
    newest = ordered[-1]
    recency = {}
    if any(isinstance(item.get("recent_occurrences"), dict) for item in ordered):
        # Legacy records without buckets keep the last-seen fallback.
        recency = {"recent_occurrences": merged_recent_occurrences(ordered)}
    return {
        **newest,
        "first_seen_at": timeline["first"],
        "last_seen_at": timeline["last"],
        "occurrence_count": sum(
            max(1, int(item.get("occurrence_count", 1)))
            for item in ordered
            if isinstance(item.get("occurrence_count", 1), int)
            and not isinstance(item.get("occurrence_count", 1), bool)
        ),
        "occurrence_keys": _merged_occurrence_keys(ordered),
        **recency,
    }


def _native_merges(groups, now: datetime | None) -> list[tuple[dict, bool]] | None:
    if not groups or not NativeProbe.available():
        return None
    if now is not None and (type(now) is not datetime or now.utcoffset() is None):
        return None
    try:
        groups_json = json.dumps(groups, separators=(",", ":"))
        result = NativeProbe.request("--completion-probe", "lesson-compaction-merge", {
            "groups_json": groups_json, "now": now.isoformat() if now is not None else None,
            "stale_days": STALE_AFTER.days,
            "key_limit": OCCURRENCE_KEY_HISTORY_LIMIT, "recent_days": RECENT_OCCURRENCE_DAYS,
            "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        })
        if result is not None and result.keys() == {"plans"} and len(result["plans"]) == len(groups):
            plans = [(json.loads(merged), stale) for merged, stale in result["plans"]]
            if all(isinstance(merged, dict) and type(stale) is bool for merged, stale in plans):
                return plans
    except (TypeError, ValueError):
        pass
    return None


def _select_groups(groups):
    expected = {
        "records": sum(count for count, _, _ in groups),
        "folds": [i for i, (count, canonical, _) in enumerate(groups) if count != 1 or not canonical],
        "stale": [i for i, (_, _, stale) in enumerate(groups) if stale],
    }
    if not groups or len(groups) > 4096:
        return expected
    try:
        result = _safe_policy_probe("lesson-compaction-plan", {"groups": groups}, expected)
    except OSError:
        return expected
    # Python equality alone accepts booleans and floats as integer indices.
    if any(type(i) is not int for field in ("folds", "stale") for i in result[field]):
        return expected
    return result


def plan(inbox: Path, now: datetime | None = None) -> dict:
    groups, unreadable = read_records(inbox)
    current = now or datetime.now(timezone.utc)
    ordered = sorted(groups.items())
    records = [[record for _, record in items] for _, items in ordered]
    merges = _native_merges(records, current)
    facts = []
    merged_records = []
    for index, (lesson_id, items) in enumerate(ordered):
        if merges is None:
            merged = merge_group(records[index])
            newly_stale = merged.get("status") != "stale" and is_stale(merged, current)
        else:
            merged, newly_stale = merges[index]
        canonical = len(items) == 1 and items[0][0].name == f"{lesson_id}.json"
        facts.append([len(items), canonical, newly_stale])
        merged_records.append(merged)
    selection = _select_groups(facts)
    folds = []
    for index in selection["folds"]:
        lesson_id, items = ordered[index]
        folds.append(
            {
                "lesson_id": lesson_id,
                "paths": [path for path, _ in items],
                "merged": merged_records[index],
            }
        )
    return {
        "records": selection["records"],
        "lessons": len(groups),
        "unreadable": unreadable,
        "folds": folds,
        "stale": [ordered[i][0] for i in selection["stale"]],
    }


def _validate_batch_receipt(result: dict, chunk_len: int) -> tuple[int, int, bool]:
    count, written = result.get("processed"), result.get("changed")
    valid = (
        result.keys() == {"processed", "changed"} and type(count) is int and type(written) is int
        and 0 <= written <= count <= chunk_len
    )
    expected = (
        {"valid": True, "processed": count, "changed": written, "done": count < chunk_len}
        if valid else {"valid": False}
    )
    verdict = _safe_policy_probe(
        "lesson-compaction-write-receipt",
        {"kind": "batch", "receipt": result, "chunk_len": chunk_len},
        expected,
    )
    if not verdict["valid"]:
        raise OSError("invalid native lesson compaction batch receipt")
    return verdict["processed"], verdict["changed"], verdict["done"]


def _validate_single_receipt(result: dict, field: str, error_message: str) -> int:
    valid = result.keys() == {field} and type(result[field]) is bool
    expected = {"valid": True, "increment": int(result[field])} if valid else {"valid": False}
    verdict = _safe_policy_probe(
        "lesson-compaction-write-receipt",
        {"kind": "single", "receipt": result, "field": field},
        expected,
    )
    if not verdict["valid"]:
        raise OSError(error_message)
    return verdict["increment"]


def _native_write_batch(inbox: Path, phase: str, items: list, **policy) -> tuple[int, int]:
    processed = changed = 0
    while len(items) - processed >= 2:
        chunk = items[processed:processed + 128]
        result = NativeProbe.request("--completion-probe", "lesson-compaction-write-batch", {
            "inbox": str(inbox), "phase": phase, "items": chunk,
            "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(), **policy,
        })
        if result is None:
            break
        count, written, done = _validate_batch_receipt(result, len(chunk))
        processed += count
        changed += written
        if done:
            break
    return processed, changed


def mark_stale(inbox: Path, lesson_ids: list[str], now: datetime) -> int:
    """Mark lessons unseen for the stale window, re-checked under their lock.

    The record stays, with its count and keys, so a signature that returns
    keeps counting; the writer replaces the status on its next occurrence.
    """

    marked = 0
    if (type(lesson_ids) is list and len(lesson_ids) >= 2
            and type(now) is datetime and now.utcoffset() is not None):
        processed, marked = _native_write_batch(
            inbox, "mark", lesson_ids, now=now.isoformat(), stale_days=STALE_AFTER.days,
        )
        lesson_ids = lesson_ids[processed:]
    for lesson_id in lesson_ids:
        if type(now) is datetime and now.utcoffset() is not None:
            native = NativeProbe.request("--completion-probe", "lesson-compaction-mark-stale", {
                "inbox": str(inbox), "lesson_id": lesson_id, "now": now.isoformat(), "stale_days": STALE_AFTER.days,
                "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
            })
            if native is not None:
                marked += _validate_single_receipt(
                    native, "marked", "invalid native lesson stale marking receipt"
                )
                continue
        target = inbox / f"{lesson_id}.json"
        with state_lock(target):
            try:
                record = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(record, dict) or not is_stale(record, now):
                continue
            if record.get("status") == "stale":
                continue
            record["status"] = "stale"
            temporary = target.with_suffix(".compact.tmp")
            temporary.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
            temporary.replace(target)
            marked += 1
    return marked


def _lesson_records_now(
    inbox: Path, lesson_id: str, known: list[Path]
) -> tuple[list[dict], list[Path]]:
    """Re-read one lesson's records while its lock is held.

    Two sources, because the two readers disagree by design. The store finds a
    lesson by filename, which is what the writer creates and therefore what can
    appear after a report was taken. This script groups by the `lesson_id`
    inside each record, which is how it finds legacy files whose names follow no
    convention. Merging fewer records than were read would drop occurrences, so
    the union is read and each record is checked against the lesson it claims.
    """

    records, paths = _read_lesson_records(inbox, lesson_id)
    seen = set(paths)
    for path in known:
        if path in seen:
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(record, dict) and str(record.get("lesson_id") or "") == lesson_id:
            records.append(record)
            paths.append(path)
            seen.add(path)
    return records, paths


def apply_plan(inbox: Path, folds: list[dict]) -> int:
    """Merge and replace each lesson under the lock the writer already uses.

    A report's merge is advisory. It was computed from a read taken before any
    lock was held, and the writer can add a candidate for that lesson
    afterwards; applying the old merge would delete that candidate unread and
    take its occurrences with it. Each lesson is re-read inside
    `state_lock(inbox/<lesson_id>.json)` -- the exact path
    `upsert_retrospective_candidate` locks -- so what gets merged is what is
    there, and what gets removed is what got merged.
    """

    written = 0
    if type(folds) is list and len(folds) >= 2:
        try:
            queued = [
                {"lesson_id": fold["lesson_id"],
                 "known": [path.name for path in fold["paths"]]}
                if all(path.parent == inbox for path in fold["paths"]) else None
                for fold in folds
            ]
        except (KeyError, TypeError, AttributeError):
            queued = []
        processed, written = _native_write_batch(
            inbox, "fold", queued, key_limit=OCCURRENCE_KEY_HISTORY_LIMIT,
            recent_days=RECENT_OCCURRENCE_DAYS,
        )
        folds = folds[processed:]
    for fold in folds:
        lesson_id = fold["lesson_id"]
        if all(path.parent == inbox for path in fold["paths"]):
            native = NativeProbe.request("--completion-probe", "lesson-compaction-apply", {
                "inbox": str(inbox), "lesson_id": lesson_id, "known": [path.name for path in fold["paths"]],
                "key_limit": OCCURRENCE_KEY_HISTORY_LIMIT, "recent_days": RECENT_OCCURRENCE_DAYS,
                "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
            })
            if native is not None:
                written += _validate_single_receipt(
                    native, "written", "invalid native lesson compaction receipt"
                )
                continue
        target = inbox / f"{lesson_id}.json"
        with state_lock(target):
            records, paths = _lesson_records_now(inbox, lesson_id, fold["paths"])
            if not records:
                continue
            merges = _native_merges([records], None)
            merged = merges[0][0] if merges is not None else merge_group(records)
            temporary = target.with_suffix(".compact.tmp")
            temporary.write_text(
                json.dumps(merged, indent=1, sort_keys=True),
                encoding="utf-8",
            )
            temporary.replace(target)
            written += 1
            for path in paths:
                if path != target:
                    path.unlink(missing_ok=True)
    return written


def _summary_lines(written: int, removed: int, marked: int) -> dict[str, str]:
    expected = {
        "folded_line": f"folded {written} lessons; {removed} files removed",
        "stale_line": f"marked {marked} lessons stale",
    }
    return _safe_policy_probe(
        "lesson-compaction-write-receipt",
        {"kind": "summary", "written": written, "removed": removed, "marked": marked},
        expected,
    )


def _apply_report(inbox: Path, folds: list[dict], stale: list[str], removed: int, now: datetime) -> int:
    written = apply_plan(inbox, folds)
    print(_summary_lines(written, removed, 0)["folded_line"])
    marked = mark_stale(inbox, stale, now)
    print(_summary_lines(written, removed, marked)["stale_line"])
    return 0


def _read_native_apply_report(inbox: Path, native: dict) -> tuple[list[dict], list[str], int] | None:
    parsed = None
    if isinstance(native, dict) and native.keys() == {"output", "folds", "stale", "removed"}:
        stale, removed = native["stale"], native["removed"]
        if (isinstance(native["output"], str) and isinstance(stale, list)
                and all(isinstance(lesson, str) for lesson in stale)
                and type(removed) is int and removed >= 0):
            folds = _read_native_folds(inbox, native["folds"])
            if folds is not None and sum(len(fold["paths"]) - 1 for fold in folds) == removed:
                parsed = (folds, stale, removed)
    expected = (
        {"valid": True, "fold_count": len(parsed[0]), "removed": parsed[2]}
        if parsed is not None else {"valid": False}
    )
    verdict = _safe_policy_probe(
        "lesson-compaction-validate-report",
        {"mode": "apply_report", "native": native},
        expected,
    )
    return parsed if verdict["valid"] else None


def _read_native_folds(inbox: Path, rows) -> list[dict] | None:
    if not isinstance(rows, list):
        return None
    folds = []
    try:
        for lesson, names in rows:
            if not isinstance(lesson, str) or not isinstance(names, list) or not names:
                return None
            folds.append({"lesson_id": lesson, "paths": [_record_path(inbox, name) for name in names]})
    except (TypeError, ValueError):
        return None
    return folds


def _validate_resume_job(job) -> tuple[Path, list[dict] | None, list[str], datetime]:
    inbox = Path(job["inbox"]) if isinstance(job, dict) and isinstance(job.get("inbox"), str) else None
    rows = job.get("folds") if isinstance(job, dict) else None
    stale = job.get("stale") if isinstance(job, dict) else None
    header_ok = (
        isinstance(job, dict) and inbox is not None and inbox.is_absolute()
        and inbox.parts[-2:] == ("lessons", "inbox")
        and isinstance(stale, list) and all(isinstance(lesson, str) for lesson in stale)
        and all(
            key in job and type(job[key]) is int and job[key] >= 0
            for key in ("written", "marked", "removed")
        )
        and "micros" in job and type(job["micros"]) is int and "folds" in job
    )
    folds = None
    if not header_ok:
        expected = {"valid": False, "error": "invalid compaction continuation"}
    elif rows is None:
        expected = {"valid": True, "has_folds": False}
    else:
        folds = _read_native_folds(inbox, rows)
        expected = (
            {"valid": True, "has_folds": True}
            if folds is not None
            else {"valid": False, "error": "invalid compaction continuation paths"}
        )
    verdict = _safe_policy_probe("lesson-compaction-validate-resume", {"job": job}, expected)
    if not verdict["valid"]:
        raise ValueError(verdict["error"])
    now = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=job["micros"])
    return inbox, folds if verdict["has_folds"] else None, stale, now


def _resume_compaction() -> None:
    """Receive only the unprocessed suffix of an explicit launcher apply."""
    data = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("oversized compaction continuation")
    job = json.loads(data)
    inbox, folds, stale, now = _validate_resume_job(job)
    if folds is not None:
        written = job["written"] + apply_plan(inbox, folds)
        print(_summary_lines(written, job["removed"], 0)["folded_line"])
    marked = job["marked"] + mark_stale(inbox, stale, now)
    print(_summary_lines(job["written"], job["removed"], marked)["stale_line"])


def _format_compaction_report(inbox: Path, report: dict, apply: bool) -> tuple[int, str]:
    removed = sum(len(fold["paths"]) for fold in report["folds"]) - len(report["folds"])
    lines = [
        f"inbox: {inbox}",
        f"records: {report['records']}  lessons: {report['lessons']}",
        f"lessons to fold: {len(report['folds'])}  files to remove: {removed}",
        f"lessons to mark stale (unseen 14+ days): {len(report['stale'])}",
    ]
    if report["unreadable"]:
        lines.append(f"unreadable, left untouched: {len(report['unreadable'])}")
        for path in report["unreadable"][:5]:
            lines.append(f"    {path.name}")
    for fold in sorted(report["folds"], key=lambda item: -len(item["paths"]))[:5]:
        lines.append(
            f"    {fold['lesson_id']}: {len(fold['paths'])} files -> 1, "
            f"occurrences {fold['merged']['occurrence_count']}"
        )
    if not apply:
        lines.append("nothing written; pass --apply to fold")
    expected = {"removed": removed, "output": "\n".join(lines) + "\n"}
    verdict = _safe_policy_probe(
        "lesson-compaction-format-report",
        {
            "inbox": str(inbox),
            "records": report["records"],
            "lessons": report["lessons"],
            "unreadable_names": [path.name for path in report["unreadable"]],
            "folds": [
                {
                    "lesson_id": fold["lesson_id"],
                    "file_count": len(fold["paths"]),
                    "occurrence_count": str(fold["merged"]["occurrence_count"]),
                }
                for fold in report["folds"]
            ],
            "stale_count": len(report["stale"]),
            "apply": apply,
        },
        expected,
    )
    return verdict["removed"], verdict["output"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-home", type=Path, default=None)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the merged records and remove the files they replace; "
        "without it, only report what would change",
    )
    args = parser.parse_args(argv)
    state_home = args.state_home or global_state_dir()
    inbox = inbox_path(state_home)
    if not inbox.is_dir():
        print(f"no candidate inbox at {inbox}")
        return 0

    now = datetime.now(timezone.utc)
    operation = "lesson-compaction-apply-report" if args.apply else "lesson-compaction-preview"
    native = NativeProbe.request("--completion-probe", operation, {
        "inbox": str(inbox), "now": now.isoformat(), "stale_days": STALE_AFTER.days,
        "key_limit": OCCURRENCE_KEY_HISTORY_LIMIT, "recent_days": RECENT_OCCURRENCE_DAYS,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
    })
    if native is not None and isinstance(native.get("output"), str):
        if args.apply:
            actions = _read_native_apply_report(inbox, native)
            if actions is not None:
                folds, stale, removed = actions
                print(native["output"], end="")
                return _apply_report(inbox, folds, stale, removed, now)
        elif native.keys() == {"output"}:
            print(native["output"], end="")
            return 0
    report = plan(inbox, now)
    removed, output = _format_compaction_report(inbox, report, args.apply)
    print(output, end="")
    if not args.apply:
        return 0
    return _apply_report(inbox, report["folds"], report["stale"], removed, now)


main_with_arguments = main


if __name__ == "__main__":
    sys.exit(main())
