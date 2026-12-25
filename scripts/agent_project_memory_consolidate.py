"""Read-only review of a project-memory store: records that need an agent decision.

Every rule here is a deterministic function of validated records and a date.
Nothing is merged, retired or renewed automatically: deciding which record is
right needs the agent to check its `source` against live evidence, and the
existing `capture --replaces` and `retire` mutations apply that decision.
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from agent_project_memory import APPLICABILITY_FIELDS, RECALLABLE_STATUSES, scan_records, _context_binding, _context_bound


DEFAULT_WITHIN_DAYS = 14
DUPLICATE_JACCARD = 0.8
_NATIVE_DATE = date
_NATIVE_DELTA = timedelta
_PUNCTUATION_RE = re.compile(r"[^\w\s]")
_DECISION_FIELDS = ("id", "scope", "body", "source", "review_on", *APPLICABILITY_FIELDS)
_NATIVE_DECISION_FIELDS = _DECISION_FIELDS


def normalize(text: str) -> str:
    """Lowercase, strip punctuation and fold whitespace runs."""
    return " ".join(_PUNCTUATION_RE.sub("", text.lower()).split())


_NATIVE_NORMALIZE = normalize
_NATIVE_NORMALIZE_CODE = normalize.__code__
_NATIVE_PUNCTUATION = _PUNCTUATION_RE


def _tokens(text: str) -> frozenset[str]:
    return frozenset(normalize(text).split())


def _jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _scopes_overlap(left: str, right: str) -> bool:
    return left == right or "all" in {left, right}


def _entry(record: dict[str, Any], reason: str = "") -> dict[str, Any]:
    entry = {key: record[key] for key in _DECISION_FIELDS if key in record}
    if reason:
        entry["reason"] = reason
    return entry


def _group(records: list[dict[str, Any]], reason: str) -> dict[str, Any]:
    return _ordered_group(sorted(records, key=lambda item: item["id"]), reason)


def _ordered_group(ordered, reason):
    return {
        "ids": [record["id"] for record in ordered],
        "reason": reason,
        "records": [_entry(record) for record in ordered],
    }


def _native_group(members, reason):
    # Rust sorts by id, and the decoder checks stable ties before projection.
    original, code, defaults = _REPORT_GROUP_CALLBACKS["_group"]
    if _group is original and _group.__code__ is code and _group.__defaults__ is defaults:
        return _ordered_group(members, reason)
    return _group(members, reason)


def _native_grouping_profile():
    return (globals().get("normalize") is _NATIVE_NORMALIZE and normalize.__code__ is _NATIVE_NORMALIZE_CODE
            and globals().get("_PUNCTUATION_RE") is _NATIVE_PUNCTUATION
            and all(globals().get(name) is original and original.__code__ is code
                    for name, (original, code) in _NATIVE_GROUP_CALLBACKS.items()))


def _raw_grouping(operation, records, threshold=0.8):
    if _native_grouping_profile():
        from support.native_memory_consolidation import NativeMemoryConsolidation
        return NativeMemoryConsolidation.raw_groups(operation, records, threshold)
    return None, False


def _duplicate_groups(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from support.native_memory_consolidation import NativeMemoryConsolidation
    groups, attempted = _raw_grouping("duplicate-groups", live, DUPLICATE_JACCARD)
    if groups is None and not attempted:
        groups = NativeMemoryConsolidation.groups("duplicate-groups", live, _tokens, DUPLICATE_JACCARD)
    if groups is None:
        return _duplicate_groups_reference(live)
    return [_native_group(members, _duplicate_reason()) for members in groups]


def _duplicate_reason() -> str:
    return (f"bodies share at least {DUPLICATE_JACCARD:.0%} of their words in overlapping "
            "scopes; merge with `capture --replaces <one>`, then retire the others")


def _duplicate_groups_reference(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Connected components over near-identical pairs, so a chain of close
    # copies is reported once. `live` is id-sorted, which keeps it stable.
    tokens = [_tokens(record["body"]) for record in live]
    parent = list(range(len(live)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left in range(len(live)):
        for right in range(left + 1, len(live)):
            if (_scopes_overlap(live[left]["scope"], live[right]["scope"])
                    and _jaccard(tokens[left], tokens[right]) >= DUPLICATE_JACCARD):
                parent[root(right)] = root(left)
    components: dict[int, list[dict[str, Any]]] = {}
    for index, record in enumerate(live):
        components.setdefault(root(index), []).append(record)
    groups = [members for members in components.values() if len(members) > 1]
    reason = _duplicate_reason()
    return sorted((_group(members, reason) for members in groups), key=lambda item: item["ids"])


def _shared_source_groups(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from support.native_memory_consolidation import NativeMemoryConsolidation
    groups, attempted = _raw_grouping("shared-source-groups", live)
    if groups is None and not attempted:
        groups = NativeMemoryConsolidation.groups("shared-source-groups", live, normalize)
    if groups is None:
        return _shared_source_groups_reference(live)
    reason = "records cite the same source; open it and keep, merge or retire the ones that disagree"
    return [_native_group(members, reason) for members in groups]


def _shared_source_groups_reference(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_source: dict[str, list[dict[str, Any]]] = {}
    for record in live:
        by_source.setdefault(normalize(record["source"]), []).append(record)
    reason = "records cite the same source; open it and keep, merge or retire the ones that disagree"
    groups = [_group(members, reason) for members in by_source.values() if len(members) > 1]
    return sorted(groups, key=lambda item: item["ids"])


_NATIVE_GROUP_CALLBACKS = {name:(globals()[name], globals()[name].__code__) for name in
    ("_tokens", "_jaccard", "_scopes_overlap", "_duplicate_groups_reference", "_shared_source_groups_reference")}


def _native_report_profile():
    return (_native_grouping_profile() and all(
        globals().get(name) is original and original.__code__ is code and original.__defaults__ is defaults
        for name,(original,code,defaults) in _REPORT_GROUP_CALLBACKS.items()))


def _report_groups(live):
    if _native_report_profile():
        from support.native_memory_consolidation import NativeMemoryConsolidation
        groups, attempted = NativeMemoryConsolidation.report_groups(live,DUPLICATE_JACCARD)
        if groups is not None:
            return _group_entries(groups)
        if attempted:
            return _duplicate_groups_reference(live), _shared_source_groups_reference(live)
    return _duplicate_groups(live), _shared_source_groups(live)


def _group_entries(groups):
    duplicates, shared = groups
    reason = "records cite the same source; open it and keep, merge or retire the ones that disagree"
    return ([_native_group(members,_duplicate_reason()) for members in duplicates],
            [_native_group(members,reason) for members in shared])


_REPORT_GROUP_CALLBACKS = {name:(globals()[name],globals()[name].__code__,globals()[name].__defaults__)
    for name in ("_raw_grouping","_duplicate_groups","_shared_source_groups","_group","_entry","_duplicate_reason")}


def _unfinished_replacements(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from support.native_memory_upkeep import NativeMemoryUpkeep
    selected = NativeMemoryUpkeep.replacements(live)
    if selected is None:
        return _unfinished_replacements_reference(live)
    return _replacement_entries(selected)


def _replacement_entries(selected):
    findings = []
    for record, replacements in selected:
        entry = _entry(record, "a live record replaces this one; `retire` it to finish "
                               "the interrupted replacement")
        entry["replaced_by"] = replacements
        findings.append(entry)
    return findings


def _unfinished_replacements_reference(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    replaced_by: dict[str, list[str]] = {}
    for record in live:
        if record.get("replaces"):
            replaced_by.setdefault(record["replaces"], []).append(record["id"])
    findings = []
    for record in live:
        if record["id"] in replaced_by:
            entry = _entry(record, "a live record replaces this one; `retire` it to finish "
                                   "the interrupted replacement")
            entry["replaced_by"] = sorted(replaced_by[record["id"]])
            findings.append(entry)
    return findings


def _native_relation_profile():
    return (_native_report_profile() and all(
        globals().get(name) is original and original.__code__ is code and original.__defaults__ is defaults
        for name,(original,code,defaults) in _RELATION_CALLBACKS.items()))


def _relation_entries(groups, replacements, *, rendered=None, rendered_groups=None):
    if rendered_groups is not None and _date_entry_profile() and _native_relation_profile():
        duplicates, shared = tuple(
            [{"ids": list(group["ids"]), "reason": group["reason"],
              "records": _materialize_report_entries(records, group["records"])}
             for records, group in zip(members, bucket)]
            for members, bucket in zip(groups, rendered_groups))
    else:
        duplicates, shared = _group_entries(groups)
    if (rendered is not None and _date_entry_profile() and _native_relation_profile()
            and _context_bound(_replacement_entries, _REPLACEMENT_ENTRY_BINDING)):
        unfinished = _materialize_report_entries((record for record, _ in replacements), rendered)
    else:
        unfinished = _replacement_entries(replacements)
    return {"duplicate_groups":duplicates,"shared_source_groups":shared,
            "unfinished_replacements":unfinished}


def _reference_relations(live):
    return {"duplicate_groups":_duplicate_groups_reference(live),
            "shared_source_groups":_shared_source_groups_reference(live),
            "unfinished_replacements":_unfinished_replacements_reference(live)}


def _report_relations(live):
    if _native_relation_profile():
        from support.native_memory_consolidation import NativeMemoryConsolidation
        result, attempted = NativeMemoryConsolidation.report_relations(live,DUPLICATE_JACCARD)
        if result is not None:
            return _relation_entries(*result)
        if attempted:
            return _reference_relations(live)
    duplicates, shared = _report_groups(live)
    return {"duplicate_groups":duplicates,"shared_source_groups":shared,
            "unfinished_replacements":_unfinished_replacements(live)}


_RELATION_CALLBACKS = {name:(globals()[name],globals()[name].__code__,globals()[name].__defaults__)
    for name in ("_report_groups","_unfinished_replacements","_unfinished_replacements_reference",
                 "_group_entries","_replacement_entries")}


def _live_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from support.native_memory_upkeep import NativeMemoryUpkeep
    selected = NativeMemoryUpkeep.live(records, RECALLABLE_STATUSES)
    return selected if selected is not None else _live_records_reference(records)


def _live_records_reference(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted((record for record in records if record["status"] in RECALLABLE_STATUSES),
                  key=lambda item: item["id"])


def _review_buckets(live: list[dict[str, Any]], today: date, horizon: date):
    from support.native_memory_review import NativeMemoryReview
    if date is _NATIVE_DATE and timedelta is _NATIVE_DELTA:
        selected = NativeMemoryReview.partition(live, today, horizon)
        if selected is not None:
            return selected
    return _review_buckets_reference(live, today, horizon)


def _review_buckets_reference(live: list[dict[str, Any]], today: date, horizon: date):
    review_on = {record["id"]: date.fromisoformat(record["review_on"]) for record in live}
    # Keep projection interleaved with comparisons for customized records/dates.
    return ((record for record in live if review_on[record["id"]] <= today),
            (record for record in live if today < review_on[record["id"]] <= horizon))


def _report_inputs(records, today, within_days):
    ordinary = (date is _NATIVE_DATE and timedelta is _NATIVE_DELTA
        and _DECISION_FIELDS is _NATIVE_DECISION_FIELDS and _native_relation_profile() and all(
        globals().get(name) is original and original.__code__ is code and original.__defaults__ is defaults
        for name,(original,code,defaults) in _PLAN_CALLBACKS.items()))
    if ordinary:
        from support.native_memory_consolidation import NativeMemoryConsolidation, _REPORT_PLAN_BINDING
        render = (_date_entry_profile()
                  and _context_bound(NativeMemoryConsolidation.report_plan, _REPORT_PLAN_BINDING))
        plan, attempted = NativeMemoryConsolidation.report_plan(
            records,today,within_days,RECALLABLE_STATUSES,DUPLICATE_JACCARD,
            **({"render_dates":True} if render else {}))
        if plan is not None:
            dates = plan[2] if render and _date_entry_profile() else None
            return plan[0], plan[1], False, dates
        if attempted:
            live = _live_records_reference(records)
            expired, expiring = _review_buckets_reference(live,today,today+timedelta(days=within_days))
            return (live,expired,expiring), None, True, None
    from support.native_memory_review import NativeMemoryReview
    selected = (NativeMemoryReview.findings_inputs(records, today, within_days, RECALLABLE_STATUSES)
                if date is _NATIVE_DATE and timedelta is _NATIVE_DELTA else None)
    if selected is None:
        live = _live_records(records)
        horizon = today + timedelta(days=within_days)
        expired, expiring = _review_buckets(live, today, horizon)
        selected = live, expired, expiring
    return selected, None, False, None


_PLAN_CALLBACKS = {name:(globals()[name],globals()[name].__code__,globals()[name].__defaults__)
    for name in ("_report_relations","_live_records","_live_records_reference","_review_buckets",
                 "_review_buckets_reference","_relation_entries","_reference_relations")}


_DATE_ENTRY_BINDING = _context_binding(_entry)
_RELATION_ENTRY_BINDING = _context_binding(_relation_entries)
_REPLACEMENT_ENTRY_BINDING = _context_binding(_replacement_entries)


def _date_entry_profile():
    return _DECISION_FIELDS is _NATIVE_DECISION_FIELDS and _context_bound(_entry, _DATE_ENTRY_BINDING)


def _report_date_entries(records, rendered, *, within_days=None):
    if rendered is None:
        reason = ("review date reached; recheck the source, then renew with "
                  "`capture --replaces` and a new date, or `retire`" if within_days is None
                  else f"review date within {within_days} days; renew or retire ahead of time")
        return [_entry(record, reason) for record in records]
    return _materialize_report_entries(records, rendered)


def _materialize_report_entries(records, rendered):
    entries = []
    for record, row in zip(records, rendered):
        entry = dict(row)
        native_reason = entry.pop("reason", None)
        replacements = entry.pop("replaced_by", None)
        for key in _NATIVE_DECISION_FIELDS[5:]:
            if key in record:
                entry[key] = record[key]
        if native_reason is not None:
            entry["reason"] = native_reason
        if replacements is not None:
            entry["replaced_by"] = list(replacements)
        entries.append(entry)
    return entries


def findings(records: list[dict[str, Any]], unreadable: int, *, today: date,
             within_days: int = DEFAULT_WITHIN_DAYS) -> dict[str, Any]:
    """Classify validated records; the result carries bodies for the agent only."""
    if within_days < 0:
        from support.native_probe_transport import NativeProbe

        reply = NativeProbe.request("--completion-probe", "memory-cli-guard", {
            "command": "consolidate", "within_days": within_days,
        })
        err = (
            reply["error"]
            if isinstance(reply, dict) and reply == {
                "valid": False, "mode": "consolidate", "mutating": False,
                "error": "--within-days must not be negative",
            }
            else "--within-days must not be negative"
        )
        raise ValueError(err)
    selected, relations, reference, rendered = _report_inputs(records,today,within_days)
    entries = rendered if rendered is not None else {}
    if ("assembled" in entries and _context_bound(_relation_entries, _RELATION_ENTRY_BINDING)
            and _context_bound(_replacement_entries, _REPLACEMENT_ENTRY_BINDING)
            and _native_relation_profile()):
        return {**entries["assembled"], "unreadable": unreadable}
    live, expired, expiring = selected
    report = {
        "today": today.isoformat(),
        "within_days": within_days,
        "expired": _report_date_entries(expired, entries.get("expired")),
        "expiring": _report_date_entries(expiring, entries.get("expiring"),
            within_days=within_days),
    }
    if relations is not None:
        options = {}
        if entries and _context_bound(_relation_entries, _RELATION_ENTRY_BINDING):
            options = {"rendered":entries.get("unfinished_replacements"),
                       "rendered_groups":entries.get("groups")}
        report.update(_relation_entries(*relations, **options))
    else:
        report.update(_reference_relations(live) if reference else _report_relations(live))
    report["unreadable"] = unreadable
    return report


_STORE_SCAN_BINDING = _context_binding(scan_records)


def consolidate(project: Path, *, today: date | None = None,
                within_days: int = DEFAULT_WITHIN_DAYS) -> dict[str, Any]:
    """Scan one repository's store and report what needs a decision."""
    return _read_report(project, today, within_days, render=False)


def _report_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate report key")
    return obj


def _store_buckets(report):
    from support.native_memory_consolidation import _store_entry

    for key in ("expired", "expiring", "unfinished_replacements"):
        if any(not _store_entry(row, replacement=key == "unfinished_replacements") for row in report[key]):
            return False
    for key in ("duplicate_groups", "shared_source_groups"):
        for group in report[key]:
            if (type(group) is not dict or set(group) != {"ids", "reason", "records"}
                    or type(group["reason"]) is not str or not group["reason"]
                    or type(group["records"]) is not list or len(group["records"]) < 2
                    or any(not _store_entry(row, reason=False) for row in group["records"])
                    or group["ids"] != [row["id"] for row in group["records"]]):
                return False
    return True


def _template_fields(table):
    if set(table) != {"texts","rows"} or type(table["rows"]) is not list:
        return None
    texts = table["texts"]
    if (type(texts) is not list or not texts
            or any(type(text) is not str or not 1 <= len(text) <= 500 for text in texts)
            or len(set(texts)) != len(texts)):
        return None
    rows, used = [], 0
    for fields in table["rows"]:
        if type(fields) is not dict:
            return None
        row = {}
        for key, slot in fields.items():
            if type(slot) is not int or not 0 <= slot < len(texts) or slot > used:
                return None
            used = max(used, slot + 1)
            row[key] = texts[slot]
        rows.append(row)
    return rows if used == len(texts) else None


def _member_group(group, identifiers, restore):
    if set(group) != {"reason", "records"}:
        raise ValueError
    ids, members = [], []
    for entry in group["records"]:
        if type(entry) is int and 0 <= entry < len(identifiers):
            member = identifier = identifiers[entry]
        else:
            member = restore(entry)
            identifier = member["id"]
            identifiers.append(identifier)
        if ids and identifier <= ids[-1]:
            raise ValueError
        ids.append(identifier)
        members.append(member)
    return {"ids":ids, "reason":group["reason"], "records":members}


def _restore_decisions(report, templates):
    """Expand complete entries before validating backward links and group IDs."""
    indexed = type(templates) is dict and templates.get("member_slots") is True
    if indexed:
        templates = {k:v for k,v in templates.items() if k != "member_slots"}
    if type(templates) is dict:
        templates = _template_fields(templates)
    if type(templates) is not list or not templates:
        return None
    limits = {"scope":41, "body":500, "source":200, "review_on":10,
              "applies_when":160, "not_when":160, "reason":160}
    unique = set()
    for fields in templates:
        if (type(fields) is not dict or not {"scope","body","source","review_on"} <= fields.keys()
                or any(k not in limits or type(v) is not str or not 1 <= len(v) <= limits[k]
                       for k,v in fields.items())):
            return None
        unique.add(frozenset(fields.items()))
    if len(unique) != len(templates):
        return None
    used = 0

    def restore(entry, replacement=False):
        nonlocal used
        if type(entry) is not list or len(entry) != (3 if replacement else 2):
            raise ValueError
        identifier, slot = entry[:2]
        if (type(identifier) is not str or type(slot) is not int
                or not 0 <= slot < len(templates) or slot > used):
            raise ValueError
        if slot == used:
            used += 1
        row = {"id":identifier, **templates[slot]}
        if replacement:
            row["replaced_by"] = entry[2]
        return row

    expanded = dict(report)
    try:
        decisions = ("expired", "expiring", "unfinished_replacements")
        for key in decisions:
            expanded[key] = [restore(entry, key == "unfinished_replacements") for entry in report[key]]
        if indexed:
            identifiers = list(dict.fromkeys(row["id"] for key in decisions for row in expanded[key]))
        for key in ("duplicate_groups", "shared_source_groups"):
            expanded[key] = []
            for group in report[key]:
                if type(group) is not dict or type(group.get("records")) is not list:
                    return None
                if indexed:
                    expanded[key].append(_member_group(group, identifiers, restore))
                    continue
                members = [entry if type(entry) is str else restore(entry) for entry in group["records"]]
                expanded[key].append(dict(group, records=members))
    except ValueError:
        return None
    return expanded if used == len(templates) else None


def _read_report(project, today, within_days, *, render):
    if ((today is None or type(today) is _NATIVE_DATE) and type(within_days) is int and 0 <= within_days
            and date is _NATIVE_DATE and timedelta is _NATIVE_DELTA
            and _date_entry_profile() and _native_relation_profile()
            and _context_bound(scan_records, _STORE_SCAN_BINDING)):
        from agent_project_memory import store_dir
        from support.native_memory import store_profile
        current = date.today() if today is None else today
        try:
            horizon = current + timedelta(days=within_days)
        except OverflowError:
            horizon = None  # The compatibility path preserves validation order.
        if horizon is not None:
            result = store_profile("consolidate", store_dir(project),
                **({"render": True} if render else {}),
                review={"today": current.isoformat(), "horizon": horizon.isoformat(),
                        "render_days": within_days, "statuses": sorted(RECALLABLE_STATUSES)})
            text = None
            if render and type(result) is dict and set(result) == {"text"}:
                candidate = result["text"]
                if type(candidate) is str and "\n" not in candidate and "\r" not in candidate:
                    try:
                        result = {"report": json.loads(candidate, object_pairs_hook=_report_object)}
                        text = candidate
                    except (ValueError, RecursionError):
                        pass
            if type(result) is dict and set(result) in ({"report"}, {"linked_report"}, {"linked_report","templates"}):
                linked = "linked_report" in result
                report = result["linked_report" if linked else "report"]
                buckets = ("expired", "expiring", "duplicate_groups", "shared_source_groups",
                           "unfinished_replacements")
                if (type(report) is dict and report.get("today") == current.isoformat()
                        and type(report.get("within_days")) is int and report["within_days"] == within_days
                        and type(report.get("unreadable")) is int and report["unreadable"] >= 0
                        and len(report) == 8 and all(type(report.get(k)) is list for k in buckets)):
                    if "templates" in result:
                        report = _restore_decisions(report, result["templates"])
                    if linked and report is not None:
                        from support.native_memory_consolidation import _expand_groups
                        report = _expand_groups(report)
                    if report is not None and _store_buckets(report):
                        return text if text is not None else report
    records, unreadable = scan_records(project)
    return findings(records, unreadable, today=today or date.today(), within_days=within_days)


def summary_line(report: dict[str, Any], project: Path, launcher: str) -> str:
    """One content-free start notice, or "" when nothing needs a decision."""
    counts = {
        "expired": len(report["expired"]),
        "expiring": len(report["expiring"]),
        "duplicates": len(report["duplicate_groups"]),
        "shared_source": len(report["shared_source_groups"]),
        "unfinished": len(report["unfinished_replacements"]),
    }
    expected_line = _summary_counts_line(counts, project, launcher)
    if isinstance(project, (Path, str)) and isinstance(launcher, str):
        from support.native_probe_transport import NativeProbe

        has_findings = any(counts.values())
        expected_cmd = _summary_command(project, launcher) if has_findings else ""
        reply = NativeProbe.request("--completion-probe", "memory-summary-notice", {
            "counts": counts, "project": str(project), "launcher": launcher,
        })
        if (
            isinstance(reply, dict)
            and reply == {"line": expected_line, "command": expected_cmd, "has_findings": has_findings}
            and type(reply["has_findings"]) is bool
        ):
            return reply["line"]
    return expected_line


def startup_summary_line(records: list[dict[str, Any]], project: Path, launcher: str,
                         *, today: date) -> str:
    """Linear, content-free hints; fuzzy comparison belongs to explicit consolidate."""
    if (normalize is _NATIVE_NORMALIZE and normalize.__code__ is _NATIVE_NORMALIZE_CODE
            and _PUNCTUATION_RE is _NATIVE_PUNCTUATION and date is _NATIVE_DATE):
        from support.native_memory_startup import NativeMemoryStartup
        render = _startup_render_profile()
        counts = (NativeMemoryStartup.hints(records,today,RECALLABLE_STATUSES,render=True) if render
                  else NativeMemoryStartup.hints(records,today,RECALLABLE_STATUSES))
        if counts is not None:
            if render:
                counts, text = counts
                if text is not None and _startup_render_profile():
                    return f"{text} -> {_summary_command(project,launcher)}" if text else ""
            return _summary_counts_line(counts, project, launcher)
        return _startup_summary_line_reference(records, project, launcher, today=today)
    from support.native_memory_upkeep import NativeMemoryUpkeep
    packet = NativeMemoryUpkeep.startup(records, normalize, date.fromisoformat, today,
                                      RECALLABLE_STATUSES, strict_dates=date is _NATIVE_DATE)
    if packet is None:
        return _startup_summary_line_reference(records, project, launcher, today=today)
    counts, prepared = packet
    if counts is None:
        return _startup_summary_line_reference(records, project, launcher, today=today, _prepared=prepared)
    return _summary_counts_line(counts, project, launcher)


def _startup_summary_line_reference(records: list[dict[str, Any]], project: Path, launcher: str,
                                    *, today: date, _prepared: list[dict[str, Any]] | None = None) -> str:
    live = [record for record in records if record["status"] in RECALLABLE_STATUSES]
    bodies: dict[str, Counter] = defaultdict(Counter)
    sources: Counter = Counter()
    replaced = {record.get("replaces") for record in live}
    for index, record in enumerate(live):
        body = normalize(record["body"]) if _prepared is None else _prepared[index]["body"]
        if body:
            bodies[body][record["scope"]] += 1
        source = normalize(record["source"]) if _prepared is None else _prepared[index]["source"]
        sources[source] += 1
    # An `all` record bridges otherwise disjoint route groups with the same body.
    exact_duplicates = sum(
        int(sum(scopes.values()) > 1) if scopes["all"] else sum(n > 1 for n in scopes.values())
        for scopes in bodies.values()
    )
    counts = {
        "expired": sum(date.fromisoformat(record["review_on"]) <= today if _prepared is None
                       else _prepared[index]["review"] <= today.toordinal() for index, record in enumerate(live)),
        "exact_duplicates": exact_duplicates,
        "shared_source": sum(n > 1 for n in sources.values()),
        "unfinished": sum(record["id"] in replaced for record in live),
    }
    return _summary_counts_line(counts, project, launcher)


def _summary_counts_line(counts: dict[str, int], project: Path, launcher: str) -> str:
    if not any(counts.values()):
        return ""
    command = _summary_command(project, launcher)
    rendered = " ".join(f"{name}={count}" for name, count in counts.items())
    return f"Project memory upkeep: {rendered} -> {command}"


def _summary_command(project, launcher):
    return shlex.join([launcher, "project-memory", "--project", str(project), "consolidate"])


def _startup_render_profile():
    from support import native_memory_startup as startup, native_memory_upkeep as upkeep
    return (_context_bound(_summary_counts_line,_SUMMARY_BINDING)
        and _context_bound(startup.NativeMemoryStartup.hints,startup._HINTS_BINDING)
        and startup._COUNTS is upkeep._STARTUP_COUNTS
        and all(_context_bound(getattr(upkeep.NativeMemoryUpkeep,name,None),mark)
                for name,mark in upkeep._STARTUP_RENDER_BINDINGS.items()))


_SUMMARY_BINDING = _context_binding(_summary_counts_line)
