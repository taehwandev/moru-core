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
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_experience_policy(operation: str, payload: dict, fallback: dict, *, native: bool = True) -> dict:
    if not native:
        return fallback
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _ordinary_option_value(value: str) -> bool:
    if not value.startswith("-") or value == "-":
        return True
    number = value[1:-1] if value.endswith("\n") else value[1:]
    if "." in number:
        whole, frac = number.split(".", 1)
        return (not whole or whole.isdecimal()) and bool(frac) and frac.isdecimal()
    return bool(number) and number.isdecimal()


def _parse_cli_policy_python(argv: list[str], default_engine_root: str, default_fixture: str,
                             prescan_ambiguity: bool = False) -> dict:
    ambig = lambda tok: f"ambiguous option: {tok} could match --help, --engine-root, --fixture"
    reply = lambda st, act, eng=None, fix=None, use=None, err=None: {
        "status": st, "action": act, "engine_root": eng, "fixture": fix,
        "use_default_engine": use, "error": err,
    }
    if prescan_ambiguity:
        for tok in argv:
            if tok == "--":
                break
            if tok.startswith("--="):
                return reply("error", "ambiguous_option", err=ambig(tok))
    engine, fixture, idx, after_sep = default_engine_root, default_fixture, 0, False
    while idx < len(argv):
        tok = argv[idx]
        if after_sep:
            return reply("error", "unrecognized_option", err=f"unrecognized arguments: {' '.join(argv[idx:])}")
        if tok == "--":
            after_sep, idx = True, idx + 1
            continue
        if tok.startswith("--="):
            return reply("error", "ambiguous_option", err=ambig(tok))
        if tok == "-h" or (len(tok) > 2 and "--help".startswith(tok)):
            return reply("help", "help")
        if not tok.startswith("--"):
            return reply("error", "unrecognized_option", err=f"unrecognized arguments: {' '.join(argv[idx:])}")
        flag, inline = tok.split("=", 1) if "=" in tok else (tok, None)
        if len(flag) > 2 and "--engine-root".startswith(flag):
            target = "--engine-root"
        elif len(flag) > 2 and "--fixture".startswith(flag):
            target = "--fixture"
        else:
            return reply("error", "unrecognized_option", err=f"unrecognized arguments: {' '.join(argv[idx:])}")
        if inline is not None:
            val, idx = inline, idx + 1
        elif idx + 1 < len(argv) and _ordinary_option_value(argv[idx + 1]):
            val, idx = argv[idx + 1], idx + 2
        else:
            return reply("error", "missing_value", err=f"argument {target}: expected one argument")
        if target == "--engine-root":
            engine = val
        else:
            fixture = val
    return reply("ok", "run", engine, fixture, engine == default_engine_root)


def _parse_cli_policy(argv: list[str], *, default_engine_root: str = str(SCRIPTS),
                      default_fixture: str = str(DEFAULT_FIXTURE),
                      prescan_ambiguity: bool = False, native: bool = True) -> dict:
    payload = {"argv": list(argv), "default_engine_root": default_engine_root,
               "default_fixture": default_fixture, "prescan_ambiguity": bool(prescan_ambiguity)}
    return _exact_experience_policy(
        "experience-eval-cli-parse", payload,
        _parse_cli_policy_python(payload["argv"], default_engine_root, default_fixture, payload["prescan_ambiguity"]),
        native=native,
    )


def _validate_observation_policy_python(record_ids: list[str], rendered_ids: list[str]) -> dict:
    seen: set[str] = set()
    dups = sorted({item for item in rendered_ids if item in seen or seen.add(item)})
    if dups:
        return {"valid": False, "error": "engine rendered duplicate ids", "duplicate_ids": dups, "unknown_ids": []}
    known = set(record_ids)
    unknown = sorted(seen - known)
    if unknown:
        return {"valid": False, "error": "engine rendered an unknown fixture id", "duplicate_ids": [], "unknown_ids": unknown}
    return {"valid": True, "error": None, "duplicate_ids": [], "unknown_ids": []}


def _validate_observation_policy(record_ids: list[str], rendered_ids: list[str], *, native: bool = True) -> dict:
    payload = {"record_ids": list(record_ids), "rendered_ids": list(rendered_ids)}
    return _exact_experience_policy(
        "experience-eval-validate-observation", payload,
        _validate_observation_policy_python(payload["record_ids"], payload["rendered_ids"]), native=native,
    )


def _valid_input_entry(entry: object, expected_path: str | None = None) -> bool:
    if type(entry) is not dict or set(entry) != {"path", "sha256"}:
        return False
    path, sha = entry["path"], entry["sha256"]
    if type(path) is not str or type(sha) is not str or not _SHA256_RE.fullmatch(sha):
        return False
    return path == expected_path if expected_path is not None else Path(path).is_absolute()


def _validate_report_packet_policy_python(mode: str, payload: dict) -> dict:
    res = payload.get("result")
    if mode == "metrics_response":
        count = payload["expected_count"]
        if type(res) is not dict:
            return {"valid": False, "reason": "not_an_object"}
        fields = {"case_count", "retrieval_case_count", "total_payload_characters", "metrics", "cases"}
        if set(res) != fields:
            return {"valid": False, "reason": "unexpected_fields"}
        if type(res["case_count"]) is not int or res["case_count"] != count:
            return {"valid": False, "reason": "case_count_mismatch"}
        if type(res["metrics"]) is not dict:
            return {"valid": False, "reason": "invalid_metrics"}
        if type(res["cases"]) is not list or len(res["cases"]) != count or any(type(r) is not dict for r in res["cases"]):
            return {"valid": False, "reason": "invalid_cases"}
        return {"valid": True, "reason": None}
    if mode == "input_provenance":
        if type(res) is not dict:
            return {"valid": False, "reason": "not_an_object"}
        if set(res) != {"engine", "fixture"}:
            return {"valid": False, "reason": "unexpected_keys"}
        if not all(_valid_input_entry(row) for row in res.values()):
            return {"valid": False, "reason": "invalid_entry"}
        return {"valid": True, "reason": None}
    if mode == "report_packet":
        if type(res) is not dict:
            return {"valid": False, "reason": "not_an_object"}
        custom = bool(payload["custom_fixture"])
        required_ids = payload.get("expected_ids")
        if custom:
            ids = res.get("case_ids")
            if (type(ids) is not list or not ids
                    or any(type(k) is not str or not 1 <= len(k) <= 80 or not k.isprintable() for k in ids)
                    or len(set(ids)) != len(ids)):
                return {"valid": False, "reason": "invalid_case_ids"}
            if set(res) != {"text", "case_count", "evaluation_date", "case_ids"}:
                return {"valid": False, "reason": "unexpected_keys"}
            required_ids = ids
        elif set(res) != {"text", "case_count", "evaluation_date"}:
            return {"valid": False, "reason": "unexpected_keys"}
        today = payload["today"]
        if res["evaluation_date"] != today or payload["observed_today"] != today:
            return {"valid": False, "reason": "date_mismatch"}
        if type(res["case_count"]) is not int or res["case_count"] <= 0:
            return {"valid": False, "reason": "invalid_case_count"}
        if type(res["text"]) is not str or res["text"].endswith("\n"):
            return {"valid": False, "reason": "invalid_text"}
        try:
            report = json.loads(res["text"])
        except (ValueError, RecursionError):
            return {"valid": False, "reason": "invalid_json"}
        if (type(report) is not dict or report.get("synthetic") is not True
                or report.get("evaluation_date") != today
                or type(report.get("case_count")) is not int or report["case_count"] != res["case_count"]):
            return {"valid": False, "reason": "invalid_report"}
        cases = report.get("cases")
        if type(cases) is not list or len(cases) != res["case_count"] or any(
                type(r) is not dict or type(r.get("id")) is not str for r in cases):
            return {"valid": False, "reason": "invalid_cases"}
        if required_ids is not None and [r["id"] for r in cases] != list(required_ids):
            return {"valid": False, "reason": "case_order_mismatch"}
        inputs = report.get("inputs")
        if (type(inputs) is not dict or set(inputs) != {"engine", "fixture"}
                or not _valid_input_entry(inputs["fixture"], payload["expected_fixture_path"])
                or not _valid_input_entry(inputs["engine"], payload["expected_engine_path"])):
            return {"valid": False, "reason": "invalid_inputs"}
        return {"valid": True, "reason": None}
    raise ValueError(f"unsupported report packet mode: {mode}")


def _validate_report_packet_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    return _exact_experience_policy(
        "experience-eval-validate-report-packet", {"mode": mode, **payload},
        _validate_report_packet_policy_python(mode, payload), native=native,
    )


def _classify_report_policy_python(report: dict) -> dict:
    cases, metrics = report["cases"], report["metrics"]
    cat_counts: dict[str, int] = {}
    verdict_counts: dict[str, int] = {}
    limits: list[str] = []
    verdicts: list[dict[str, Any]] = []
    for row in cases:
        cat, irr, miss = row["category"], row["irrelevant_selections"], row["misses"]
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        if cat == "known_lexical_limit":
            limits.append(row["id"])
        verdict = (
            "listing_excluded" if cat == "listing" else
            "known_lexical_limit" if cat == "known_lexical_limit" else
            "exact_match" if irr == 0 and miss == 0 else
            "false_inclusion_only" if irr > 0 and miss == 0 else
            "miss_only" if irr == 0 and miss > 0 else "mixed_error"
        )
        verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
        verdicts.append({"id": row["id"], "category": cat, "verdict": verdict,
                         "has_applicability_expectation": bool(isinstance(row.get("applicability_expectation"), str)
                                                               and row["applicability_expectation"])})
    rcount = report["retrieval_case_count"]
    overall = (
        "empty_retrieval" if rcount == 0 else
        "unknown_denominators" if metrics["precision"] is None and metrics["recall"] is None else
        "perfect" if metrics["irrelevant_selections"] == 0 and metrics["misses"] == 0 else "degraded"
    )
    return {
        "overall_status": overall, "case_count": report["case_count"], "retrieval_case_count": rcount,
        "category_counts": dict(sorted(cat_counts.items())),
        "verdict_counts": dict(sorted(verdict_counts.items())),
        "limitation_case_ids": limits, "case_verdicts": verdicts,
    }


def _classify_report_policy(report: dict, *, native: bool = True) -> dict:
    payload = {"case_count": report["case_count"], "retrieval_case_count": report["retrieval_case_count"],
               "metrics": report["metrics"], "cases": report["cases"]}
    return _exact_experience_policy(
        "experience-eval-classify-report", payload, _classify_report_policy_python(payload), native=native,
    )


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


def _observe(engine, cases, project, records, *, native: bool = False):
    record_ids = [record["id"] for record in records]
    for case in cases:
        context = {"records": records, "request": case.get("request", ""),
                   "target_summary": case.get("target_summary", ""),
                   "target_paths": tuple(case.get("target_paths", []))}
        scope = case.get("scope", "task")
        ranked = engine._recall(project, scope, **context)
        lines = engine.recall_lines(project, scope, **context)
        payloads = [line[2:] for line in lines if line.startswith("- ")]
        rendered = [json.loads(payload)["id"] for payload in payloads]
        verdict = _validate_observation_policy(record_ids, rendered, native=native)
        if not verdict["valid"]:
            raise ValueError(verdict["error"])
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


def _compact_differences(reference, totals):
    cases = reference["cases"]
    # Rank IDs locally so numeric order reproduces Python's lexical ordering.
    names = sorted({name for case in cases for field in ("rendered_ids", "expected_relevant")
                    for name in case[field]})
    ranks = {name: i for i, name in enumerate(names)}

    def indices(case, field):
        return [ranks[name] for name in case[field]]

    rows = [[case["category"] == "listing", indices(case, "rendered_ids"),
             indices(case, "expected_relevant"), case["payload_characters"]] for case in cases]
    differences = [[indices(case, "false_inclusions"), indices(case, "missed_ids")] for case in cases]
    expected = {"totals": totals, "differences": differences}
    result = _exact_experience_policy("experience-eval-differences", {"rows": rows}, expected)
    if result is expected:
        return reference
    projected = [
        {**case, "false_inclusions": [names[i] for i in extras], "missed_ids": [names[i] for i in missed]}
        for case, (extras, missed) in zip(cases, result["differences"])
    ]
    return {**reference, **result["totals"], "cases": projected,
            "metrics": {**reference["metrics"], **result["totals"]["metrics"]}}


def _compact_totals(reference):
    """Retry declined observation batches without IDs, rankings or payload text."""
    cases = reference["cases"]
    if not 1 <= len(cases) <= 4096:
        return reference
    expected = {
        "retrieval_case_count": reference["retrieval_case_count"],
        "total_payload_characters": reference["total_payload_characters"],
        "metrics": {k: v for k, v in reference["metrics"].items() if k not in ("precision", "recall")},
    }
    try:
        if (any(max(case["irrelevant_selections"], case["misses"]) > 1 for case in cases)
                and sum(len(case["rendered_ids"]) + len(case["expected_relevant"]) for case in cases) <= 32768):
            return _compact_differences(reference, expected)
        rows = [[case["category"] == "listing", case["relevant_rendered"], case["rendered"],
                 case["expected"], case["payload_characters"]] for case in cases]
        result = _exact_experience_policy("experience-eval-totals", {"rows": rows}, expected)
    except (OSError, ValueError, RuntimeError):
        return reference
    # Overlay existing keys to retain Python's report order and exact ratios.
    return {**reference, **result, "metrics": {**reference["metrics"], **result["metrics"]}}


def _native_metrics(observations):
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return _python_metrics(observations)
    observations = list(observations)
    result = NativeProbe.request("--memory-probe", "experience-metrics", {"observations": observations})
    return _metrics_response(result, len(observations)) or _compact_totals(_python_metrics(observations))


def _metrics_response(result, count):
    verdict = _validate_report_packet_policy(
        "metrics_response", {"result": result, "expected_count": count}, native=False,
    )
    return result if verdict["valid"] else None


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
            metrics = compute(_observe(engine, cases, project, records, native=native))
    return {"schema_version": 1, "synthetic": True, "evaluation_date": today.isoformat(),
            "measurement": "rendered retrieval only; listing cases and applicability judgments are excluded from retrieval metrics",
            **metrics}


def _input_provenance(engine: Path, fixture: Path) -> dict:
    from support.native_probe_transport import NativeProbe

    inputs = {"engine": engine, "fixture": fixture}
    native = NativeProbe.request("--memory-probe", "experience-input-provenance",
                                 {name: str(path) for name, path in inputs.items()})
    if _validate_report_packet_policy("input_provenance", {"result": native}, native=False)["valid"]:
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
    verdict = _validate_report_packet_policy("report_packet", {
        "result": result, "today": today.isoformat(), "observed_today": date.today().isoformat(),
        "expected_fixture_path": str(path.resolve()),
        "expected_engine_path": str((SCRIPTS / "agent_project_memory.py").resolve()),
        "expected_ids": None, "custom_fixture": True,
    }, native=False)
    return result["text"] if verdict["valid"] else None


def _checked_report(result, today, path, expected_ids=None):
    verdict = _validate_report_packet_policy("report_packet", {
        "result": result, "today": today.isoformat(), "observed_today": date.today().isoformat(),
        "expected_fixture_path": str(path.resolve()),
        "expected_engine_path": str((SCRIPTS / "agent_project_memory.py").resolve()),
        "expected_ids": None if expected_ids is None else list(expected_ids),
        "custom_fixture": False,
    }, native=False)
    return result["text"] if verdict["valid"] else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-root", type=Path, default=SCRIPTS)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    args = parser.parse_args(argv)
    if argv is not None and args.engine_root != SCRIPTS:
        _parse_cli_policy(argv)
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
