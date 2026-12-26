#!/usr/bin/env python3
"""Optional OpenRouter Decisions source triage; no inference without --execute."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from support.provider_http import open_provider_request
from support.native_probe_transport import NativeProbe

_CONTRACT = json.loads(Path(__file__).resolve().with_name("decision_contract.json").read_text(encoding="utf-8"))
ENDPOINT = _CONTRACT["endpoint"]
MODEL, PAID_MODEL = _CONTRACT["models"]
CACHE_SCHEMA = _CONTRACT["schema"]
QUESTIONS = _CONTRACT["questions"]
MAX_REQUEST_BYTES = 24_000
_SOURCE_FIELDS = ("url", "title", "text", "published_at")


def validate_input(payload: object) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("query"), str):
        raise ValueError("Input needs a query and sources")
    if not payload["query"].strip() or not isinstance(payload.get("sources"), list):
        raise ValueError("Input needs a nonempty query and a sources array")
    messages = (
        "Each source must be an object", "Each source needs id, url, title, and text",
        "Source ids must be unique", "required must be a boolean", "published_at must be a string",
    )
    seen = set()
    checks = []
    error = None
    probe = 0 < len(payload["sources"]) <= 16_384 and NativeProbe.available()
    for source in payload["sources"]:
        obj = isinstance(source, dict)
        fields = obj and all(isinstance(source.get(k), str) and source[k].strip()
                             for k in ("id", "url", "title", "text"))
        flags = [obj, fields, fields and source["id"] not in seen,
                 obj and isinstance(source.get("required", False), bool),
                 obj and isinstance(source.get("published_at", ""), str)]
        if probe:
            checks.append(flags)
        if False in flags:
            error = messages[flags.index(False)]
            break
        seen.add(source["id"])
    if probe:
        reply = NativeProbe.request("--completion-probe", "triage-source-validation", {"checks": checks})
        error = _exact_reply(reply, {"error": error})["error"]
    if error is not None:
        raise ValueError(error)
    return payload


def probability(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value)


def _response_fields(value, *names):
    if not isinstance(value, dict):
        return None
    return {name: value.get(name) for name in names}


def _response_probe_payload(response: dict, cost) -> dict | None:
    if type(cost) is int and cost.bit_length() > 64:
        return None
    options = _source_kind_options()
    if options is None:
        return None
    answers = _response_fields(response.get("answers"), "relevant", "source_kind")
    if answers is not None:
        answers["relevant"] = _response_fields(answers["relevant"], "type", "noul")
        answers["source_kind"] = _response_fields(answers["source_kind"], "type", "choice", "probabilities")
    return {
        "response": {"model": response.get("model"), "answers": answers, "cost": cost},
        "options": options,
    }


def _source_kind_options() -> list | None:
    try:
        return list(QUESTIONS["source_kind"]["criteria"])
    except (KeyError, TypeError):
        return None


def _response_verdict(response: dict, cost) -> bool | None:
    payload = _response_probe_payload(response, cost)
    if payload is None:
        return None
    native = NativeProbe.request("--decision-cache-probe", "validate-response", payload)
    if native is not None and set(native) == {"error"} and type(native["error"]) is str:
        raise ValueError(native["error"])
    if native is not None and set(native) == {"keep_cost"} and type(native["keep_cost"]) is bool:
        return native["keep_cost"]
    return None


def validate_response(response: object) -> dict:
    if type(response) is dict and NativeProbe.available():
        usage = response.get("usage")
        cost = usage.get("cost") if isinstance(usage, dict) else None
        native = _response_verdict(response, cost)
        if native is not None:
            answers = response["answers"]
            return _normalized_response(response, answers["relevant"], answers["source_kind"],
                                        cost if native else None)
    if not isinstance(response, dict) or not isinstance(response.get("model"), str):
        raise ValueError("Invalid decision response")
    if not response["model"].strip():
        raise ValueError("Missing response model")
    answers = response.get("answers")
    if not isinstance(answers, dict):
        raise ValueError("Missing answers")
    relevant, kind = answers.get("relevant"), answers.get("source_kind")
    if not isinstance(relevant, dict) or relevant.get("type") != "noul":
        raise ValueError("Invalid relevance answer")
    if not probability(relevant.get("noul")):
        raise ValueError("Invalid relevance probability")
    options = QUESTIONS["source_kind"]["criteria"]
    if not isinstance(kind, dict) or kind.get("type") != "choice":
        raise ValueError("Invalid source classification")
    distribution = kind.get("probabilities")
    choice = kind.get("choice")
    if not isinstance(choice, str) or choice not in options or not isinstance(distribution, dict):
        raise ValueError("Invalid source classification")
    if set(distribution) != set(options) or not all(map(probability, distribution.values())):
        raise ValueError("Invalid source probabilities")
    # Five choices rounded to two decimal places can differ by up to 0.025.
    if not math.isclose(sum(distribution.values()), 1, rel_tol=0, abs_tol=0.025):
        raise ValueError("Source probabilities must sum to one")
    usage = response.get("usage", {})
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    cost = cost if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0 else None
    return _normalized_response(response, relevant, kind, cost)


def _normalized_response(response, relevant, kind, cost):
    return {
        "response_model": response["model"],
        "provider": response.get("provider") if isinstance(response.get("provider"), str) else None,
        "answers": {
            "relevant": {"type": "noul", "noul": relevant["noul"]},
            "source_kind": {
                "type": "choice", "choice": kind["choice"], "probabilities": kind["probabilities"],
            },
        },
        "reported_cost_usd": cost,
    }


def request_for(query: str, source: dict, model: str) -> dict:
    return {
        "model": model,
        "state": {"query": query, "source": {k: source[k] for k in _SOURCE_FIELDS if k in source}},
        "questions": QUESTIONS,
        "provider": {"allow_fallbacks": False},
    }


def cache_key(request: dict) -> str:
    contents = {"schema": CACHE_SCHEMA, "endpoint": ENDPOINT, "request": request}
    encoded = json.dumps(contents, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _cache_plan(payload: object, model: str, *, validate: bool = False) -> list | None:
    if not NativeProbe.available():
        return None
    if not isinstance(payload, dict):
        payload = {}
    query = payload.get("query")
    sources = payload.get("sources")
    if not validate and not sources:
        return None
    operation = "validate-prepare" if validate else "prepare"
    fields = ("id", "required", *_SOURCE_FIELDS) if validate else _SOURCE_FIELDS
    prepare = NativeProbe.request("--decision-cache-probe", operation, {
        **_plan_parameters(model), "query": query if isinstance(query, str) else None,
        "sources": _project_sources(sources, fields),
    })
    if validate and prepare is not None and set(prepare) == {"error"} and type(prepare["error"]) is str:
        raise ValueError(prepare["error"])
    if prepare is None or set(prepare) != {"rows"}:
        return None
    return _plan_rows(prepare["rows"], sources)


def _plan_parameters(model):
    return {"schema": CACHE_SCHEMA, "endpoint": ENDPOINT, "questions": QUESTIONS, "model": model}


def _read_input_native(path: Path, model: str) -> tuple[dict, list] | None:
    if not NativeProbe.available():
        return None
    prepared = NativeProbe.request("--decision-cache-probe", "read-prepare-input", {
        **_plan_parameters(model), "path": str(path.absolute()),
    })
    if prepared is None:
        return None
    if set(prepared) == {"error"} and type(prepared["error"]) is str:
        raise ValueError(prepared["error"])
    if set(prepared) != {"payload", "rows"} or type(prepared["payload"]) is not dict:
        return None
    payload = prepared["payload"]
    sources = payload.get("sources")
    rows = _plan_rows(prepared["rows"], sources)
    if (type(payload.get("query")) is not str or rows is None
            or any(type(source) is not dict or any(type(source.get(k)) is not str
                   for k in ("id", "url", "title", "text")) for source in sources)):
        return None
    return payload, rows


def _plan_rows(rows, sources):
    if type(rows) is not list or type(sources) is not list or len(rows) != len(sources):
        return None
    for row in rows:
        if type(row) is not list or len(row) != 2:
            return None
        key, size = row
        if (type(key) is not str or len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
                or type(size) is not int or size <= 0):
            return None
    return rows


def _project_sources(sources, fields):
    if not isinstance(sources, list):
        return None
    return [
        {key: source[key] if type(source[key]) in (str, bool) else None for key in fields if key in source}
        if isinstance(source, dict) else None
        for source in sources
    ]


def _cached_result(entry, keep_cost: bool) -> dict:
    result = entry["result"]
    response = {"model": result["response_model"], "provider": result.get("provider")}
    answers = result["answers"]
    validated = _normalized_response(response, answers["relevant"], answers["source_kind"],
                                     result.get("reported_cost_usd") if keep_cost else None)
    return {"evaluated_at": entry["evaluated_at"], **validated}


def _read_cache_file_native(path, key, now, ttl) -> dict | None:
    if (type(key) is not str or len(key) != 64 or path.name != f"{key}.json"
            or not NativeProbe.available()):
        return None
    options = _source_kind_options()
    if options is None:
        return None
    verdict = NativeProbe.request("--decision-cache-probe", "read-cached-file", {
        "directory": str(path.parent.absolute()), "key": key, "now": now, "ttl": ttl,
        "schema": CACHE_SCHEMA, "options": options,
    })
    if verdict is None:
        return None
    if set(verdict) == {"hit"} and verdict["hit"] is False:
        return {}
    if (set(verdict) == {"hit", "keep_cost", "content"} and verdict["hit"] is True
            and type(verdict["keep_cost"]) is bool and type(verdict["content"]) is str):
        return _cached_result(json.loads(verdict["content"]), verdict["keep_cost"])
    return None


def _read_cached_native(entry, key, now, ttl) -> dict | None:
    if type(entry) is not dict or not NativeProbe.available():
        return None
    result = entry.get("result")
    result = result if type(result) is dict else {}
    response = {"model": result.get("response_model"), "answers": result.get("answers")}
    cost = result.get("reported_cost_usd")
    payload = _response_probe_payload(response, cost)
    if payload is None:
        return None
    payload.update(entry={field: entry.get(field) for field in ("schema", "key", "evaluated_at")},
                   schema=CACHE_SCHEMA, key=key, now=now, ttl=ttl)
    verdict = NativeProbe.request("--decision-cache-probe", "validate-cached", payload)
    if verdict is None:
        return None
    if set(verdict) == {"hit"} and verdict["hit"] is False:
        return {}
    if set(verdict) == {"hit", "keep_cost"} and verdict["hit"] is True and type(verdict["keep_cost"]) is bool:
        return _cached_result(entry, verdict["keep_cost"])
    return None


def read_cached(path: Path, key: str, now: float, ttl: float) -> dict | None:
    try:
        cached = _read_cache_file_native(path, key, now, ttl)
        if cached is not None:
            return cached or None
        entry = json.loads(path.read_text(encoding="utf-8"))
        cached = _read_cached_native(entry, key, now, ttl)
        if cached is not None:
            return cached or None
        if entry["schema"] != CACHE_SCHEMA or entry["key"] != key:
            return None
        created = entry["evaluated_at"]
        if type(created) not in (int, float) or not 0 <= now - created < ttl:
            return None
        result = entry["result"]
        validated = validate_response({
            **result, "model": result["response_model"],
            "usage": {"cost": result.get("reported_cost_usd")},
        })
        return {"evaluated_at": created, **validated}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache_file_native(path: Path, key: str, entry: dict) -> bool:
    if (type(key) is not str or len(key) != 64 or path.name != f"{key}.json"
            or not NativeProbe.available()):
        return False
    capability = NativeProbe.request("--decision-cache-probe", "cache-write-support", {})
    if not capability or capability.get("supported") is not True:
        return False
    try:
        content = json.dumps(entry, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return False
    create = capability.get("create_directory") is True
    if not create:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    verdict = NativeProbe.request("--decision-cache-probe", "write-cached-file", {
        "directory": str(path.parent.absolute()), "key": key, "content": content,
        "create_directory": create,
    })
    if verdict is None:
        return False
    if set(verdict) != {"written"} or verdict["written"] is not True:
        raise OSError("native decision cache write failed")
    return True


def save_cached(path: Path, key: str, result: dict) -> None:
    entry = {"schema": CACHE_SCHEMA, "key": key, "evaluated_at": result["evaluated_at"]}
    entry["result"] = {k: v for k, v in result.items() if k != "evaluated_at"}
    if _write_cache_file_native(path, key, entry):
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".decision-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(entry, stream, ensure_ascii=False, allow_nan=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _ordinary_request_value(value, depth: int = 0) -> bool:
    if type(value) in (str, bool):
        return True
    return depth < 8 and type(value) is dict and all(
        type(key) is str and _ordinary_request_value(item, depth + 1)
        for key, item in value.items()
    )


def _request_body(request: dict) -> bytes:
    if NativeProbe.available() and type(request) is dict and _ordinary_request_value(request):
        encoded = NativeProbe.request("--decision-cache-probe", "encode-request", {"request": request})
        if encoded is not None and set(encoded) == {"text"} and type(encoded["text"]) is str:
            return encoded["text"].encode("utf-8")
    return json.dumps(request, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def send_request(request: dict, api_key: str) -> dict:
    body = _request_body(request)
    call = urllib.request.Request(ENDPOINT, data=body, headers={
        "Authorization": "Bearer " + api_key, "Content-Type": "application/json",
    })
    with open_provider_request(call, timeout=30) as response:
        return json.load(response)


KEY_NAME = "OPENROUTER_API_KEY"
# User-level first so every checkout, worktree and target repository shares one key.
KEY_FILES = (Path.home() / ".moru" / "research.env", Path(".moru") / "research.env")


def openrouter_api_key(files: tuple[Path, ...] | None = None) -> str:
    """The key from the environment, else from the first env file that sets it; never printed."""

    key = os.environ.get(KEY_NAME, "").strip()
    if key:
        return key
    for path in KEY_FILES if files is None else files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            name, separator, value = line.strip().removeprefix("export ").partition("=")
            value = value.strip().strip("'\"")
            if separator and name.strip() == KEY_NAME and value:
                return value
    return ""


def _relevance(item):
    return item.get("answers", {}).get("relevant", {}).get("noul", 0)


def _decision_summary(results):
    if 0 < len(results) <= 16_384 and NativeProbe.available():
        rows = [[item["required"], item["status"] == "unscored", _relevance(item)] for item in results]
        if all(type(required) is bool and probability(score) for required, _, score in rows):
            report = NativeProbe.request("--completion-probe", "triage-source-ranking", {"rows": rows})
            unscored = sum(missing for _, missing, _ in rows)
            if (type(report) is dict and set(report) == {"order", "unscored"}
                    and type(report["unscored"]) is int and report["unscored"] == unscored
                    and _exact_rank_order(report["order"], rows)):
                order = report["order"]
                return [results[index]["id"] for index in order], unscored
    ranked = sorted(results, key=lambda item: (
        not (item["required"] or item["status"] == "unscored"), -_relevance(item),
    ))
    return [item["id"] for item in ranked], sum(item["status"] == "unscored" for item in results)


def _exact_rank_order(order, rows):
    # A strict total order including the input index rules out duplicates.
    # At full length this proves the exact stable permutation in one pass.
    if type(order) is not list or len(order) != len(rows):
        return False
    previous = None
    for index in order:
        if type(index) is not int or not 0 <= index < len(rows):
            return False
        required, missing, score = rows[index]
        key = (not (required or missing), -score, index)
        if previous is not None and previous >= key:
            return False
        previous = key
    return True


def _read_only_report_text(payload, options, plan, now) -> str | None:
    if options.execute or plan is None or not NativeProbe.available():
        return None
    kinds = _source_kind_options()
    if kinds is None:
        return None
    prepared = NativeProbe.request("--decision-cache-probe", "read-only-report", {
        "model": options.model, "refresh": options.refresh,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
        "sources": [(row["id"], row["url"], row.get("required", False), key)
                    for row, (key, _) in zip(payload["sources"], plan, strict=True)],
        "cache": {"directory": str(options.cache_dir.absolute()), "schema": CACHE_SCHEMA,
                  "now": now, "ttl": options.ttl_hours * 3600, "options": kinds},
    })
    if prepared is not None and set(prepared) == {"text"} and type(prepared["text"]) is str:
        return prepared["text"]
    return None


def _exact_reply(reply: object, expected: dict) -> dict:
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[k]) is type(expected[k]) for k in expected)
    ):
        return reply
    return expected


def _validate_cli_options(options: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    allowed = [MODEL, PAID_MODEL]
    ttl_ok = math.isfinite(options.ttl_hours) and options.ttl_hours > 0 and math.isfinite(options.ttl_hours * 3600)
    ref_valid = options.model in allowed and options.max_calls >= 0 and ttl_ok
    bounds_err = "max-calls must be nonnegative and ttl-hours must be positive and finite"
    ref_err = None if ref_valid else ("invalid model" if options.model not in allowed else bounds_err)
    reply = NativeProbe.request("--completion-probe", "triage-cli-policy", {
        "model": options.model, "allowed_models": allowed, "max_calls": options.max_calls,
        "ttl_hours": options.ttl_hours if math.isfinite(options.ttl_hours) else None,
        "execute": bool(options.execute), "refresh": bool(options.refresh),
    })
    expected = (
        {"valid": True, "mode": "execute" if options.execute else "cache_only",
         "paid_model": options.model != allowed[0], "ttl_seconds": float(options.ttl_hours * 3600),
         "refresh": bool(options.refresh)}
        if ref_valid else {"valid": False, "error": ref_err}
    )
    verdict = _exact_reply(reply, expected)
    if not verdict["valid"]:
        parser.error(verdict["error"])


def _item_gate_decision(
    has_cached: bool, execute: bool, has_api_key: bool, can_call: bool,
    calls: int, max_calls: int, request_bytes: int | None,
) -> tuple[str, str | None]:
    if has_cached:
        expected = {"action": "cached", "reason": None, "increment_hits": True, "increment_calls": False}
    elif not can_call or calls >= max_calls:
        reason = "cache_miss" if not execute else (
            "missing_key" if not has_api_key else ("call_limit" if calls >= max_calls else "provider_unavailable")
        )
        expected = {"action": "unscored", "reason": reason, "increment_hits": False, "increment_calls": False}
    elif request_bytes is not None and request_bytes > MAX_REQUEST_BYTES:
        expected = {"action": "unscored", "reason": "request_too_large", "increment_hits": False, "increment_calls": False}
    else:
        expected = {"action": "call_provider", "reason": None, "increment_hits": False, "increment_calls": True}
    reply = NativeProbe.request("--completion-probe", "triage-item-gate", {
        "has_cached": has_cached, "execute": execute, "has_api_key": has_api_key, "can_call": can_call,
        "calls": calls, "max_calls": max_calls, "request_bytes": request_bytes, "max_request_bytes": MAX_REQUEST_BYTES,
    })
    verdict = _exact_reply(reply, expected)
    return verdict["action"], verdict["reason"]


def _classify_provider_error(kind: str, http_status: int | None = None) -> tuple[str | None, bool, str | None, bool]:
    keep = http_status in (400, 413) if kind == "http_error" else kind == "invalid_response"
    expected = {
        "http_error": {"status": "unscored", "reason": "source_rejected" if keep else "provider_failed",
                       "keep_can_call": keep, "warning": None, "record_http_status": True},
        "network_error": {"status": "unscored", "reason": "provider_failed", "keep_can_call": False, "warning": None, "record_http_status": False},
        "invalid_response": {"status": "unscored", "reason": "invalid_response", "keep_can_call": True, "warning": None, "record_http_status": False},
        "cache_write_failed": {"status": "scored", "reason": None, "keep_can_call": False, "warning": "cache_write_failed", "record_http_status": False},
    }[kind]
    reply = NativeProbe.request("--completion-probe", "triage-error-classify", {
        "kind": kind, "http_status": http_status if kind == "http_error" else None,
    })
    verdict = _exact_reply(reply, expected)
    return verdict["reason"], verdict["keep_can_call"], verdict["warning"], verdict["record_http_status"]


def _assemble_report(
    model: str, calls: int, hits: int, known_costs: int, cost: float,
    warnings: list[str], results: list[dict], ranked_ids: list[str], unscored: int,
) -> dict:
    expected = {
        "model": model, "network_calls": calls, "cache_hits": hits, "unscored": unscored,
        "new_reported_cost_usd": float(cost) if known_costs else None,
        "cost_complete": known_costs == calls, "warnings": warnings, "ranked_ids": ranked_ids,
    }
    if len(results) <= 16_384 and len(warnings) <= 16_384 and math.isfinite(cost) and cost >= 0:
        reply = NativeProbe.request("--completion-probe", "triage-report-assemble", {
            "model": model, "network_calls": calls, "cache_hits": hits, "known_costs": known_costs,
            "cost_total": float(cost), "warnings": warnings,
            "rows": [[r["id"], bool(r["required"]), r["status"] == "unscored", float(_relevance(r))] for r in results],
        })
        expected = _exact_reply(reply, expected)
    return {
        "model": expected["model"], "network_calls": expected["network_calls"], "cache_hits": expected["cache_hits"],
        "unscored": expected["unscored"], "new_reported_cost_usd": expected["new_reported_cost_usd"],
        "cost_complete": expected["cost_complete"], "warnings": expected["warnings"],
        "results": results, "ranked_ids": expected["ranked_ids"],
    }


def evaluate(payload: dict, options: argparse.Namespace, *, plan: list | None = None,
             now: float | None = None) -> dict:
    if now is None:
        now = time.time()
    api_key = openrouter_api_key() if options.execute else ""
    results, evaluated, warnings = [], {}, []
    calls, hits, cost, known_costs = 0, 0, 0.0, 0
    can_call = options.execute and bool(api_key)
    if plan is None:
        plan = _cache_plan(payload, options.model)
    for index, source in enumerate(payload["sources"]):
        request = None
        if plan is None:
            request = request_for(payload["query"], source, options.model)
            key = cache_key(request)
            size = None
        else:
            key, size = plan[index]
        path = options.cache_dir / (key + ".json")
        result = evaluated.get(key)
        if result is None and not options.refresh:
            result = read_cached(path, key, now, options.ttl_hours * 3600)
        item = {"id": source["id"], "url": source["url"], "required": source.get("required", False)}
        request_bytes = None
        if result is None and can_call and calls < options.max_calls:
            request_bytes = (
                size if size is not None else len(
                    json.dumps(request, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
                )
            )
        action, reason = _item_gate_decision(
            result is not None, bool(options.execute), bool(api_key), can_call,
            calls, options.max_calls, request_bytes,
        )
        if action == "cached":
            item.update(status="cached", **result)
            hits += 1
        elif action == "unscored":
            item.update(status="unscored", reason=reason)
        else:
            if request is None:
                request = request_for(payload["query"], source, options.model)
            calls += 1
            try:
                result = validate_response(send_request(request, api_key))
                result["evaluated_at"] = time.time()
                evaluated[key] = result
                item.update(status="scored", **result)
                if result["reported_cost_usd"] is not None:
                    cost += result["reported_cost_usd"]
                    known_costs += 1
                try:
                    save_cached(path, key, result)
                except OSError:
                    _, can_call, warning, _ = _classify_provider_error("cache_write_failed")
                    if warning:
                        warnings.append(warning)
            except urllib.error.HTTPError as error:
                err_reason, can_call, _, record_http = _classify_provider_error("http_error", error.code)
                item.update(status="unscored", reason=err_reason,
                            **({"http_status": error.code} if record_http else {}))
            except (urllib.error.URLError, OSError):
                err_reason, can_call, _, _ = _classify_provider_error("network_error")
                item.update(status="unscored", reason=err_reason)
            except ValueError:
                err_reason, _, _, _ = _classify_provider_error("invalid_response")
                item.update(status="unscored", reason=err_reason)
        results.append(item)
    ranked_ids, unscored = _decision_summary(results)
    return _assemble_report(
        options.model, calls, hits, known_costs, cost, warnings, results, ranked_ids, unscored,
    )


def _read_only_cli_text(argv):
    prepared = NativeProbe.request("--decision-cache-probe", "read-only-cli", {
        **_plan_parameters(MODEL), "models": [MODEL, PAID_MODEL], "argv": argv,
        "digit_limit": getattr(sys, "get_int_max_str_digits", lambda: 0)(),
    })
    if prepared is not None and set(prepared) == {"text"} and type(prepared["text"]) is str:
        return prepared["text"]
    return None


def _compatibility_cli_text(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, default=Path(".moru/research-cache/ms"))
    parser.add_argument("--execute", action="store_true", help="Send query and source URL/title/text/date to OpenRouter; review input for private data first")
    parser.add_argument("--model", choices=(MODEL, PAID_MODEL), default=MODEL,
                        help="Decisions model; the default is free, the Microsoft option is paid")
    parser.add_argument("--max-calls", type=int, default=10)
    parser.add_argument("--ttl-hours", type=float, default=24)
    parser.add_argument("--refresh", action="store_true", help="Ignore persisted decisions")
    options = parser.parse_args(argv)
    _validate_cli_options(options, parser)
    prepared = _read_input_native(options.input, options.model)
    if prepared is None:
        payload = json.loads(options.input.read_text(encoding="utf-8"))
        plan = _cache_plan(payload, options.model, validate=True)
        if plan is None:
            payload = validate_input(payload)
    else:
        payload, plan = prepared
    now = time.time()
    text = _read_only_report_text(payload, options, plan, now)
    if text is not None:
        return text
    report = evaluate(payload, options, plan=plan, now=now)
    return json.dumps(report, ensure_ascii=False, allow_nan=False)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        text = _read_only_cli_text(argv)
        if text is None:
            text = _compatibility_cli_text(argv)
        print(text)
    except (OSError, ValueError):
        print("Invalid or unreadable research input", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
