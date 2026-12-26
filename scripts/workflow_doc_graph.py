"""Public document graph expansion API for workflow routing and search."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from support.native_probe_transport import NativeProbe
from workflow_common import ROOT, unique
from workflow_doc_graph_build import build_doc_graph, clear_doc_graph_cache, graph_summary
from workflow_doc_graph_refs import (
    PROMOTING_RELATIONS,
    VERIFICATION_RELATION,
    frontmatter_required_doc_refs,
    normalize_doc_seed,
)


def expand_doc_paths(
    root: Path,
    seed_docs: Iterable[str],
    *,
    max_depth: int = 1,
    max_docs: int = 24,
    relation_prefixes: tuple[str, ...] | None = None,
) -> list[str]:
    """Return seed docs followed by graph-related docs."""
    seeds = _seed_docs(root, seed_docs)
    matches = expand_doc_matches(
        root,
        seeds,
        max_depth=max_depth,
        max_docs=max_docs,
        relation_prefixes=relation_prefixes,
    )
    return unique([*seeds, *(str(match["path"]) for match in matches)])


def expand_doc_matches(
    root: Path,
    seed_docs: Iterable[str],
    *,
    max_depth: int = 1,
    max_docs: int = 24,
    relation_prefixes: tuple[str, ...] | None = None,
) -> list[dict[str, object]]:
    """Return graph expansion matches for seed docs."""
    graph = build_doc_graph(root)
    seeds = _seed_docs(root, seed_docs)
    seen = set(seeds)
    queue: list[tuple[str, int]] = [(seed, 0) for seed in seeds]
    matches: list[dict[str, object]] = []

    while queue and len(matches) < max_docs:
        source, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        for edge in _ordered_edges(graph.get(source, [])):
            relation = str(edge["relation"])
            if relation_prefixes and not relation.startswith(relation_prefixes):
                continue
            target = str(edge["target"])
            if target in seen:
                continue
            seen.add(target)
            matches.append(
                {
                    "path": target,
                    "source": source,
                    "depth": depth + 1,
                    "relation": relation,
                    "reason": str(edge.get("reason") or ""),
                    "weight": int(edge.get("weight") or 0),
                }
            )
            queue.append((target, depth + 1))
            if len(matches) >= max_docs:
                break
    return matches


def graph_required_docs(matches: Iterable[dict[str, object]]) -> list[str]:
    """Return docs connected by relations that promote them to required reading."""
    promoting = (*PROMOTING_RELATIONS, VERIFICATION_RELATION)
    if type(matches) is list and 0 < len(matches) <= 4096 and all(
        type(match) is dict
        and type(match.get("relation")) is str
        and type(match.get("path")) is str
        for match in matches
    ):
        flags = [match["relation"].startswith(promoting) for match in matches]
        reply = NativeProbe.request("--workflow-query-probe", "doc-graph-required-rows", {
            "promoting": flags,
        })
        if reply is not None and set(reply) == {"rows"}:
            rows = reply["rows"]
            if (
                type(rows) is list
                and all(type(row) is int and 0 <= row < len(matches) for row in rows)
                and all(left < right for left, right in zip(rows, rows[1:]))
            ):
                return unique(matches[row]["path"] for row in rows)
    return unique(
        str(match["path"])
        for match in matches
        if str(match.get("relation") or "").startswith(promoting)
    )


def expand_required_doc_matches(
    root: Path,
    seed_docs: Iterable[str],
    *,
    max_depth: int = 4,
    max_docs: int = 24,
    include_verification: bool = False,
) -> list[dict[str, object]]:
    """Follow promoting frontmatter relations from selected sources.

    `requires` and `refines` are always followed; `verified_by` only when
    ``include_verification`` is set, which routes do for review work. Unlike
    ``expand_doc_matches``, this reads only selected documents and their
    declared dependencies. It does not build or traverse the corpus graph.
    """

    seeds = _seed_docs(root, seed_docs)
    native = _required_walk(root, seeds, max_depth, max_docs, include_verification)
    if native is not None:
        return native
    seen = set(seeds)
    queue: list[tuple[str, int]] = [(seed, 0) for seed in seeds]
    matches: list[dict[str, object]] = []
    while queue and len(matches) < max_docs:
        source, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        try:
            text = (root / source).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for relation, target in frontmatter_required_doc_refs(
            root, source, text, include_verification=include_verification
        ):
            if target in seen:
                continue
            seen.add(target)
            matches.append(
                {
                    "path": target,
                    "source": source,
                    "depth": depth + 1,
                    "relation": relation,
                    "reason": _PROMOTION_REASONS[relation],
                    "weight": 80,
                }
            )
            queue.append((target, depth + 1))
            if len(matches) >= max_docs:
                break
    return matches


_PROMOTION_REASONS = {
    "frontmatter:requires": "Explicit required-document frontmatter",
    "frontmatter:refines": "Refined parent node frontmatter",
    VERIFICATION_RELATION: "Verification node frontmatter for review work",
}


def _required_walk(
    root: Path, seeds: list[str], max_depth: int, max_docs: int, include_verification: bool,
) -> list[dict[str, object]] | None:
    """A source index refers to a seed or an earlier result in BFS order."""
    if not (
        0 < len(seeds) <= 128 and root.is_absolute()
        and type(max_depth) is int and 0 < max_depth <= 16
        and type(max_docs) is int and 0 < max_docs <= 128
        and type(include_verification) is bool
        and all(_relative_markdown(seed) for seed in seeds)
    ):
        return None
    reply = NativeProbe.request("--workflow-query-probe", "doc-graph-required-walk", {
        "root": str(root), "seeds": seeds, "max_depth": max_depth,
        "max_docs": max_docs, "include_verification": include_verification,
    })
    rows = reply.get("rows") if type(reply) is dict and set(reply) == {"rows"} else None
    if type(rows) is not list or len(rows) > max_docs:
        return None
    sources = [(seed, 0) for seed in seeds]
    seen = set(seeds)
    matches = []
    previous = 0
    try:
        resolved = root.resolve()
        for row in rows:
            if type(row) is not list or len(row) != 3:
                return None
            index, relation, target = row
            if (
                type(index) is not int or not previous <= index < len(sources)
                or type(relation) is not str or relation not in _PROMOTION_REASONS
                or (relation == VERIFICATION_RELATION and not include_verification)
                or not _relative_markdown(target) or target in seen
            ):
                return None
            source, depth = sources[index]
            path = resolved / target
            if depth >= max_depth or path.resolve(strict=True) != path or not path.is_file():
                return None
            previous = index
            seen.add(target)
            sources.append((target, depth + 1))
            matches.append({
                "path": target, "source": source, "depth": depth + 1,
                "relation": relation, "reason": _PROMOTION_REASONS[relation], "weight": 80,
            })
    except (OSError, RuntimeError, ValueError):
        return None
    return matches


def _relative_markdown(name: object) -> bool:
    return (
        type(name) is str and "\0" not in name and Path(name).suffix == ".md"
        and not any(part in ("", ".", "..") for part in name.split("/"))
    )


def _seed_docs(root: Path, seed_docs: Iterable[str]) -> list[str]:
    seeds: list[str] = []
    for doc in seed_docs:
        seed = normalize_doc_seed(root, doc)
        if seed:
            seeds.append(seed)
    return unique(seeds)


def _ordered_edges(edges):
    if not 2 <= len(edges) <= 2048:
        return sorted(edges, key=_edge_sort_key)
    keys = [_edge_sort_key(edge) for edge in edges]
    if all(a <= b for a, b in zip(keys, keys[1:])):
        return edges
    rows = [[-weight, relation, target] for weight, relation, target in keys]
    if all(-(1 << 63) <= weight < (1 << 63) and len(relation) <= 1024 and len(target) <= 4096
           for weight, relation, target in rows):
        reply = NativeProbe.request("--completion-probe", "workflow-doc-edge-order", {"edges": rows})
        if type(reply) is dict and set(reply) == {"order"}:
            order = reply["order"]
            if _valid_edge_order(keys, order):
                return [edges[i] for i in order]
    return sorted(edges, key=_edge_sort_key)


def _valid_edge_order(keys, order):
    if type(order) is not list or len(order) != len(keys):
        return False
    # Strictly increasing (key, original index) proves a stable permutation.
    previous = None
    for index in order:
        if type(index) is not int or not 0 <= index < len(keys):
            return False
        current = (keys[index], index)
        if previous is not None and current <= previous:
            return False
        previous = current
    return True


def _edge_sort_key(edge: dict[str, object]) -> tuple[int, str, str]:
    return (-int(edge.get("weight") or 0), str(edge.get("relation") or ""), str(edge.get("target") or ""))


__all__ = [
    "ROOT",
    "build_doc_graph",
    "clear_doc_graph_cache",
    "expand_doc_matches",
    "expand_doc_paths",
    "expand_required_doc_matches",
    "graph_required_docs",
    "graph_summary",
]
