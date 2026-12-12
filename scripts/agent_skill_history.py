"""Read bounded observation history without granting any write authority.

Owner: canonical skill history batches. Allowed imports: skill signal catalog,
stdlib and native transport. Forbidden imports: locks, writers and gates.
Callers/tests: skill learning, curation, review, retention, test_agent_skill_history.
Verification: canonical IDs, negative controls and declined-batch fallback.
"""
from __future__ import annotations

import hashlib
import re
import stat
from pathlib import Path

from agent_skill_catalog import FEEDBACK_SIGNALS
from support.native_probe_transport import NativeProbe


_ID = re.compile("[0-9a-f]{16}")


class SkillHistory:
    @staticmethod
    def read(operation: str, paths: list[Path], query=None):
        if not paths or len(paths) > 1024 or not NativeProbe.available():
            return None
        directory = paths[0].parent
        if not directory.is_absolute() or ".." in directory.parts:
            return None
        ids = [item.stem for item in paths]
        if any(not _ID.fullmatch(item) for item in ids) or len(set(ids)) != len(ids):
            return None
        if any(path.parent != directory or path.suffix != ".json" for path in paths):
            return None
        result = NativeProbe.request("--completion-probe", operation, {
            "directory": str(directory), "ids": ids,
            "signals": sorted(FEEDBACK_SIGNALS), "query": query,
        })
        return result["value"] if type(result) is dict and set(result) == {"value"} else None

    @staticmethod
    def selected(operation: str, paths: list[Path], query=None) -> list[Path] | None:
        indices = SkillHistory.read(operation, paths, query)
        return SkillHistory._selection(operation, paths, indices)

    @staticmethod
    def _selection(operation: str, paths: list[Path], indices) -> list[Path] | None:
        if type(indices) is not list or len(indices) > len(paths):
            return None
        if any(type(index) is not int or not 0 <= index < len(paths) for index in indices):
            return None
        if operation == "skill-history-newest":
            if len(indices) != len(paths) or len(set(indices)) != len(paths):
                return None
        elif indices != sorted(set(indices)):
            return None
        return [paths[index] for index in indices]

    @staticmethod
    def current(paths: list[Path], occurrence: str) -> tuple[dict[Path, int], str | None] | None:
        """Zero means recount independently, as for an older selector-only reply."""
        operation = "skill-history-current"
        result = SkillHistory.read(operation, paths, occurrence)
        if type(result) is list:
            selected = SkillHistory._selection(operation, paths, result)
            return (dict.fromkeys(selected, 0), None) if selected is not None else None
        if type(result) is not dict or set(result) != {"current", "snapshot"}:
            return None
        rows, snapshot = result["current"], result["snapshot"]
        if (type(snapshot) is not str or not re.fullmatch("[0-9a-f]{64}", snapshot)
                or type(rows) is not list or not 0 < len(rows) <= len(paths)
                or any(type(row) is not list or len(row) != 2
                       or type(row[1]) is not int or not 1 <= row[1] <= len(paths) for row in rows)
                or sum(row[1] for row in rows) > len(paths)):
            return None
        selected = SkillHistory._selection(operation, paths, [row[0] for row in rows])
        if selected is None:
            return None
        return dict(zip(selected, (row[1] for row in rows))), snapshot

    @staticmethod
    def snapshot_matches(paths: list[Path], snapshot: str) -> bool:
        digest = hashlib.sha256()
        try:
            for path in paths:
                meta = path.lstat()
                if not stat.S_ISREG(meta.st_mode):
                    return False
                digest.update((
                    f"{path.stem}:{meta.st_dev}:{meta.st_ino}:{meta.st_size}:"
                    f"{meta.st_mtime_ns}:{meta.st_ctime_ns}\n"
                ).encode("ascii"))
        except OSError:
            return False
        return digest.hexdigest() == snapshot

    @staticmethod
    def retained(paths: set[Path]) -> dict[str, int] | None:
        counts = SkillHistory.read("skill-history-retained", sorted(paths))
        if type(counts) is not dict or any(
            type(key) is not str or not _ID.fullmatch(key) or type(count) is not int or count < 1
            for key, count in counts.items()
        ) or sum(counts.values()) != len(paths):
            return None
        return counts
