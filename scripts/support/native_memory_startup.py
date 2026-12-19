"""Owner: NativeMemoryStartup; allowed: stdlib, NativeProbe, upkeep profile guards.
Forbidden: normalization/count algorithms, store IO, writes, providers/authority.
Callers/tests: canonical startup_summary_line and native startup-text parity tests.
"""
from datetime import date

from support.native_memory_upkeep import NativeMemoryUpkeep, _COUNTS
from support.native_probe_transport import NativeProbe


class NativeMemoryStartup:
    @staticmethod
    def hints(records, today, statuses, *, render=False):
        if (type(render) is not bool or not NativeMemoryUpkeep._profile(records, ("status",))
                or type(statuses) is not frozenset or any(type(s) is not str for s in statuses)):
            return None
        live_count = 0
        for row in records:
            if row["status"] in statuses:
                if not NativeMemoryUpkeep._profile([row], ("id", "body", "scope", "source", "review_on"), links=True):
                    return None
                live_count += 1
        if type(today) is not date:
            return None
        if not live_count:
            counts = dict.fromkeys(_COUNTS, 0)
            return (counts, "") if render else counts
        try:
            if not NativeProbe.available():
                return None
        except (OSError, ValueError, RuntimeError):
            return None
        rows = []
        for record in records:
            row = dict.fromkeys(("id", "body", "scope", "source", "review", "replaces"))
            row["status"] = record["status"]
            if record["status"] in statuses:
                row.update({key:record[key] for key in ("id", "body", "scope", "source")},
                           review=record["review_on"],replaces=record.get("replaces"))
            rows.append(row)
        result = NativeMemoryUpkeep._request("upkeep-startup-text", rows, today=today.isoformat(),
                                            statuses=sorted(statuses), **({"render":True} if render else {}))
        keys = ({"counts"},{"counts","text"}) if render else ({"counts"},)
        counts = result.get("counts") if type(result) is dict and set(result) in keys else None
        if (type(counts) is dict and set(counts) == set(_COUNTS)
                and all(type(n) is int and 0 <= n <= live_count for n in counts.values())):
            counts = {key:counts[key] for key in _COUNTS}
            if not render:return counts
            text = result.get("text")
            if "text" in result and (type(text) is not str or len(text) > 200
                    or bool(text) != any(counts.values())
                    or text and text.split(" ") != [
                        "Project", "memory", "upkeep:",
                        *(f"{key}={value}" for key, value in counts.items())
                    ]):
                return None
            return counts, text
        return None


_HINTS_BINDING = (NativeMemoryStartup.hints,NativeMemoryStartup.hints.__code__,
    NativeMemoryStartup.hints.__defaults__,dict(NativeMemoryStartup.hints.__kwdefaults__ or {}))
