#!/usr/bin/env python3
"""Read-only Context Bundle compiler for pre-execution and subagent slice compilation.

owner: ContextBundleCompiler; allowed imports: standard library and NativeProbe;
forbidden imports: workflow mutators, direct subprocess execution, network;
callers/tests: CLI, tests/test_agent_context_bundle.py;
verification: python3 -m unittest tests/test_agent_context_bundle.py.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import sys
from pathlib import Path
from typing import Any

MAX_MEMORY_ITEMS = 3
MAX_MEMORY_CHARS = 1200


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


def _bounded_memories(scored: list[tuple[int, dict[str, Any]]]) -> list[dict[str, Any]]:
    scored.sort(key=lambda item: item[0], reverse=True)
    selected: list[dict[str, Any]] = []
    used_chars = 0
    for _, item in scored:
        if len(selected) >= MAX_MEMORY_ITEMS:
            break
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


class ContextBundleCompiler:
    """Assembles a bounded, read-only JSON context bundle for lead or worker runs."""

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
        lowered_terms = [t.lower() for t in query_terms if t.strip()]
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
            score = sum(1 for term in lowered_terms if term in haystack) if lowered_terms else 1
            if lowered_terms and score == 0:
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
    parser = argparse.ArgumentParser(description="Compile a read-only Moru Context Bundle JSON")
    parser.add_argument("--project", required=True, help="Target project root")
    parser.add_argument("--route", default="small-change", help="Selected Moru route")
    parser.add_argument("--required-doc", action="append", default=[], help="Required doc path")
    parser.add_argument("--query", default="", help="Optional keywords for memory filtering")
    parser.add_argument("--worker-id", default=None, help="Optional worker id for 2nd-stage slice compilation")
    args = parser.parse_args(argv)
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
