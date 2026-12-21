#!/usr/bin/env python3
"""Evaluate project-memory retrieval on synthetic fixtures, without store writes.

This developer tool measures selection and rendered context, not learning,
applicability judgments, model accuracy, token usage or production performance.
An alternate engine root may contain an unchanged historical memory module.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any


SCRIPTS = Path(__file__).resolve().parent
DEFAULT_FIXTURE = SCRIPTS.parent / "tests/fixtures/project-memory-experience-cases.json"
ID_RE = re.compile(r"[0-9a-f]{16}\Z")
SCOPE_RE = re.compile(r"[a-z][a-z0-9_-]{1,40}\Z")
RECORD_FIELDS = {"id", "body", "source", "scope", "status", "review_in_days",
                 "applies_when", "not_when", "replaces"}
CASE_FIELDS = {"id", "category", "scope", "request", "target_summary", "target_paths",
               "expected_relevant", "applicability_expectation"}


def _line(value: Any, maximum: int, label: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.isprintable():
        raise ValueError(f"{label} must be one printable line of 1–{maximum} characters")
    return value


def _scope(value: Any) -> str:
    if not isinstance(value, str) or not SCOPE_RE.fullmatch(value):
        raise ValueError("scope must be a workflow slug")
    return value


def load_fixture(path: Path, *, native: bool = False) -> dict[str, Any]:
    if native and type(path) is type(Path()):
        fixture = _native_load_fixture(path)
        if fixture is not None:
            return fixture
    fixture = json.loads(path.read_text(encoding="utf-8"))
    _validate_fixture(fixture)
    return fixture


def _native_load_fixture(path: Path) -> dict[str, Any] | None:
    from support.native_probe_transport import NativeProbe

    result = NativeProbe.request("--memory-probe", "experience-fixture", {
        "path": str(path), "unicode": unicodedata.unidata_version,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
    })
    if type(result) is dict:
        if set(result) == {"error"} and type(result["error"]) is str:
            raise ValueError(result["error"])
        if set(result) == {"fixture"} and type(result["fixture"]) is dict:
            return result["fixture"]
    return None


def _validate_fixture(fixture: object) -> None:
    if not isinstance(fixture, dict) or type(fixture.get("schema_version")) is not int or fixture["schema_version"] != 1:
        raise ValueError("fixture schema_version must be 1")
    _line(fixture.get("description"), 1000, "description")
    records, cases = fixture.get("records"), fixture.get("cases")
    if not isinstance(records, list) or not records or not isinstance(cases, list) or not cases:
        raise ValueError("fixture needs nonempty records and cases lists")
    ids: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or set(record) - RECORD_FIELDS:
            raise ValueError("record contains unsupported fields")
        identifier = record.get("id")
        if not isinstance(identifier, str) or not ID_RE.fullmatch(identifier) or identifier in ids:
            raise ValueError("record ids must be unique 16-character lowercase hex strings")
        ids.add(identifier)
        _line(record.get("body"), 500, "body")
        _line(record.get("source"), 200, "source")
        _scope(record.get("scope", "task"))
        if not isinstance(record.get("status", "active"), str) or record.get("status", "active") not in {"active", "approved", "pending", "retired"}:
            raise ValueError("record status is invalid")
        days = record.get("review_in_days", 30)
        if isinstance(days, bool) or not isinstance(days, int) or not -365 <= days <= 365:
            raise ValueError("review_in_days must be an integer between -365 and 365")
        for field in ("applies_when", "not_when"):
            if field in record:
                _line(record[field], 160, field)
    for record in records:
        if "replaces" in record and (not isinstance(record["replaces"], str) or
                                    record["replaces"] not in ids or record["replaces"] == record["id"]):
            raise ValueError("replaces must reference another fixture record")
    case_ids: set[str] = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) - CASE_FIELDS:
            raise ValueError("case contains unsupported fields")
        identifier = _line(case.get("id"), 80, "case id")
        if identifier in case_ids:
            raise ValueError("case ids must be unique")
        case_ids.add(identifier)
        _line(case.get("category"), 80, "category")
        _scope(case.get("scope", "task"))
        for field in ("request", "target_summary"):
            if field in case and (not isinstance(case[field], str) or
                                  (case[field] and not case[field].isprintable())):
                raise ValueError(f"{field} must be a printable string")
        paths = case.get("target_paths", [])
        if not isinstance(paths, list) or any(not isinstance(item, str) or not item or
                                            not item.isprintable() for item in paths):
            raise ValueError("target_paths must contain nonempty printable strings")
        expected = case.get("expected_relevant")
        if not isinstance(expected, list) or any(not isinstance(item, str) or item not in ids
                                                for item in expected) or len(set(expected)) != len(expected):
            raise ValueError("expected_relevant must contain unique fixture record ids")
        if "applicability_expectation" in case:
            _line(case["applicability_expectation"], 1000, "applicability_expectation")


def load_engine(root: Path) -> ModuleType:
    path = root.resolve() / "agent_project_memory.py"
    spec = importlib.util.spec_from_file_location("_moru_experience_engine", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load memory engine: {path}")
    # A historical module can reuse unchanged dependencies from this checkout.
    original_path = sys.path[:]
    try:
        sys.path[:0] = [str(root.resolve()), str(SCRIPTS)]
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = original_path
    return module


def _python_records(engine, items, today):
    records = []
    for item in items:
        record = {key: value for key, value in item.items() if key != "review_in_days"}
        record.update(schema_version=1, status=item.get("status", "active"),
                      scope=item.get("scope", "task"), created_at=f"{today}T00:00:00+00:00",
                      review_on=(today + timedelta(days=item.get("review_in_days", 30))).isoformat())
        record["digest"] = engine._digest(record)
        records.append(record)
    return records


def _native_records(items, today):
    from support.native_probe_transport import NativeProbe

    result = NativeProbe.request("--memory-probe", "experience-records", {
        "today": today.isoformat(), "records": items,
    })
    if type(result) is dict and set(result) == {"records"}:
        records = result["records"]
        if type(records) is list and len(records) == len(items) and all(type(row) is dict for row in records):
            return records
    return None


def _evaluation_records(engine, items, today, *, native):
    records = _native_records(items, today) if native else None
    return records if records is not None else _python_records(engine, items, today)


def _observe(engine, cases, project, records):
    for case in cases:
        context = {"records": records, "request": case.get("request", ""),
                   "target_summary": case.get("target_summary", ""),
                   "target_paths": tuple(case.get("target_paths", []))}
        scope = case.get("scope", "task")
        ranked = engine._recall(project, scope, **context)
        lines = engine.recall_lines(project, scope, **context)
        payloads = [line[2:] for line in lines if line.startswith("- ")]
        rendered = [json.loads(payload)["id"] for payload in payloads]
        if len(rendered) != len(set(rendered)):
            raise ValueError("engine rendered duplicate ids")
        if not set(rendered).issubset({record["id"] for record in records}):
            raise ValueError("engine rendered an unknown fixture id")
        yield case, [record["id"] for record in ranked], rendered, payloads


def _python_metrics(observations):
    results = []
    totals = {"relevant_rendered": 0, "rendered": 0, "expected": 0,
              "irrelevant_selections": 0, "misses": 0, "payload_characters": 0}
    for case, ranked_ids, rendered, payloads in observations:
        expected = set(case["expected_relevant"])
        selected = set(rendered)
        counts = {"relevant_rendered": len(selected & expected), "rendered": len(rendered),
                  "expected": len(expected), "irrelevant_selections": len(selected - expected),
                  "misses": len(expected - selected),
                  "payload_characters": sum(map(len, payloads))}
        if case["category"] != "listing":
            for key, value in counts.items():
                totals[key] += value
        results.append({"id": case["id"], "category": case["category"],
                        "ranked_ids": ranked_ids,
                        "rendered_ids": rendered, "expected_relevant": case["expected_relevant"],
                        "false_inclusions": sorted(selected - expected),
                        "missed_ids": sorted(expected - selected), **counts,
                        **({"applicability_expectation": case["applicability_expectation"]}
                           if "applicability_expectation" in case else {})})
    totals.update(precision=(totals["relevant_rendered"] / totals["rendered"]
                             if totals["rendered"] else None),
                  recall=(totals["relevant_rendered"] / totals["expected"]
                          if totals["expected"] else None))
    return {"case_count": len(results),
            "retrieval_case_count": sum(item["category"] != "listing" for item in results),
            "total_payload_characters": sum(item["payload_characters"] for item in results),
            "metrics": totals, "cases": results}


def _native_metrics(observations):
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return _python_metrics(observations)
    observations = list(observations)
    result = NativeProbe.request("--memory-probe", "experience-metrics", {"observations": observations})
    return _metrics_response(result, len(observations)) or _python_metrics(observations)


def _metrics_response(result, count):
    fields = {"case_count", "retrieval_case_count", "total_payload_characters", "metrics", "cases"}
    if (type(result) is dict and set(result) == fields
            and type(result["case_count"]) is int and result["case_count"] == count
            and type(result["metrics"]) is dict and type(result["cases"]) is list
            and len(result["cases"]) == count and all(type(row) is dict for row in result["cases"])):
        return result
    return None


def _recall_input(engine, cases, records, observed_on):
    return {
        "unicode": unicodedata.unidata_version, "today": observed_on.isoformat(),
        "records": records, "cases": cases,
        "limits": {"items": engine.MAX_RECALL_ITEMS, "chars": engine.MAX_RECALL_CHARS,
                   "previous": engine.MAX_PREVIOUS_CHARS},
    }


def _native_recall_metrics(engine, cases, records, *, prepare_on=None):
    from support.native_probe_transport import NativeProbe

    observed_on = date.today() if prepare_on is None else prepare_on
    operation = "experience-recall-metrics" if prepare_on is None else "experience-evaluate"
    result = NativeProbe.request("--memory-probe", operation, _recall_input(engine, cases, records, observed_on))
    # The reference takes a fresh local date at each rank/render boundary.
    if date.today() != observed_on:
        return None
    return _metrics_response(result, len(cases))


def evaluate(engine: ModuleType, fixture: dict[str, Any], project: Path, *, native: bool = False) -> dict[str, Any]:
    today = date.today()
    items, cases = fixture["records"], fixture["cases"]
    metrics = _native_recall_metrics(engine, cases, items, prepare_on=today) if native else None
    if metrics is None:
        # Keep separate probes for older launchers and unsupported batches.
        records = _evaluation_records(engine, items, today, native=native)
        metrics = _native_recall_metrics(engine, cases, records) if native else None
        if metrics is None:
            compute = _native_metrics if native else _python_metrics
            metrics = compute(_observe(engine, cases, project, records))
    return {"schema_version": 1, "synthetic": True, "evaluation_date": today.isoformat(),
            "measurement": "rendered retrieval only; listing cases and applicability judgments are excluded from retrieval metrics",
            **metrics}


def _input_provenance(engine: Path, fixture: Path) -> dict:
    from support.native_probe_transport import NativeProbe

    inputs = {"engine": engine, "fixture": fixture}
    native = NativeProbe.request("--memory-probe", "experience-input-provenance",
                                 {name: str(path) for name, path in inputs.items()})
    if type(native) is dict and native.keys() == inputs.keys() and all(
        type(row) is dict and set(row) == {"path", "sha256"}
        and type(row["path"]) is str and Path(row["path"]).is_absolute()
        and type(row["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
        for row in native.values()
    ):
        return native
    return {name: {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            for name, path in inputs.items()}


def _report_text(report: dict) -> str:
    from support.native_probe_transport import NativeProbe

    native = NativeProbe.request("--memory-probe", "experience-report-text", {"report": report})
    if type(native) is dict and set(native) == {"text"} and type(native["text"]) is str:
        return native["text"]
    return json.dumps(report, ensure_ascii=False, indent=2)


def _native_report(engine, fixture, path: Path) -> str | None:
    from support.native_probe_transport import NativeProbe

    today = date.today()
    result = NativeProbe.request("--memory-probe", "experience-report", {
        "evaluation": _recall_input(engine, fixture["cases"], fixture["records"], today),
        "fixture": str(path),
    })
    return _checked_report(result, today, path, (case["id"] for case in fixture["cases"]))


def _default_report(path=DEFAULT_FIXTURE):
    from support.native_probe_transport import NativeProbe

    today = date.today()
    result = NativeProbe.request("--memory-probe", "experience-report", {
        "fixture": str(path), "engine": str(SCRIPTS / "agent_project_memory.py"),
        "today": today.isoformat(), "unicode": unicodedata.unidata_version,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        **({"case_ids": True} if path != DEFAULT_FIXTURE else {}),
    })
    if path == DEFAULT_FIXTURE:
        return _checked_report(result, today, path)
    ids = result.get("case_ids") if type(result) is dict else None
    if (type(ids) is not list or not ids
            or any(type(key) is not str or not 1 <= len(key) <= 80 or not key.isprintable() for key in ids)
            or len(set(ids)) != len(ids)):
        return None
    packet = {key: value for key, value in result.items() if key != "case_ids"}
    return _checked_report(packet, today, path, ids)


def _checked_report(result, today, path, expected_ids=None):
    if (type(result) is not dict or set(result) != {"text", "case_count", "evaluation_date"}
            or result["evaluation_date"] != today.isoformat() or date.today() != today
            or type(result["case_count"]) is not int or result["case_count"] <= 0
            or type(result["text"]) is not str or result["text"].endswith("\n")):
        return None
    try:
        report = json.loads(result["text"])
    except (ValueError, RecursionError):
        return None
    if (type(report) is not dict or report.get("synthetic") is not True
            or report.get("evaluation_date") != today.isoformat()
            or type(report.get("case_count")) is not int or report["case_count"] != result["case_count"]
            or type(report.get("cases")) is not list or len(report["cases"]) != result["case_count"]
            or any(type(row) is not dict or type(row.get("id")) is not str for row in report["cases"])
            or type(report.get("inputs")) is not dict or set(report["inputs"]) != {"engine", "fixture"}):
        return None
    if expected_ids is not None and [row["id"] for row in report["cases"]] != list(expected_ids):
        return None
    for key, source in (("fixture", path), ("engine", SCRIPTS / "agent_project_memory.py")):
        entry = report["inputs"][key]
        if (type(entry) is not dict or set(entry) != {"path", "sha256"}
                or entry["path"] != str(source.resolve()) or type(entry["sha256"]) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            return None
    return result["text"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-root", type=Path, default=SCRIPTS)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    args = parser.parse_args(argv)
    try:
        if args.engine_root == SCRIPTS:
            text = _default_report(args.fixture)
            if text is not None:
                print(text)
                return 0
        fixture = load_fixture(args.fixture, native=args.engine_root == SCRIPTS)
        engine = load_engine(args.engine_root)
        if args.engine_root == SCRIPTS:
            text = _native_report(engine, fixture, args.fixture)
            if text is not None:
                print(text)
                return 0
        report = evaluate(engine, fixture, SCRIPTS.parent, native=args.engine_root.resolve() == SCRIPTS)
        report["inputs"] = _input_provenance(args.engine_root / "agent_project_memory.py", args.fixture)
        print(_report_text(report))
    except (OSError, ValueError, ImportError, AttributeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
