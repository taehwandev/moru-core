"""Natural-language document search for workflow.py.

Pinned Wikimap provides deterministic section retrieval for unresolved lookup.
Moru Core keeps policy facets on top so explicit workflow rules remain
stronger than lexical ranking. General document-graph neighbours are not search
results; routing follows only explicit dependencies of already selected docs.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import chain, groupby, islice, repeat
from pathlib import Path
from typing import Dict, List, Sequence

from support.native_probe_transport import NativeProbe
from support.project_tree import PRUNED_DIRECTORIES, git_ignored, iter_project_files
from support.stage_timing import stage
from workflow_catalog import CONCERNS
from workflow_request import infer_concerns_from_request
from workflow_search_facets import facet_boosts, facet_docs, query_groups
from workflow_wikimap import WIKIMAP_VERSION, search_wikimap


RAW_TERM_WEIGHT = 2
EXPANDED_TERM_WEIGHT = 1
POLICY_FACET_BASE_SCORE = 1_000
WIKIMAP_RANK_BASE_SCORE = 500
_CONCERN_RANK_BASE = 80
_CONCERN_RANK_STEP = 5
_OFFLINE_BATCH_CHARS = 256 * 1024
_OFFLINE_EXTRACT_CHARS = 32 * 1024
_OFFLINE_BODY_CHARS = 2000
_OFFLINE_READ_DOCS = 16
_SEARCH_PRUNED_DIRECTORIES = frozenset({
    *PRUNED_DIRECTORIES,
    ".wikimap",
    "scripts/third_party",
})


@dataclass(frozen=True)
class SearchOutcome:
    """Document results plus the backend state used to produce them."""

    results: List[Dict[str, object]]
    backend: str
    backend_version: str = ""
    fallback_reason: str = ""
    weak: bool = False
    partial: bool = False
    fused: bool = False


def _parse_index_descriptions(root: Path) -> Dict[str, str]:
    """Return path → one-line description extracted from index.md."""
    index_path = root / "index.md"
    try:
        stat = index_path.stat()
    except OSError:
        return {}
    return dict(_cached_index_descriptions(str(index_path.resolve()), stat.st_size, stat.st_mtime_ns))


@lru_cache(maxsize=8)
def _cached_index_descriptions(index_key: str, _size: int, _mtime_ns: int) -> Dict[str, str]:
    text = Path(index_key).read_text(encoding="utf-8", errors="ignore")
    native = NativeProbe.request("--workflow-query-probe", "index-descriptions", {"text": text})
    if native is not None and set(native) == {"descriptions"}:
        descriptions = native["descriptions"]
        if type(descriptions) is dict and all(type(value) is str for value in descriptions.values()):
            return descriptions

    # Join indented continuation lines onto the preceding bullet line.
    joined: List[str] = []
    for line in text.split("\n"):
        if joined and not line.startswith("-") and line.startswith("  ") and line.strip():
            joined[-1] = joined[-1].rstrip() + " " + line.strip()
        else:
            joined.append(line)

    path_re = re.compile(r"`([^`]+\.md)`")
    descriptions: Dict[str, str] = {}
    for line in joined:
        stripped = line.strip()
        if not stripped.startswith("-"):
            continue
        paths = path_re.findall(stripped)
        if not paths:
            continue
        # Description = bullet content with all backtick-quoted items removed.
        desc = path_re.sub("", stripped.lstrip("-").strip()).strip().rstrip(":,").strip()
        for p in paths:
            descriptions.setdefault(p, desc)
    return descriptions


def search_docs(root: Path, query: str, max_results: int = 8) -> List[Dict[str, object]]:
    """Return docs ranked by natural-language relevance to *query*."""
    return search_docs_outcome(root, query, max_results=max_results).results


def search_docs_outcome(root: Path, query: str, max_results: int = 8) -> SearchOutcome:
    """Return ranked docs and the concrete retrieval backend state."""

    with stage("doc_search"):
        return _search_docs_outcome(root, query, max_results)


def _search_docs_outcome(root: Path, query: str, max_results: int = 8) -> SearchOutcome:
    raw_terms, expanded_terms, matched_facets, facets = query_groups(query)
    concern_docs = []
    for concern in infer_concerns_from_request(query):
        if concern not in matched_facets:
            matched_facets.append(concern)
        for part in concern.replace("-", " ").split():
            if part and part not in raw_terms and part not in expanded_terms:
                expanded_terms.append(part)
        concern_docs.append(CONCERNS.get(concern, ()))
    has_boosts = any(concern_docs) or any(paths for _, paths in facets)

    if not raw_terms and not expanded_terms and not has_boosts:
        return SearchOutcome(
            results=[],
            backend="wikimap",
            backend_version=WIKIMAP_VERSION,
        )

    queries = [query]
    if expanded_terms:
        queries.append(" ".join(expanded_terms))
    wikimap = search_wikimap(root, queries, max_results * 2)
    if wikimap.available:
        results = _wikimap_results(
            root,
            wikimap.results,
            matched_facets,
            _merge_concern_boosts(facets, concern_docs),
            max_results,
        )
        return SearchOutcome(
            results=results,
            backend="wikimap",
            backend_version=WIKIMAP_VERSION,
            weak=wikimap.weak,
            partial=wikimap.partial,
            fused=wikimap.fused,
        )

    weighting = (facets, concern_docs) if has_boosts and NativeProbe.available() else None
    results = _legacy_search_docs(
        root,
        raw_terms,
        expanded_terms,
        matched_facets,
        {} if weighting else _merge_concern_boosts(facets, concern_docs),
        max_results,
        weighting=weighting,
    )
    for item in results:
        item["search_backend"] = "legacy"
    return SearchOutcome(
        results=results,
        backend="legacy",
        fallback_reason=wikimap.error,
    )


def _boost_plan(facets, concerns):
    # Each facet is a set. Repeated paths in a concern still occupy a rank.
    slots: dict[str, int] = {}
    weighted = [(weight, [slots.setdefault(path, len(slots)) for path in paths]) for weight, paths in facets]
    groups = [[slots.setdefault(path, len(slots)) for path in paths] for paths in concerns]
    return slots, {
        **({"facets": weighted} if weighted else {"bases": [0] * len(slots)}),
        "groups": groups,
        "rank_base": _CONCERN_RANK_BASE, "rank_step": _CONCERN_RANK_STEP,
    }


def _merge_concern_boosts(
    facets: Sequence[tuple[int, set[str]]], concerns: Sequence[Sequence[str]],
) -> dict[str, int]:
    if any(concerns):
        slots, plan = _boost_plan(facets, concerns)
        reply = NativeProbe.request("--workflow-query-probe", "merge-concern-boosts", plan)
        scores = reply["scores"] if reply is not None and set(reply) == {"scores"} else None
        if type(scores) is list and len(scores) == len(slots) and all(type(score) is int for score in scores):
            return dict(zip(slots, scores))
    return _local_boosts(facets, concerns)


def _local_boosts(facets, concerns):
    boosts = facet_boosts(facets)
    for paths in concerns:
        for rank, path in enumerate(paths):
            boosts[path] = max(boosts.get(path, 0), _CONCERN_RANK_BASE - rank * _CONCERN_RANK_STEP)
    return boosts


def _is_excluded_search_doc(rel: str) -> bool:
    if not rel or rel.startswith("scripts/"):
        return True
    parts = Path(rel).parts
    return ".." in parts or any(
        part in PRUNED_DIRECTORIES or part == ".wikimap"
        for part in parts
    )


def _candidate_payload(paths, ignored, pruned):
    payload = {"raw_paths": paths, "ignored": list(ignored), "pruned": sorted(pruned)}
    # Keep the existing protocol whenever the ASCII JSON fits NativeProbe.
    # A scalar costs at most two escaped UTF-16 units. Avoid serializing
    # ordinary inventories twice, or allocating a huge string just to size it.
    chars = sum(len(path) for path in chain(paths, ignored, pruned))
    bound = 12 * chars + 4 * (len(paths) + len(ignored) + len(pruned)) + 64
    if bound <= 1024 * 1024 or (chars <= 1024 * 1024 and len(json.dumps(payload)) <= 1024 * 1024):
        return payload

    directories = {}

    def encode(path):
        parent, sep, name = path.rpartition("/")
        return directories.setdefault(parent + sep, len(directories)), name

    entries = [encode(path) for path in paths]
    exclusions = [encode(path) for path in ignored]
    packed = {"directories": list(directories), "entries": entries,
              "ignored_entries": exclusions, "pruned": payload["pruned"]}
    # Repositories can repeat the same guide names across thousands of modules.
    # Keep the directory-only form for older probes whenever it still fits.
    size = sum(map(len, directories)) + sum(len(name) for _, name in chain(entries, exclusions))
    if size <= 1024 * 1024 and len(json.dumps(packed)) <= 1024 * 1024:
        return packed

    filenames = {}

    def indexed(rows):
        return [(slot, filenames.setdefault(name, len(filenames))) for slot, name in rows]

    packed["entries"] = indexed(entries)
    packed["ignored_entries"] = indexed(exclusions)
    packed["filenames"] = list(filenames)
    # Even [0, 0] plus its separator costs eight bytes. Prefer the
    # original dictionaries when they fit. An individual slot needs three.
    count = len(entries) + len(exclusions)
    if 3 * count > 1024 * 1024 or (8 * count <= 1024 * 1024 and len(json.dumps(packed)) <= 1024 * 1024):
        return packed

    # Walk order may return to a directory. Coalesce only adjacent
    # candidates, but group the unordered Git exclusions by directory.
    packed["entry_groups"] = [
        (d, [slot for _, slot in rows])
        for d, rows in groupby(packed.pop("entries"), key=lambda pair: pair[0])
    ]
    blocked = {}
    for d, slot in packed.pop("ignored_entries"):
        blocked.setdefault(d, []).append(slot)
    packed["ignored_groups"] = list(blocked.items())
    return packed


def _searchable_markdown_paths(root: Path) -> List[tuple[str, Path]]:
    candidates = [
        (path.relative_to(root).as_posix(), path)
        for path in iter_project_files(root, "*.md", pruned=_SEARCH_PRUNED_DIRECTORIES)
    ]
    ignored = git_ignored(root, [rel for rel, _ in candidates])
    if candidates and NativeProbe.available():
        # Older probes require "paths" and must decline unfiltered input.
        pruned = PRUNED_DIRECTORIES | {".wikimap", ".."}
        payload = _candidate_payload([rel for rel, _ in candidates], ignored, pruned)
        reply = NativeProbe.request("--workflow-query-probe", "offline-candidates", payload)
        order = reply.get("order") if reply is not None else None
        if type(order) is list and all(type(i) is int for i in order):
            eligible = {i for i, (rel, _) in enumerate(candidates)
                        if rel and not rel.startswith("scripts/") and rel not in ignored
                        and pruned.isdisjoint(rel.split("/"))}
            if (len(order) == len(eligible) and set(order) == eligible
                    and all(candidates[a][0] <= candidates[b][0] for a, b in zip(order, order[1:]))):
                return [candidates[i] for i in order]
    return sorted((rel, path) for rel, path in candidates
                  if not _is_excluded_search_doc(rel) and rel not in ignored)


def _legacy_search_docs(
    root: Path,
    raw_terms: Sequence[str],
    expanded_terms: Sequence[str],
    matched_facets: Sequence[str],
    doc_boosts: dict[str, int],
    max_results: int,
    *,
    weighting=None,
) -> List[Dict[str, object]]:
    """Preserve the previous in-process scorer as an offline recovery path."""

    rows = _legacy_search_rows(root, doc_boosts, raw_terms, expanded_terms)
    deferred = {}
    native = NativeProbe.available()
    scored = _scored_offline_rows(rows, raw_terms, expanded_terms, deferred if native else None)
    facets = [(name, facet_docs(name)) for name in matched_facets]
    if native:
        scored = list(scored)
        selected = _native_offline_selection(scored, facets, max_results, deferred, raw_terms, expanded_terms, weighting)
        if selected is not None:
            return [
                {**scored[index], "matched_facets": names}
                for index, names in selected
            ]
        for index, fields in deferred.items():
            if isinstance(fields, (str, dict)):
                fields = _recover_markdown(scored[index], fields)
            scored[index]["score"] += _offline_field_score(fields, raw_terms, expanded_terms)
    if weighting:
        boosts = _local_boosts(*weighting)
        scored = ({**item, "score": item["score"] + boosts.get(item["path"], 0)} for item in scored)
    facets = [(name, paths.union(CONCERNS.get(name, ()))) for name, paths in facets]
    results = [item for item in scored if item["score"] > 0]
    results.sort(key=lambda item: (-int(item["score"]), str(item["path"])))
    return [
        {**item, "matched_facets": [name for name, paths in facets if item["path"] in paths]}
        for item in results[:max_results]
    ]


def _offline_rank_payload(scored, facets, limit, weighting):
    from bisect import bisect_left, bisect_right

    paths = [item["path"] for item in scored]
    if all(a <= b for a, b in zip(paths, islice(paths, 1, None))):
        # The scan is in path order. A row ordinal breaks equal-score ties
        # exactly like (path, ordinal), without sending the entire inventory.
        def slots(members):
            return [
                i for path in sorted(set(members))
                for i in range(bisect_left(paths, path), bisect_right(paths, path))
            ]

        payload = {"ordered_scores": [item["score"] for item in scored], "limit": limit}
        if weighting:
            keys, plan = _boost_plan(*weighting)
            payload["boosts"] = {
                "plan": plan,
                "members": [(i, keys[path]) for i, path in enumerate(paths) if path in keys],
            }
            # Reuse the boost join for both fixed and adjustable rows. A
            # display-only membership outside the plan needs the row format.
            if facets:
                try:
                    payload["facet_keys"] = [
                        (name, [keys[path] for path in docs],
                         [keys[path] for path in dict.fromkeys(CONCERNS.get(name, ()))])
                        for name, docs in facets
                    ]
                    return payload
                except KeyError:
                    pass
        payload["facet_slots"] = [(name, slots(docs), slots(CONCERNS.get(name, ()))) for name, docs in facets]
        return payload
    return {
        "rows": [(item["path"], item["score"]) for item in scored],
        "facet_groups": [(name, sorted(paths), sorted(CONCERNS.get(name, ())))
                         for name, paths in facets],
        "limit": limit,
    }


def _compact_ordered_scores(payload):
    scores = payload.get("ordered_scores", ())
    # Even a signed 64-bit value with its separator needs at most 22 bytes.
    # Only size a smaller inventory again when pooled fields also compete.
    size = len(scores)
    if size * 22 <= 1024 * 1024 and "field_pool" not in payload.get("deferred", {}):
        return
    zeros = scores.count(0)
    # Each omitted zero saves three bytes. Retained scores pay for [slot, value].
    digits = len(str(size))
    if not size or (3 * size <= 1024 * 1024 and len(json.dumps(payload)) <= 1024 * 1024):
        return
    # Keep original row ordinals everywhere else, including deferred scores
    # and boosts that can turn an absent base into a positive match.
    if 3 * zeros > (size - zeros) * (digits + 4) + digits + 26:
        payload["ordered_scores"] = {
            "size": size,
            "nonzero": [(i, score) for i, score in enumerate(scores) if type(score) is not int or score],
        }
        if size > 1024 * 1024 or len(json.dumps(payload)) <= 1024 * 1024:
            return
    # A broad term can give every document a nonzero score. Share values
    # without folding equal rows together or converting bools to integers.
    if size <= 1024 * 1024 and all(type(score) is int for score in scores):
        compact = _compact_line_order(scores, 1024 * 1024, key="values")
        if compact and len(compact[0]["values"]) < size:
            payload["ordered_scores"] = compact[0]


def _native_offline_selection(scored, facets, limit, deferred, raw_terms, expanded_terms, weighting):
    payload = _offline_rank_payload(scored, facets, limit, weighting)
    if weighting and "ordered_scores" not in payload:
        return None
    documents = [i for i, fields in deferred.items() if isinstance(fields, (str, dict))]
    title_slots = None
    if deferred:
        if "ordered_scores" not in payload:
            return None
        # These rows may have been declined for a Unicode table mismatch.
        # Lower the whole field with the caller's tables before native scoring.
        shared = any(isinstance(fields, dict) and "shared" in fields for fields in deferred.values())
        payload["deferred"] = {
            **_offline_terms(raw_terms, expanded_terms),
            **({"partial_fields": True, "rank_partial": True} if documents else {}),
            "fields": [
                (i, {"markdown": _markdown_source(fields), "description": scored[i]["description"]}
                 if isinstance(fields, (str, dict)) else [s.lower() for s in fields])
                for i, fields in deferred.items()
            ],
        }
        title_slots = _pool_large_fields(payload, shared=shared)
    _compact_ordered_scores(payload)
    response = NativeProbe.request("--workflow-query-probe", "select-offline", payload)
    selected = response.get("selected") if isinstance(response, dict) else None
    if documents and type(selected) is dict and "pending" in selected:
        split = any(isinstance(row, dict) and "document" in row and "description" in row
                    for _, row in payload["deferred"]["fields"])
        return _resume_markdown_scores(selected, scored, deferred, documents, title_slots,
                                       raw_terms, expanded_terms, limit, split_descriptions=split)
    if weighting:
        return _weighted_selection(selected, scored, documents, title_slots, limit)
    scores, titles = [], []
    if deferred:
        keys = {"ranked", "scores", "titles"} if documents else {"ranked", "scores"}
        if type(selected) is not dict or set(selected) != keys:
            return None
        titles = selected.get("titles", [])
        title_count = len(payload["deferred"].get("document_pool", documents))
        if (type(titles) is not list or len(titles) != title_count
                or not all(type(title) is str for title in titles)):
            return None
        if title_slots is not None:
            titles = [titles[i] for i in title_slots]
        scores = selected["scores"]
        if (type(scores) is not list or len(scores) != len(deferred)
                or not all(type(value) is int for value in scores)):
            return None
        selected = selected["ranked"]
    if type(selected) is list and all(
        type(row) is list and len(row) == 2
        and type(row[0]) is int and 0 <= row[0] < len(scored)
        and type(row[1]) is list and all(type(name) is str for name in row[1])
        for row in selected
    ):
        for index, title in zip(documents, titles):
            scored[index]["title"] = title
        for index, score in zip(deferred, scores):
            scored[index]["score"] = score
        return selected
    return None


def _resume_markdown_scores(selected, scored, deferred, documents, title_slots,
                            raw_terms, expanded_terms, limit, *, split_descriptions):
    if "" in raw_terms or "" in expanded_terms:
        return
    ranked = set(selected) == {"fixed", "adjustable", "titles", "pending"}
    if not ranked and set(selected) != {"scores", "titles", "pending"}:
        return
    titles, pending = selected["titles"], selected["pending"]
    slots = range(len(documents)) if title_slots is None else title_slots
    sources = dict(zip(slots, documents))
    if (type(titles) is not list or len(titles) != len(sources) or any(type(t) is not str for t in titles)
            or type(pending) is not list or not pending):
        return
    unresolved = {}
    previous = -1
    for row in pending:
        if type(row) is not list or len(row) != 2:
            return
        slot, fields = row
        if type(slot) is not int or slot <= previous or slot not in sources or not _pending_columns(fields):
            return
        # Split descriptions were scored from pre-folded fields. No
        # document can legitimately ask to replay that column.
        if fields[0] and split_descriptions:
            return
        previous = slot
        unresolved[slot] = _pending_values(scored[sources[slot]]["description"], titles[slot], fields)
    if ranked:
        adjusted = {index: slot for index, slot in zip(documents, slots) if slot in unresolved}
        fixed, rows = selected["fixed"], selected["adjustable"]
        bound = len(scored) - len(adjusted)
        if (not _valid_prefix(fixed, len(scored), bound if limit < 0 else min(limit, bound), adjusted)
                or type(rows) is not list or len(rows) != len(adjusted)
                or any(not _score_triple(row, len(scored)) or row[0] != index for row, index in zip(rows, adjusted))):
            return
    else:
        scores = selected["scores"]
        if type(scores) is not list or len(scores) != len(deferred) or any(type(n) is not int for n in scores):
            return
    # One correction per shared document. Earlier probes return only
    # pre-boost scores and leave the entire ranking to the local fallback.
    corrections = {slot: _offline_field_score(fields, raw_terms, expanded_terms)
                   for slot, fields in unresolved.items()}
    if ranked:
        from heapq import merge

        def order(row):
            return -row[2], row[0]

        changes = [[i, names, base + corrections[adjusted[i]]] for i, names, base in rows]
        changes.sort(key=order)
        merged = merge(fixed, (r for r in changes if r[2] > 0), key=order)
        chosen = list(merged)[:limit] if limit < 0 else list(islice(merged, min(limit, len(scored))))
        return _apply_weighted(chosen, scored, documents, title_slots, titles)
    for index, score in zip(deferred, scores):
        scored[index]["score"] = score
    for index, slot in zip(documents, slots):
        scored[index]["title"] = titles[slot]
        scored[index]["score"] += corrections.get(slot, 0)
    # Only a fully validated reply consumes the fallback work.
    deferred.clear()


def _weighted_selection(selected, scored, documents, title_slots, limit):
    if type(selected) is not dict or set(selected) != {"weighted", "titles"}:
        return None
    rows, titles = selected["weighted"], selected["titles"]
    count = len(documents) if title_slots is None else len(set(title_slots))
    if (type(titles) is not list or len(titles) != count or any(type(t) is not str for t in titles)
            or not _valid_prefix(rows, len(scored), len(range(len(scored))[:limit]), ())):
        return None
    return _apply_weighted(rows, scored, documents, title_slots, titles)


def _score_triple(row, count):
    return (type(row) is list and len(row) == 3 and type(row[0]) is int and 0 <= row[0] < count
            and type(row[1]) is list and all(type(name) is str for name in row[1]) and type(row[2]) is int)


def _valid_prefix(rows, count, bound, excluded):
    if type(rows) is not list or len(rows) > bound:
        return False
    seen = set(excluded)
    previous = None
    for row in rows:
        if not _score_triple(row, count):
            return False
        index, _, score = row
        if index in seen or score <= 0 or (previous is not None and previous >= (-score, index)):
            return False
        seen.add(index)
        previous = (-score, index)
    return True


def _apply_weighted(rows, scored, documents, title_slots, titles):
    # No partial mutation if an older or malformed reply needs Python recovery.
    for index, _, score in rows:
        scored[index]["score"] = score
    for i, slot in enumerate(documents):
        scored[slot]["title"] = titles[i if title_slots is None else title_slots[i]]
    return [(index, names) for index, names, _ in rows]


def _offline_terms(raw_terms, expanded_terms):
    import unicodedata

    return {
        "unicode_version": unicodedata.unidata_version,
        "raw": [raw_terms, RAW_TERM_WEIGHT],
        "expanded": [expanded_terms, EXPANDED_TERM_WEIGHT],
    }


def _offline_metadata(batch, descriptions, boosts):
    rows = [[descriptions.get(rel, ""), boosts.get(rel, 0)] for rel, _ in batch]
    # A single index bullet can describe many paths. Keep the legacy array
    # whenever it fits, even when file reads return a shorter prefix.
    chars = sum(len(desc) for desc, _ in rows)
    if (chars * 12 < 1024 * 1024
            or (chars <= 1024 * 1024 and len(json.dumps(rows)) <= 1024 * 1024)):
        return rows
    slots = {}
    ordered = [[slots.setdefault(desc, len(slots)), boost] for desc, boost in rows]
    metadata = rows if len(slots) == len(rows) else {"descriptions": list(slots), "rows": ordered}
    # Distinct index bullets may overflow solely from JSON escaping.
    # Send uncased spelling, leaving normalization and scoring together.
    if sum(map(len, slots)) <= _OFFLINE_BATCH_CHARS and (
            metadata is rows or len(json.dumps(metadata)) > 1024 * 1024):
        alphabet, values = {}, []
        for desc in slots:
            order = _pair_codes(desc, alphabet)
            if order is None:
                return metadata
            values.append({"order": order})
        if alphabet:
            return {"descriptions": values, "alphabet": "".join(alphabet), "rows": ordered}
    return metadata


def _legacy_search_rows(root, doc_boosts, raw_terms, expanded_terms):
    descriptions = _parse_index_descriptions(root)

    def scoring(batch):
        return {
            **_offline_terms(raw_terms, expanded_terms),
            "partial_fields": True,
            "metadata": _offline_metadata(batch, descriptions, doc_boosts),
        }

    for rel, row in _offline_fields(root, scoring):
        index_desc = descriptions.get(rel, "")
        if isinstance(row, dict):
            yield {"path": rel, "title": row["title"], "score": row["score"], "description": index_desc}, row
            continue
        item = {"path": rel, "title": "" if isinstance(row, str) else row[0], "description": index_desc}
        if isinstance(row, str):
            item["score"] = doc_boosts.get(rel, 0)
            yield item, row
        elif len(row) == 2:
            item["score"] = row[1]
            yield item, None
        else:
            item["score"] = doc_boosts.get(rel, 0)
            yield item, (index_desc, *row)


def _offline_fields(root, scoring=None):
    native = NativeProbe.available()
    relative = not root.is_absolute()
    if native and relative:
        try:
            # The guarded walk and file reader both need an absolute root.
            # Keep symlink/.. components intact and all document keys relative.
            root = Path.cwd() / root
        except OSError:
            pass
    paths = iter(_searchable_markdown_paths(root))
    if not native or not root.is_absolute():
        yield from _offline_fields_from_python(paths, native=native, scoring=scoring)
        return
    pending = []
    while batch := pending + list(islice(paths, _OFFLINE_READ_DOCS - len(pending))):
        # A different inventory base cannot be reconstructed from these keys.
        paired = not relative or all(path == root / rel for rel, path in batch)
        fields = _extract_offline_file_batch(root, batch, scoring) if paired else None
        if fields is None:
            yield from _offline_fields_from_python(chain(batch, paths), native=True, scoring=scoring)
            return
        pending = batch[len(fields):]
        for entry, row in zip(batch, fields):
            if row is None:
                yield from _offline_fields_from_python((entry,), native=False, defer=scoring is not None)
            else:
                yield entry[0], row


def _extract_offline_file_batch(root, batch, scoring):
    payload = {"root": str(root), "paths": [rel for rel, _ in batch]}
    if scoring is not None:
        payload["scoring"] = scoring(batch)
        payload["allow_prefix"] = True
    reply = NativeProbe.request("--workflow-query-probe", "extract-offline-files", payload)
    return _offline_batch_rows(reply, len(batch), scoring, file_backed=True)


def _offline_batch_rows(reply, count, scoring, *, file_backed):
    if reply is None:
        return None
    # Old readers ignore scoring and return only the three extracted fields.
    keys = set(reply)
    compact = scoring is not None and "scored" in reply
    if file_backed and compact and keys == {"scored", "consumed"}:
        consumed = reply["consumed"]
        if type(consumed) is not int or not 0 < consumed < count:
            return None
        count = consumed
    elif keys != ({"scored"} if compact else {"fields"}):
        return None
    rows = reply["scored" if compact else "fields"]
    if (type(rows) is list and len(rows) == count
            and all((file_backed and row is None) or _offline_fields_row(row)
                    or (compact and _partial_offline_row(row)) or (
                compact and type(row) is list and len(row) == 2
                and type(row[0]) is str and type(row[1]) is int
            ) for row in rows)):
        return rows
    return None


def _partial_offline_row(row):
    if (type(row) is not dict or set(row) != {"title", "score", "pending"}
            or type(row["title"]) is not str or type(row["score"]) is not int):
        return False
    return _pending_columns(row["pending"])


def _pending_columns(fields):
    return (type(fields) is list and len(fields) == 4
            and all(type(flag) is bool for flag in fields[:2])
            and all(value is None or type(value) is str for value in fields[2:])
            and any(fields))


def _offline_fields_row(row):
    return (type(row) is list and len(row) == 3
            and all(type(field) is str for field in row))


def _offline_fields_from_python(paths, *, native, scoring=None, defer=False):
    batch = []
    size = 0
    for rel, path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        if batch and size + len(text) + 4 > _OFFLINE_EXTRACT_CHARS:
            yield from _extract_offline_batch(batch, scoring)
            batch = []
            size = 0
        if native and len(text) <= _OFFLINE_EXTRACT_CHARS:
            batch.append((rel, text))
            size += len(text) + 4
        elif defer or (native and scoring is not None):
            # Retain decoded Markdown for the existing rank request, never
            # a new extraction process per refused file.
            yield rel, text
        else:
            yield rel, _python_offline_fields(text)
    if batch:
        yield from _extract_offline_batch(batch, scoring)


def _extract_offline_batch(batch, scoring):
    payload = {"texts": [text for _, text in batch]}
    if scoring is not None:
        payload["scoring"] = scoring(batch)
    reply = NativeProbe.request("--workflow-query-probe", "extract-offline", payload)
    fields = _offline_batch_rows(reply, len(batch), scoring, file_backed=False)
    if fields is not None:
        yield from ((rel, row) for (rel, _), row in zip(batch, fields))
    elif scoring is not None:
        # A malformed batch owns no rows. Let the bounded ranker extract
        # and score these same decoded snapshots with their original boosts.
        # It recovers locally if retention or final selection declines.
        yield from batch
    else:
        yield from ((rel, _python_offline_fields(text)) for rel, text in batch)


def _python_offline_fields(text):
    title = ""
    headings: List[str] = []
    body_lines: List[str] = []
    in_frontmatter = False
    for i, line in enumerate(text.split("\n")):
        if i == 0 and line.strip() == "---":
            in_frontmatter = True
        elif in_frontmatter:
            in_frontmatter = line.strip() != "---"
        elif line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## ") or line.startswith("### "):
            headings.append(line.lstrip("#").strip())
        else:
            body_lines.append(line)
    return title, " ".join(headings), " ".join(body_lines)[:_OFFLINE_BODY_CHARS]


def _compact_line_order(source, budget, *, key="lines"):
    # One printable ASCII character indexes each row. Charge JSON escapes
    # (notably quotes and backslashes) against the same retention budget.
    if len(source) > budget:
        return None
    table, order = {}, bytearray()
    for line in source:
        code = table.setdefault(line, len(table) + ord(" "))
        if code > ord("~"):
            return None
        order.append(code)
    document = {key: list(table), "order": order.decode("ascii")}
    cost = len(json.dumps(document))
    return (document, cost) if cost <= budget else None


def _block_markdown(source, budget):
    # A repeated section can contain too many distinct headings for a
    # printable line index. Keep whole lines together so a block boundary
    # is always exactly one newline, including next to an empty line.
    blocks, sequence = {}, []
    width = 32
    for start in range(0, len(source), width):
        block = "\n".join(source[start:start + width])
        sequence.append(blocks.setdefault(block, len(blocks)))
        if 3 * len(sequence) > budget:
            return None
    if len(blocks) == len(sequence):
        return None
    document = {"blocks": list(blocks), "sequence": sequence}
    cost = len(json.dumps(document))
    return (document, cost) if cost <= budget else None


def _pair_codes(values, table):
    order = bytearray()
    for value in values:
        if value not in table:
            high, low = divmod(len(table), 95)
            if high >= 95:
                return None
            table[value] = bytes((32 + high, 32 + low))
        order.extend(table[value])
    return order.decode("ascii")


def _prefix_markdown(source, budget):
    # Distinct heading numbers defeat whole-line dictionaries. Share
    # exact adjacent prefixes measured in Unicode scalars, never bytes.
    if len(source) < 2 or 9 * len(source) > budget:
        return None
    previous, rows = "", []
    for line in source:
        width = 0
        for a, b in zip(previous, line):
            if a != b:
                break
            width += 1
        rows.append((width, line[width:]))
        previous = line
    document = {"prefix_lines": rows}
    cost = len(json.dumps(document))
    return (document, cost) if cost <= budget else None


def _indexed_markdown(text, budget):
    if budget <= 0 or len(text) > 1024 * 1024 or len(text.encode("utf-8")) > 1024 * 1024:
        return None
    # Keep flat ordinals for older readers when they fit. Otherwise count
    # adjacent equal lines without constructing an oversized ordinal list.
    source = text.split("\n")
    if 3 * len(source) <= budget:
        lines = {}
        order = [lines.setdefault(line, len(lines)) for line in source]
        document = {"lines": list(lines), "order": order}
        cost = len(json.dumps(document))
        if cost <= budget:
            return document, cost
    lines, order = {}, []
    for line, group in groupby(source):
        slot = lines.setdefault(line, len(lines))
        count = sum(1 for _ in group)
        order.append(slot if count == 1 else (slot, count))
        if 3 * len(order) > budget:
            break
    else:
        document = {"lines": list(lines), "order": order}
        cost = len(json.dumps(document))
        if cost <= budget:
            return document, cost
    compact = _compact_line_order(source, budget) or _block_markdown(source, budget)
    if compact is not None or 2 * len(source) > budget:
        return compact
    # Preserve irregular order when neither a single printable digit nor
    # repeated blocks can represent this set of lines within the budget.
    table = {}
    pairs = _pair_codes(source, table)
    if pairs is not None:
        document = {"lines": list(table), "pairs": pairs}
        cost = len(json.dumps(document))
        if cost <= budget:
            return document, cost
    return _prefix_markdown(source, budget)


def _rank_markdown(text, budget):
    if len(text) <= budget and (text.isascii() or len(text) <= _OFFLINE_EXTRACT_CHARS):
        return text, len(text)
    # Preserve every possible structural line verbatim. Within each ordinary
    # run a newline contributes one body space, so after a full body prefix
    # no remaining character in that run can affect extraction. The Rust
    # reader decides frontmatter, title and heading roles across segments.
    start, end, cost = 0, _OFFLINE_BODY_CHARS, 0
    segments = []
    if budget >= _OFFLINE_BODY_CHARS:
        for marker in re.finditer(r"(?m)^(?:#|[^\S\n]*---)[^\n]*", text):
            if marker.start() > end + 1:
                cost += end - start + 4
                if cost > budget:
                    return _indexed_markdown(text, budget)
                segments.append(text[start:end])
                start = marker.start()
            end = marker.end() + 1 + _OFFLINE_BODY_CHARS
        cost += min(end, len(text)) - start + 4
        if cost <= budget and cost < len(text):
            segments.append(text[start:end])
            return {"segments": segments}, cost
    if len(text) > budget or len(json.dumps(text)) > 1024 * 1024:
        return _indexed_markdown(text, budget)
    return text, len(text)


def _markdown_source(document):
    return document.get("shared", document) if isinstance(document, dict) else document


def _markdown_text(text):
    def indexed_lines(document):
        if "prefix_lines" in document:
            line = ""
            for width, suffix in document["prefix_lines"]:
                line = line[:width] + suffix
                yield line
            return
        if "blocks" in document:
            for slot in document["sequence"]:
                yield document["blocks"][slot]
            return
        if "pairs" in document:
            codes = iter(document["pairs"])
            for high, low in zip(codes, codes):
                yield document["lines"][(ord(high) - 32) * 95 + ord(low) - 32]
            return
        if isinstance(document["order"], str):
            for code in document["order"]:
                yield document["lines"][ord(code) - ord(" ")]
            return
        for entry in document["order"]:
            if isinstance(entry, int):
                yield document["lines"][entry]
            else:
                slot, count = entry
                yield from repeat(document["lines"][slot], count)

    text = _markdown_source(text)
    if isinstance(text, dict):
        return "\n".join(text["segments"] if "segments" in text else indexed_lines(text))
    return text


def _recover_markdown(item, text):
    title, headings, body = _python_offline_fields(_markdown_text(text))
    item["title"] = title
    return item["description"], title, headings, body


def _pending_values(description, title, fields):
    use_description, use_title, headings, body = fields
    return description if use_description else "", title if use_title else "", headings or "", body or ""


def _scored_offline_rows(rows, raw_terms, expanded_terms, deferred=None):
    native = NativeProbe.available()
    batch = []
    retained = {}
    indexed = {}
    descriptions = set()
    reused = 0
    # Empty terms match even the blank description in a pooled document.
    # Keep the original per-description representation in that case.
    shareable = deferred is not None and "" not in raw_terms and "" not in expanded_terms
    size = held = 0
    seen_final = False
    for index, (item, fields) in enumerate(rows):
        if isinstance(fields, dict):
            # The base now includes every resolved column. Lower only the
            # remaining whole fields before the existing rank request.
            fields = _pending_values(item["description"], item["title"], fields["pending"])
            seen_final = True
        if isinstance(fields, str):
            description = item["description"]
            duplicate = description in descriptions
            overhead = 32 if duplicate else len(description) + 32
            budget = _OFFLINE_BATCH_CHARS - held - size - overhead
            # Keep only the bounded index. A hash finds a candidate, never
            # proves equality. Segments omit text and cannot be witnesses.
            candidate = None
            if indexed and budget >= 0 and len(fields) <= 1024 * 1024:
                candidate = indexed.get((len(fields), hash(fields)))
            if candidate is not None and _markdown_text(candidate) == fields:
                prepared = ({"shared": candidate}, 0)
            else:
                prepared = _rank_markdown(fields, budget) if deferred is not None else None
            # Only full sources already retained for ranking can cover a later
            # copy. Each row still pays for its ordinal.
            if prepared is None and retained and budget >= 0 and fields in retained:
                prepared = ({"shared": retained[fields]}, 0)
            if prepared is not None:
                # Flush older slots first to keep ordinal and budget accounting.
                if batch:
                    yield from _hold_for_ranking(batch, index, deferred)
                    batch = []
                document, cost = prepared
                if shareable and isinstance(document, str):
                    retained.setdefault(document, document)
                elif shareable and ("lines" in document or "blocks" in document or "prefix_lines" in document):
                    indexed.setdefault((len(fields), hash(fields)), document)
                held += size + overhead + cost
                if shareable and description:
                    if duplicate:
                        reused += len(description)
                    else:
                        descriptions.add(description)
                if held + reused > _OFFLINE_BATCH_CHARS:
                    # Require pooling before serialization once the plain
                    # rows would exceed retention. Keep the individual source.
                    document = {"shared": _markdown_source(document)}
                size = 0
                deferred[index] = document
                seen_final = True
                yield item
                continue
            fields = _recover_markdown(item, fields)
        if fields is None:
            # Keep interrupted groups for the final rank request instead of
            # starting a process per gap. Preserve input ordinals and bound retention.
            seen_final = True
            if batch:
                if deferred is not None and held + size <= _OFFLINE_BATCH_CHARS:
                    held += size
                    yield from _hold_for_ranking(batch, index, deferred)
                else:
                    yield from _score_offline_batch(batch, raw_terms, expanded_terms, False)
                batch = []
                size = 0
            yield item
            continue
        row_size = sum(map(len, fields)) + 32
        if batch and size + row_size > _OFFLINE_BATCH_CHARS:
            yield from _score_offline_batch(batch, raw_terms, expanded_terms, native)
            batch = []
            size = 0
        batch.append((item, fields))
        size += row_size
        if not native:
            yield from _score_offline_batch(batch, raw_terms, expanded_terms, False)
            batch = []
            size = 0
    if batch:
        if seen_final and deferred is not None and held + size <= _OFFLINE_BATCH_CHARS:
            yield from _hold_for_ranking(batch, index + 1, deferred)
        else:
            yield from _score_offline_batch(batch, raw_terms, expanded_terms, native)


def _hold_for_ranking(batch, end, deferred):
    for slot, (pending, values) in enumerate(batch, end - len(batch)):
        deferred[slot] = values
        yield pending


def _pool_large_fields(payload, *, shared=False):
    # Escaped Unicode can exceed the probe limit inside the character budget.
    # Older scorers reject integer fields. Keep the original rows for fallback.
    query = payload.get("deferred", payload)
    key = "fields" if query is not payload else "rows"
    # Pool shared references before serialization, even for a small request.
    if not shared and len(json.dumps(payload)) <= 1024 * 1024:
        return
    pool = {}
    document_ids, documents, title_slots = {}, [], []
    sources = {}
    indexed = []
    for base, fields in query[key]:
        if isinstance(fields, dict):
            # Keep the existing pair format when each source has one description.
            source = fields["markdown"]
            if isinstance(source, dict) and "prefix_lines" in source:
                source = ("prefix_lines", tuple(source["prefix_lines"]))
            elif isinstance(source, dict) and "blocks" in source:
                source = ("blocks", tuple(source["blocks"]), tuple(source["sequence"]))
            elif isinstance(source, dict) and "segments" in source:
                source = tuple(source["segments"])
            elif isinstance(source, dict) and "pairs" in source:
                source = ("pairs", tuple(source["lines"]), source["pairs"])
            elif isinstance(source, dict):
                order = source["order"]
                source = (tuple(source["lines"]), order if isinstance(order, str) else tuple(order))
            identity = (source, fields["description"])
            slot = document_ids.setdefault(identity, len(documents))
            if slot == len(documents):
                documents.append(fields)
                sources.setdefault(source, slot)
            title_slots.append(slot)
            indexed.append((base, {"document": slot}))
            continue
        if key == "rows":
            fields = (item["raw"].lower() for item in fields)
        indexed.append((base, [pool.setdefault(field, len(pool)) for field in fields]))
    descriptions = [desc for _, desc in document_ids if desc]
    unique = set(descriptions)
    split = len(sources) < len(documents) or len(unique) < len(descriptions)
    if split and "" not in query["raw"][0] and "" not in query["expanded"][0]:
        # Score each Markdown source once. The separate description column
        # uses the same whole-field casing and pool as other deferred rows.
        slots = {source: i for i, source in enumerate(sources)}
        lowered = {desc: desc.lower() for desc in unique}
        lowered[""] = ""
        pairs = [(slots[source], pool.setdefault(lowered[desc], len(pool))) for source, desc in document_ids]
        for _, ref in indexed:
            if isinstance(ref, dict):
                ref["document"], ref["description"] = pairs[ref["document"]]
        title_slots = [pairs[i][0] for i in title_slots]
        documents = [{"markdown": documents[i]["markdown"], "description": ""} for i in sources.values()]
    query[key] = indexed
    query["field_pool"] = list(pool)
    if documents:
        query["document_pool"] = documents
    if pool and len(json.dumps(payload)) > 1024 * 1024 and sum(map(len, pool)) <= _OFFLINE_BATCH_CHARS:
        # A document-specific prefix can defeat whole-field sharing. Preserve
        # empty words, including leading/trailing spaces, for substring queries.
        _index_field_parts(payload, query, pool)
    if documents:
        return title_slots


def _index_field_parts(payload, query, pool):
    words = {}
    query["field_pool"] = [[words.setdefault(word, len(words)) for word in field.split(" ")]
                           for field in pool]
    query["field_words"] = list(words)
    if len(json.dumps(payload)) <= 1024 * 1024:
        return
    # A distinct prefix can make each space-free body a unique word. Slice
    # after whole-field casing. Older readers decline arrays without words.
    del query["field_words"]
    chunks = {}
    width = 64
    query["field_pool"] = [
        [chunks.setdefault(field[i:i + width], len(chunks)) for i in range(0, len(field), width)]
        for field in pool
    ]
    query["field_chunks"] = list(chunks)
    if len(json.dumps(payload)) <= 1024 * 1024:
        return
    # Even unique chunks can share their Unicode scalars. Two printable
    # ASCII positions preserve every boundary in the already lowered field.
    # Objects make an older reader decline instead of scoring the codes.
    alphabet, packed = {}, []
    for field in pool:
        order = _pair_codes(field, alphabet)
        if order is None:
            return
        packed.append({"order": order})
    del query["field_chunks"]
    query["field_alphabet"] = "".join(alphabet)
    query["field_pool"] = packed


def _valid_score_mask(value, fields):
    if type(value) is not dict or set(value) != {"score", "pending"} or type(value["score"]) is not int:
        return False
    flags = value["pending"]
    return (type(flags) is list and len(flags) == len(fields) == 4 and any(flags)
            and all(type(flag) is bool and (not flag or not text.isascii())
                    for flag, text in zip(flags, fields)))


def _score_offline_batch(batch, raw_terms, expanded_terms, native):
    scores = None
    if native:
        partial = len(batch) > 1
        payload = {
            "allow_partial": partial,
            "partial_fields": True,
            # Older probes decline tagged fields instead of scoring mixed case.
            "rows": [
                (item["score"], [{"raw": field} for field in fields])
                for item, fields in batch
            ],
            **_offline_terms(raw_terms, expanded_terms),
        }
        _pool_large_fields(payload)
        response = NativeProbe.request("--workflow-query-probe", "score-offline", payload)
        if response is not None and set(response) == {"scores"}:
            values = response["scores"]
            columns = "field_pool" not in payload and "" not in raw_terms and "" not in expanded_terms
            if type(values) is list and len(values) == len(batch) and all(
                type(value) is int or (partial and value is None) or (columns and _valid_score_mask(value, fields))
                for value, (_, fields) in zip(values, batch)
            ):
                scores = values
    for index, (item, fields) in enumerate(batch):
        if scores is None or scores[index] is None:
            item["score"] += _offline_field_score(fields, raw_terms, expanded_terms)
        elif isinstance(scores[index], dict):
            value = scores[index]
            pending = tuple(text if flag else "" for text, flag in zip(fields, value["pending"]))
            item["score"] = value["score"] + _offline_field_score(pending, raw_terms, expanded_terms)
        else:
            item["score"] = scores[index]
        yield item


def _offline_field_score(fields, raw_terms, expanded_terms):
    lowered = tuple(field.lower() for field in fields)
    return (_score_terms(raw_terms, RAW_TERM_WEIGHT, *lowered)
            + _score_terms(expanded_terms, EXPANDED_TERM_WEIGHT, *lowered))


def _wikimap_results(
    root: Path,
    matches: Sequence[dict[str, object]],
    matched_facets: Sequence[str],
    doc_boosts: dict[str, int],
    max_results: int,
) -> List[Dict[str, object]]:
    descriptions = _parse_index_descriptions(root)
    native = _native_wikimap_results(root, matches, doc_boosts, max_results, descriptions, matched_facets)
    if native is not None:
        return native
    documents: dict[str, Dict[str, object]] = {}
    results: List[Dict[str, object]] = []

    for rank, match in enumerate(matches):
        rel = str(match.get("path") or "")
        if rel in documents:
            continue
        item = _document_item(root, rel, descriptions)
        if not item:
            continue
        item.update(
            {
                "score": WIKIMAP_RANK_BASE_SCORE - rank,
                "search_backend": "wikimap",
                "line": int(match.get("line") or 0),
                "heading": str(match.get("heading") or ""),
                "matched_lines": list(match.get("matched") or []),
                "rank_sources": str(match.get("sources") or ""),
            }
        )
        documents[rel] = item
        results.append(item)

    for rel, boost in doc_boosts.items():
        item = documents.get(rel) or _document_item(root, rel, descriptions)
        if not item:
            continue
        item["score"] = max(int(item.get("score") or 0), POLICY_FACET_BASE_SCORE + boost)
        item["search_backend"] = "wikimap"
        if rel not in documents:
            documents[rel] = item
            results.append(item)

    results.sort(key=lambda item: (-int(item["score"]), str(item["path"])))
    results = results[:max_results]
    _project_wikimap_facets(results, matched_facets)
    return results


def _wikimap_memberships(names, admitted, *, ordinals=False):
    # Preserve overlap for the ranker. Only admitted paths or result positions leave Python.
    return [
        [admitted[path] if ordinals else path
         for path in chain(facet_docs(name), CONCERNS.get(name, ())) if path in admitted]
        for name in names
    ]


def _project_wikimap_facets(results, names):
    if not results or not names:
        return
    positions = {row["path"]: index for index, row in enumerate(results)}
    members = _wikimap_memberships(names, positions, ordinals=True)
    reply = NativeProbe.request("--workflow-query-probe", "project-wikimap-facets", {
        "row_count": len(results),
        "members": members,
        "merge_memberships": True,
    })
    slots = reply["slots"] if reply is not None and set(reply) == {"slots"} else None
    if _apply_facet_slots(results, names, slots):
        return
    facets = [(name, set(indices)) for name, indices in zip(names, members)]
    for index, row in enumerate(results):
        row["matched_facets"] = [name for name, indices in facets if index in indices]


def _apply_facet_slots(results, names, slots):
    if not _valid_facet_slots(slots, len(results), len(names)):
        return False
    for row, ids in zip(results, slots):
        row["matched_facets"] = [names[index] for index in ids]
    return True


def _valid_facet_slots(slots, row_count, facet_count):
    return type(slots) is list and len(slots) == row_count and all(
        type(ids) is list
        and all(type(index) is int and 0 <= index < facet_count for index in ids)
        and all(first < second for first, second in zip(ids, ids[1:]))
        for ids in slots
    )


def _native_wikimap_results(root, matches, doc_boosts, max_results, descriptions, matched_facets):
    if not NativeProbe.available() or type(matches) not in (list, tuple) or any(
        type(match) is not dict or type(match.get("path")) is not str for match in matches
    ):
        return None
    paths = dict.fromkeys([*(match["path"] for match in matches), *doc_boosts])
    documents = {}
    for path in paths:
        item = _document_item(root, path, descriptions)
        if item is not None:
            documents[path] = item
    payload = {
        "matches": matches,
        "documents": documents,
        "boosts": doc_boosts,
        "rank_base": WIKIMAP_RANK_BASE_SCORE,
        "policy_base": POLICY_FACET_BASE_SCORE,
        "limit": max_results,
    }
    if matched_facets:
        payload["facet_paths"] = _wikimap_memberships(matched_facets, documents)
        payload["merge_memberships"] = True
    native = NativeProbe.request("--workflow-query-probe", "rank-wikimap", payload)
    if native is None or set(native) not in ({"results"}, {"results", "slots"}):
        return None
    results = native["results"]
    if type(results) is list and all(
        type(row) is dict and type(row.get("path")) is str and row["path"] in documents
        for row in results
    ) and len({row["path"] for row in results}) == len(results):
        if "slots" in native:
            if not matched_facets or not _apply_facet_slots(results, matched_facets, native["slots"]):
                return None
        else:
            # Older launchers rank successfully but require the separate projection.
            _project_wikimap_facets(results, matched_facets)
        return results
    return None


def _document_item(
    root: Path,
    rel: str,
    descriptions: dict[str, str],
) -> Dict[str, object] | None:
    if _is_excluded_search_doc(rel):
        return None
    path = root / rel
    if not path.is_file() or path.suffix.lower() != ".md":
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    return {
        "path": rel,
        "title": _first_title(text),
        "description": descriptions.get(rel, ""),
        "score": 0,
        "matched_facets": [],
    }


def _first_title(text: str) -> str:
    in_frontmatter = False
    for index, line in enumerate(text.splitlines()):
        if index == 0 and line.strip() == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if line.strip() == "---":
                in_frontmatter = False
            continue
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def _score_terms(
    terms: Sequence[str],
    weight: int,
    lower_desc: str,
    lower_title: str,
    lower_headings: str,
    lower_body: str,
) -> int:
    score = 0
    for term in terms:
        if term in lower_desc:
            score += 4 * weight
        if term in lower_title:
            score += 3 * weight
        if term in lower_headings:
            score += 2 * weight
        if term in lower_body:
            score += weight
    return score


def print_query_results(query: str, results: List[Dict[str, object]]) -> None:
    if type(query) is str and type(results) is list and NativeProbe.available() and all(
        type(item) is dict and all(
            item.get(key) is None or type(item[key]) is list
            for key in ("matched_facets", "graph_reasons")
        )
        for item in results
    ):
        native = NativeProbe.request("--workflow-query-probe", "render-text", {
            "query": query,
            "results": results,
        })
        if native is not None and set(native) == {"text"} and isinstance(native["text"], str):
            print(native["text"], end="")
            return
    print(f'# Moru Core Document Query: "{query}"')
    print()
    if not results:
        print("No matching documents found.")
        print()
        print("Try broader terms or run `workflow.py list` to browse available concerns.")
        return
    backend = str(results[0].get("search_backend") or "")
    if backend:
        print(f"Backend: {backend}")
        print()
    print(f"Top {len(results)} result(s):")
    print()
    for item in results:
        label = item.get("description") or item.get("title") or item["path"]
        facets = item.get("matched_facets")
        suffix = ""
        if isinstance(facets, list) and facets:
            suffix = f" (matched facets: {', '.join(str(facet) for facet in facets)})"
        graph_reasons = item.get("graph_reasons")
        if isinstance(graph_reasons, list) and graph_reasons:
            suffix += f" (graph: {', '.join(str(reason) for reason in graph_reasons[:2])})"
        location = ""
        if item.get("line"):
            location = f":{item['line']}"
        heading = str(item.get("heading") or "")
        if heading:
            suffix += f" (section: {heading})"
        print(f"- `{item['path']}{location}` — {label}{suffix}")
    print()
    print("To get a structured route:")
    print(
        "  python3 <MORU_ROOT>/scripts/workflow.py route <command>"
        ' --request "<request>"'
    )


__all__ = ["SearchOutcome", "print_query_results", "search_docs", "search_docs_outcome"]
