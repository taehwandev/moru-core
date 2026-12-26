#!/usr/bin/env python3
"""Read-only Context Bundle compiler for pre-execution and subagent slice compilation.

owner: ContextBundleCompiler; allowed imports: standard library and NativeProbe;
forbidden imports: workflow mutators, direct subprocess execution, network;
callers/tests: CLI, tests/test_agent_context_bundle.py;
verification: python3 -m unittest tests/test_agent_context_bundle.py.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import heapq
import json
import re
import sys
from pathlib import Path
from typing import Any

MAX_MEMORY_ITEMS = 3
MAX_MEMORY_CHARS = 1200
MIN_TRUNCATED_CHARS = 40
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")
_LONG_CLI_OPTIONS = ("--help", "--project", "--route", "--required-doc", "--query", "--worker-id")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_bundle_policy(
    operation: str, payload: dict[str, Any], fallback: dict[str, Any],
) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    try:
        reply = NativeProbe.request("--completion-probe", operation, payload)
    except (OSError, ValueError, RuntimeError):
        return fallback
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_result(
    status: str, *, project: str | None = None, route: str | None = None,
    required_docs: list[str] | None = None, query: str | None = None,
    worker_id: str | None = None, exit_code: int = 0,
    error_kind: str | None = None, error_detail: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status, "project": project, "route": route,
        "required_docs": [] if required_docs is None else required_docs,
        "query": query, "worker_id": worker_id, "exit_code": exit_code,
        "error_kind": error_kind, "error_detail": error_detail,
    }


def _match_long_option(name: str) -> str | None:
    if len(name) < 3 or not name.startswith("--"):
        return None
    matches = [opt for opt in _LONG_CLI_OPTIONS if opt.startswith(name)]
    if len(matches) > 1:
        return "AMBIGUOUS"
    return matches[0] if matches else None


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any]:
    project: str | None = None
    route, query, worker_id = "small-change", "", None
    required_docs: list[str] = []
    extras: list[str] = []
    after_dd, idx = False, 0
    while idx < len(argv):
        token = argv[idx]
        idx += 1
        if after_dd or token == "--":
            after_dd = True
            extras.append(token)
            continue
        if token == "-h":
            return _cli_result("help")
        if token.startswith("-h"):
            return _cli_result("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
        opt_name, sep, inline = token.partition("=")
        matched = _match_long_option(opt_name)
        if matched == "AMBIGUOUS":
            return _cli_result("error", exit_code=2, error_kind="ambiguous_option", error_detail=opt_name)
        if matched == "--help":
            if sep:
                return _cli_result("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            return _cli_result("help")
        if matched is not None:
            if sep:
                val = inline
            elif idx < len(argv) and not (len(argv[idx]) > 1 and argv[idx].startswith("-") and not _NEG_NUM_RE.match(argv[idx])):
                val = argv[idx]
                idx += 1
            else:
                return _cli_result("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
            if matched == "--project":
                project = val
            elif matched == "--route":
                route = val
            elif matched == "--required-doc":
                required_docs.append(val)
            elif matched == "--query":
                query = val
            elif matched == "--worker-id":
                worker_id = val
        else:
            extras.append(token)
    if project is None:
        return _cli_result("error", exit_code=2, error_kind="missing_required", error_detail="--project")
    if extras:
        return _cli_result("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
    return _cli_result("ok", project=project, route=route, required_docs=required_docs, query=query, worker_id=worker_id)


def _parse_cli_args(argv: list[str]) -> dict[str, Any]:
    fallback = _parse_cli_args_python(argv)
    if not all(type(item) is str for item in argv):
        return fallback
    return _exact_bundle_policy("context-bundle-cli-parse", {"argv": list(argv)}, fallback)


def _native_read(operation: str, path: Path, **fields: Any) -> dict | None:
    if type(path) is not type(Path()):
        return None
    from support.native_probe_transport import NativeProbe

    try:
        return NativeProbe.request("--memory-probe", operation, {"path": str(path), **fields})
    except (OSError, ValueError, RuntimeError):
        return None


def _memory_reply(reply: Any, today: str) -> bool:
    if (type(reply) is not dict or set(reply) != {"items"} or type(reply["items"]) is not list
            or len(reply["items"]) > MAX_MEMORY_ITEMS):
        return False
    remaining = MAX_MEMORY_CHARS
    for item in reply["items"]:
        if type(item) is not dict or set(item) != {"id", "review_on", "source_path", "summary"}:
            return False
        summary, review = item["summary"], item["review_on"]
        if type(summary) is not str or len(summary) > remaining or not summary.strip():
            return False
        if isinstance(review, str) and len(review) >= 10 and review[:10] < today:
            return False
        remaining -= len(summary)
    return True


def _native_memory(path: Path, terms: list[str], today: str | None) -> dict | None:
    if (type(terms) is not list or any(type(term) is not str for term in terms)
            or (today is not None and type(today) is not str)):
        return None
    return _native_read("bundle-memory", path, terms=[term for term in terms if term.strip()],
                        today=today or date.today().isoformat())


def _worker_reply(reply: Any, worker_id: str | None) -> bool:
    if type(reply) is not dict or set(reply) != {"worker"}:
        return False
    worker = reply["worker"]
    if worker is None:
        return True
    sequences = ("owned_scope", "forbidden_scope", "acceptance", "verification")
    return (bool(worker_id) and type(worker) is dict and worker.get("id") == worker_id
            and set(worker) == {"id", "role", "isolation", "contract", *sequences}
            and all(type(worker[key]) is list for key in sequences))


def _bundle_terms(query, worker_slice):
    terms = [tok for tok in query.split() if len(tok) >= 2]
    if worker_slice and not terms:
        return [str(p) for p in worker_slice.get("owned_scope", [])[:4]]
    return terms


def _native_bundle(root, route, required_docs, query, worker_id):
    if (type(root) is type(Path())
            and type(route) is str and type(query) is str
            and (worker_id is None or type(worker_id) is str)
            and (required_docs is None or (type(required_docs) is list
                 and all(type(doc) is str for doc in required_docs)))):
        today = date.today().isoformat()
        reply = _native_read("bundle-compile", root, route=route, query=query,
                             worker_id=worker_id, required_docs=required_docs or [],
                             today=today, allow_deferred_memory=bool(worker_id))
        if type(reply) is dict and type(reply.get("bundle")) is dict:
            bundle = reply["bundle"]
            deferred = (set(reply) == {"bundle", "memory_deferred"} and reply["memory_deferred"] is True
                        and bool(worker_id) and type(bundle.get("worker_slice")) is dict
                        and bundle.get("project_memory") is None)
            if not deferred and set(reply) != {"bundle"}:
                return None
            limits = bundle.get("memory_limits")
            if (set(bundle) == {"schema_version", "stage", "project", "route", "required_docs",
                                "project_memory", "memory_limits", "worker_slice"}
                    and type(bundle["schema_version"]) is int and bundle["schema_version"] == 1
                    and bundle["stage"] == ("subagent_slice" if worker_id else "lead_pre_execution")
                    and bundle["project"] == str(root) and bundle["route"] == route
                    and bundle["required_docs"] == (required_docs or [])
                    and limits == {"max_items": MAX_MEMORY_ITEMS, "max_chars": MAX_MEMORY_CHARS}
                    and all(type(value) is int for value in limits.values())
                    and (deferred or _memory_reply({"items": bundle["project_memory"]}, today))
                    and _worker_reply({"worker": bundle["worker_slice"]}, worker_id)):
                if deferred:
                    terms = _bundle_terms(query, bundle["worker_slice"])
                    items = ContextBundleCompiler._local_memory(root / ".moru/project-memory.json", terms, today)
                    return {**bundle, "project_memory": items}
                return bundle
    return None


def _term_weights(query_terms: list[str]) -> dict[str, int]:
    terms = [term.lower() for term in query_terms if term.strip()]
    counts = Counter(terms)
    if len(counts) == len(terms) or len(terms) > 4096:
        return counts
    ids = {term: index for index, term in enumerate(counts)}
    reply = _exact_bundle_policy(
        "context-bundle-term-weights",
        {"ids": [ids[term] for term in terms]},
        {"weights": list(counts.values())},
    )
    return dict(zip(counts, reply["weights"]))


def _bounded_memories(scored: list[tuple[int, dict[str, Any]]]) -> list[dict[str, Any]]:
    # Only the first MAX_MEMORY_ITEMS can survive the character budget.
    indices = heapq.nlargest(MAX_MEMORY_ITEMS, range(len(scored)), key=lambda i: scored[i][0])
    if MAX_MEMORY_ITEMS < len(scored) <= 4096:
        indices = _exact_bundle_policy(
            "context-bundle-selection",
            {"scores": [score for score, _ in scored], "max_items": MAX_MEMORY_ITEMS},
            {"indices": indices},
        )["indices"]
    selected: list[dict[str, Any]] = []
    used_chars = 0
    for index in indices:
        item = scored[index][1]
        text_len = len(item["summary"])
        if used_chars + text_len > MAX_MEMORY_CHARS:
            remaining = MAX_MEMORY_CHARS - used_chars
            if remaining < 40:
                break
            item = {**item, "summary": item["summary"][: remaining - 3] + "..."}
            text_len = len(item["summary"])
        selected.append(item)
        used_chars += text_len
    return selected


def _resolve_terms_policy(query: str, worker_slice: dict[str, Any] | None) -> list[str]:
    scope = [str(p) for p in worker_slice.get("owned_scope", [])] if isinstance(worker_slice, dict) else []
    terms = [tok for tok in query.split() if len(tok) >= 2]
    if terms:
        fallback = {"terms": terms, "source": "query"}
    elif scope:
        fallback = {"terms": scope[:4], "source": "worker_scope"}
    else:
        fallback = {"terms": [], "source": "empty"}
    if type(query) is not str:
        return fallback["terms"]
    reply = _exact_bundle_policy(
        "context-bundle-terms-policy", {"query": query, "worker_scope_terms": scope}, fallback,
    )
    return list(reply["terms"])


def _bound_memories_policy(scored: list[tuple[int, dict[str, Any]]]) -> list[dict[str, Any]]:
    indexed = list(enumerate(scored))
    indexed.sort(key=lambda pair: pair[1][0], reverse=True)
    selected_rows: list[dict[str, Any]] = []
    used_chars = 0
    for idx, (_, item) in indexed:
        if len(selected_rows) >= MAX_MEMORY_ITEMS:
            break
        summary = item["summary"]
        text_len = len(summary)
        truncated = False
        if used_chars + text_len > MAX_MEMORY_CHARS:
            remaining = MAX_MEMORY_CHARS - used_chars
            if remaining < MIN_TRUNCATED_CHARS:
                break
            summary = summary[: remaining - 3] + "..."
            text_len = len(summary)
            truncated = True
        selected_rows.append({"index": idx, "summary": summary, "truncated": truncated})
        used_chars += text_len
    fallback = {"selected": selected_rows, "used_chars": used_chars}
    if all(type(score) is int and isinstance(item, dict) and type(item.get("summary")) is str for score, item in scored):
        candidates = [{"index": i, "score": score, "summary": item["summary"]} for i, (score, item) in enumerate(scored)]
        plan = _exact_bundle_policy(
            "context-bundle-budget-policy",
            {"max_items": MAX_MEMORY_ITEMS, "max_chars": MAX_MEMORY_CHARS,
             "min_truncated_chars": MIN_TRUNCATED_CHARS, "candidates": candidates},
            fallback,
        )
    else:
        plan = fallback
    return [{**scored[row["index"]][1], "summary": row["summary"]} for row in plan["selected"]]


def _validate_bundle_policy(
    bundle: Any, *, expected_project: str, expected_route: str,
    expected_required_docs: list[str], expected_worker_id: str | None, today_iso: str,
) -> dict[str, Any]:
    expected_keys = {"schema_version", "stage", "project", "route", "required_docs",
                     "project_memory", "memory_limits", "worker_slice"}
    if type(bundle) is not dict or set(bundle) != expected_keys:
        fallback = {"valid": False, "reason": "bundle_shape"}
    elif type(bundle["schema_version"]) is not int or bundle["schema_version"] != 1:
        fallback = {"valid": False, "reason": "schema_version"}
    elif bundle["stage"] != ("subagent_slice" if expected_worker_id else "lead_pre_execution"):
        fallback = {"valid": False, "reason": "stage_mismatch"}
    elif bundle["project"] != expected_project:
        fallback = {"valid": False, "reason": "project_mismatch"}
    elif bundle["route"] != expected_route:
        fallback = {"valid": False, "reason": "route_mismatch"}
    elif bundle["required_docs"] != expected_required_docs:
        fallback = {"valid": False, "reason": "required_docs_mismatch"}
    elif (type(bundle["memory_limits"]) is not dict
          or bundle["memory_limits"] != {"max_items": MAX_MEMORY_ITEMS, "max_chars": MAX_MEMORY_CHARS}
          or not all(type(v) is int for v in bundle["memory_limits"].values())):
        fallback = {"valid": False, "reason": "memory_limits"}
    elif not _memory_reply({"items": bundle["project_memory"]}, today_iso):
        fallback = {"valid": False, "reason": "memory_invalid"}
    elif not _worker_reply({"worker": bundle["worker_slice"]}, expected_worker_id):
        fallback = {"valid": False, "reason": "worker_slice_invalid"}
    else:
        fallback = {"valid": True, "reason": None}
    return _exact_bundle_policy(
        "context-bundle-validate-bundle",
        {"bundle": bundle, "expected_project": expected_project, "expected_route": expected_route,
         "expected_required_docs": expected_required_docs, "expected_worker_id": expected_worker_id,
         "today": today_iso},
        fallback,
    )


class ContextBundleCompiler:
    """Assembles a bounded, read-only JSON context bundle for lead or worker runs."""

    resolve_terms = staticmethod(_resolve_terms_policy)
    bound_memories = staticmethod(_bound_memories_policy)
    validate_bundle = staticmethod(_validate_bundle_policy)

    @staticmethod
    def _load_json(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    @classmethod
    def _select_memory(
        cls,
        project_root: Path,
        query_terms: list[str],
        *,
        memory_file: Path | None = None,
        today_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        mem_path = memory_file if memory_file is not None else (project_root / ".moru" / "project-memory.json")
        cutoff = today_iso or date.today().isoformat()
        native = _native_memory(mem_path, query_terms, cutoff) if cls is ContextBundleCompiler else None
        if _memory_reply(native, cutoff):
            return native["items"]
        return cls._local_memory(mem_path, query_terms, cutoff)

    @classmethod
    def _local_memory(cls, mem_path: Path, query_terms: list[str], cutoff: str) -> list[dict[str, Any]]:
        raw = cls._load_json(mem_path)
        records = raw.get("records") if isinstance(raw, dict) else raw
        if not isinstance(records, list):
            return []
        scored: list[tuple[int, dict[str, Any]]] = []
        weights = _term_weights(query_terms)
        for rec in records:
            if not isinstance(rec, dict) or rec.get("status") == "archived":
                continue
            review_on = rec.get("review_on")
            if isinstance(review_on, str) and len(review_on) >= 10 and review_on[:10] < cutoff:
                continue
            body = str(rec.get("summary") or rec.get("lesson") or rec.get("content") or "").strip()
            if not body:
                continue
            haystack = f"{body} {rec.get('applies_when', '')} {rec.get('source_path', '')}".lower()
            score = sum(weight for term, weight in weights.items() if term in haystack) if weights else 1
            if score == 0:
                continue
            scored.append((score, {
                "id": rec.get("id"),
                "review_on": rec.get("review_on"),
                "source_path": rec.get("source_path"),
                "summary": body,
            }))
        return _bounded_memories(scored)

    @classmethod
    def _select_worker_slice(cls, project_root: Path, worker_id: str | None) -> dict[str, Any] | None:
        if not worker_id:
            return None
        plan_path = project_root / ".moru" / "agent-delegation-plan.json"
        if cls is ContextBundleCompiler and type(worker_id) is str:
            native = _native_read("bundle-worker", plan_path, id=worker_id)
            if _worker_reply(native, worker_id):
                return native["worker"]
        plan = cls._load_json(plan_path)
        if not isinstance(plan, dict) or not isinstance(plan.get("workers"), list):
            return None
        for worker in plan["workers"]:
            if isinstance(worker, dict) and worker.get("id") == worker_id:
                return {
                    "id": worker.get("id"),
                    "role": worker.get("role"),
                    "owned_scope": list(worker.get("owned_scope") or []),
                    "forbidden_scope": list(worker.get("forbidden_scope") or []),
                    "isolation": worker.get("isolation"),
                    "contract": worker.get("contract"),
                    "acceptance": list(worker.get("acceptance") or []),
                    "verification": list(worker.get("verification") or []),
                }
        return None

    @classmethod
    def compile(
        cls, project_root: Path, *,
        route: str = "small-change", required_docs: list[str] | None = None,
        query: str = "", worker_id: str | None = None,
    ) -> dict[str, Any]:
        root = project_root.resolve()
        if cls is ContextBundleCompiler:
            native = _native_bundle(root, route, required_docs, query, worker_id)
            if native is not None:
                return native
        worker_slice = cls._select_worker_slice(root, worker_id)
        memories = cls._select_memory(root, _bundle_terms(query, worker_slice))
        return {
            "schema_version": 1,
            "stage": "subagent_slice" if worker_id else "lead_pre_execution",
            "project": str(root),
            "route": route,
            "required_docs": list(required_docs or []),
            "project_memory": memories,
            "memory_limits": {"max_items": MAX_MEMORY_ITEMS, "max_chars": MAX_MEMORY_CHARS},
            "worker_slice": worker_slice,
        }


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv)
    if parsed["status"] == "ok":
        project_path = Path(parsed["project"])
        bundle = ContextBundleCompiler.compile(
            project_path,
            route=parsed["route"],
            required_docs=parsed["required_docs"],
            query=parsed["query"],
            worker_id=parsed["worker_id"],
        )
        ContextBundleCompiler.validate_bundle(
            bundle,
            expected_project=str(project_path.resolve()),
            expected_route=parsed["route"],
            expected_required_docs=parsed["required_docs"],
            expected_worker_id=parsed["worker_id"],
            today_iso=date.today().isoformat(),
        )
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
        return 0
    parser = argparse.ArgumentParser(description="Compile a read-only Moru Context Bundle JSON")
    parser.add_argument("--project", required=True, help="Target project root")
    parser.add_argument("--route", default="small-change", help="Selected Moru route")
    parser.add_argument("--required-doc", action="append", default=[], help="Required doc path")
    parser.add_argument("--query", default="", help="Optional keywords for memory filtering")
    parser.add_argument("--worker-id", default=None, help="Optional worker id for 2nd-stage slice compilation")
    args = parser.parse_args(raw_argv)
    bundle = ContextBundleCompiler.compile(
        Path(args.project),
        route=args.route,
        required_docs=args.required_doc,
        query=args.query,
        worker_id=args.worker_id,
    )
    print(json.dumps(bundle, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
