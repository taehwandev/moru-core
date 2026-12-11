"""Read bounded observation history without granting any write authority.

Owner: canonical skill history batches. Allowed imports: skill signal catalog,
stdlib and native transport. Forbidden imports: locks, writers and gates.
Callers/tests: skill learning, curation, review, retention, test_agent_skill_history.
Verification: canonical IDs, negative controls and declined-batch fallback.
"""
from __future__ import annotations

import re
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
    def retained(paths: set[Path]) -> dict[str, int] | None:
        counts = SkillHistory.read("skill-history-retained", sorted(paths))
        if type(counts) is not dict or any(
            type(key) is not str or not _ID.fullmatch(key) or type(count) is not int or count < 1
            for key, count in counts.items()
        ) or sum(counts.values()) != len(paths):
            return None
        return counts
