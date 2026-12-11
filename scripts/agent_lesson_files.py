"""Filesystem discovery, cleanup, and indexing for lesson records."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json
from agent_state_lock import state_lock
from support.native_probe_transport import NativeProbe


SCHEMA_VERSION = 1
_HEX_DIGITS = frozenset("0123456789abcdef")


def native_repair_matches(root: Path, paths: list[Path], key: str) -> dict[int, str] | None:
    """Return indices bound to the exact inbox bytes observed before promotion."""
    if not root.is_absolute() or not 1 <= len(paths) <= 1024 or not NativeProbe.available():
        return None
    ids = [path.stem for path in paths]
    if any(len(item) != 16 or not set(item) <= _HEX_DIGITS for item in ids):
        return None
    reply = NativeProbe.request("--completion-probe", "lesson-repair-selection", {
        "root": str(root), "ids": ids, "key": key,
    })
    if type(reply) is not dict or set(reply) != {"matches"} or type(reply["matches"]) is not list:
        return None
    selected = {}
    previous = -1
    for pair in reply["matches"]:
        if type(pair) is not list or len(pair) != 2:
            return None
        index, digest = pair
        if (type(index) is not int or not previous < index < len(paths)
                or type(digest) is not str or len(digest) != 64 or not set(digest) <= _HEX_DIGITS):
            return None
        selected[index] = digest
        previous = index
    return selected


def existing_candidates(
    root: Path, lesson_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[Path]]:
    """Return inbox records, promoted records, and removable inbox paths."""

    inbox_records, inbox_paths = _read_lesson_records(root / "lessons" / "inbox", lesson_id)
    promoted_records, _ = _read_lesson_records(root / "lessons" / "promoted", lesson_id)
    return inbox_records, promoted_records, inbox_paths


def native_candidate_snapshot(
    root: Path, lesson_id: str, occurrence_key: str, limit: int,
) -> tuple[list[dict], list[dict], list[Path], list[str], bool] | None:
    """Read candidate history while leaving mutation and locking to the caller."""
    if (
        not root.is_absolute()
        or type(lesson_id) is not str
        or not 16 <= len(lesson_id) <= 64
        or any(char not in _HEX_DIGITS for char in lesson_id)
        or not NativeProbe.available()
    ):
        return None
    try:
        reply = NativeProbe.request("--registry-read-probe", "lesson-candidate-snapshot", {
            "root": str(root), "id": lesson_id, "key": occurrence_key, "limit": limit,
        })
    except UnicodeError:
        return None
    value = reply.get("value") if reply is not None and set(reply) == {"value"} else None
    if type(value) is not dict or set(value) != {"inbox", "promoted", "keys", "repeated"}:
        return None
    inbox, promoted, keys = value["inbox"], value["promoted"], value["keys"]
    if (
        not _valid_candidate_rows(inbox, lesson_id)
        or not _valid_candidate_rows(promoted, lesson_id)
        or type(keys) is not list or len(keys) > limit
        or any(type(key) is not str or not key for key in keys)
        or len(set(keys)) != len(keys)
        or type(value["repeated"]) is not bool
    ):
        return None
    directory = root / "lessons" / "inbox"
    return (
        [record for _, record in inbox],
        [record for _, record in promoted],
        [directory / name for name, _ in inbox],
        keys,
        value["repeated"],
    )


def _valid_candidate_rows(rows: object, lesson_id: str) -> bool:
    if type(rows) is not list or len(rows) > 32:
        return False
    suffix = f"-{lesson_id}.json"
    previous = ""
    for row in rows:
        if type(row) is not list or len(row) != 2:
            return False
        name, record = row
        if (
            type(name) is not str or name <= previous or "/" in name or "\0" in name
            or not (name == suffix[1:] or name.endswith(suffix))
            or type(record) is not dict or record.get("lesson_id") != lesson_id
        ):
            return False
        previous = name
    return True


def remove_duplicate_candidates(keep: Path | None, paths: list[Path]) -> None:
    for path in paths:
        if keep is not None and path == keep:
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            continue


def update_index(root: Path, relative_path: Path, lesson: dict[str, Any]) -> None:
    path = root / "index.json"
    with state_lock(path):
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            index = {"schema_version": SCHEMA_VERSION, "lessons": []}
        entry = {
            "lesson_id": lesson["lesson_id"],
            "status": lesson["status"],
            "failure_type": lesson["failure_type"],
            "root_cause": lesson["root_cause"],
            "promotion_status": lesson["promotion_status"],
            "relative_path": str(relative_path),
        }
        lessons = [
            item
            for item in index.get("lessons", [])
            if item.get("lesson_id") != lesson["lesson_id"]
        ]
        lessons.append(entry)
        atomic_write_json(
            path,
            {
                "schema_version": SCHEMA_VERSION,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "lessons": lessons[-100:],
            },
        )


def _read_lesson_records(
    directory: Path, lesson_id: str
) -> tuple[list[dict[str, Any]], list[Path]]:
    paths = sorted({*directory.glob(f"*-{lesson_id}.json"), directory / f"{lesson_id}.json"})
    records: list[dict[str, Any]] = []
    existing_paths: list[Path] = []
    for path in paths:
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("lesson_id") == lesson_id:
            records.append(payload)
            existing_paths.append(path)
    return records, existing_paths
