#!/usr/bin/env python3
"""Read-only Context Bundle compiler for pre-execution and subagent slice compilation.

owner: ContextBundleCompiler; allowed imports: Python stdlib only;
forbidden imports: workflow mutators, subprocess execution, network;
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
        raw = cls._load_json(mem_path)
        records = raw.get("records") if isinstance(raw, dict) else raw
        if not isinstance(records, list):
            return []
        cutoff = today_iso or date.today().isoformat()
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

    @classmethod
    def _select_worker_slice(cls, project_root: Path, worker_id: str | None) -> dict[str, Any] | None:
        if not worker_id:
            return None
        plan_path = project_root / ".moru" / "agent-delegation-plan.json"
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
        cls,
        project_root: Path,
        *,
        route: str = "small-change",
        required_docs: list[str] | None = None,
        query: str = "",
        worker_id: str | None = None,
    ) -> dict[str, Any]:
        root = project_root.resolve()
        terms = [tok for tok in query.split() if len(tok) >= 2]
        worker_slice = cls._select_worker_slice(root, worker_id)
        if worker_slice and not terms:
            terms = [str(p) for p in worker_slice.get("owned_scope", [])[:4]]
        memories = cls._select_memory(root, terms)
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
