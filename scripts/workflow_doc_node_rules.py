"""Validate guidance nodes and the frontmatter relations that connect documents.

A node is one small guidance file under an `<area>/nodes/` directory. Routes
start from nodes named by `workflow-doc-surfaces.json` and reach the rest
through the nodes' own `requires`, `refines` and `verified_by` frontmatter, so
a broken or circular relation silently changes what an agent is told to read.
These checks make those failures visible in workflow validation.
"""

from __future__ import annotations

import posixpath
import re
from itertools import islice
from pathlib import Path
from typing import Iterable
from support.native_probe_transport import NativeProbe

from support.project_tree import git_ignored
from workflow_doc_graph_refs import (
    INLINE_DOC_RE,
    PROMOTING_RELATIONS,
    VERIFICATION_RELATION,
    _valid_graph_tokens,
    frontmatter_relation_raw_refs,
    resolve_doc_ref,
)


NODE_MAX_BODY_LINES = 120
NODE_TRIGGER_KEYS = ("use_when", "skip_when")
NODE_VERIFICATION_HEADING = "## Verification"
_CHECKED_RELATIONS = (*PROMOTING_RELATIONS, VERIFICATION_RELATION)


def is_node_doc(relative: str) -> bool:
    parts = Path(relative).parts
    return len(parts) >= 2 and parts[-2] == "nodes" and relative.endswith(".md")


def node_graph_failures(
    root: Path, docs: Iterable[str], entry_docs: Iterable[str], *, markdown_refs=None,
) -> list[str]:
    """Return node-contract, dangling-relation, orphan and cycle failures.

    ``docs`` is every guidance document under validation, relative to
    ``root``. ``entry_docs`` are documents a route can select directly; a node
    reached by none of them and by no other document is an orphan.
    """

    listed = set(docs)
    # Git-ignored copies (nested worktrees under .claude/worktrees, generated
    # output) are not guidance: their relative links resolve to the real
    # documents, so every node in a copy would read as an orphan.
    doc_set = listed - git_ignored(root, listed)
    texts = {doc: _read(root / doc) for doc in sorted(doc_set)}
    failures: list[str] = []
    promoting: dict[str, list[str]] = {}
    referenced: set[str] = set(entry_docs)

    nodes = [doc for doc in texts if is_node_doc(doc)]
    native_refs, anatomy = ({}, {}) if NativeProbe.suppressed() else _probe_raw_document_refs(texts, set(nodes), markdown_refs)
    grouped = {}
    resolve = _snapshot_resolver(root, doc_set, texts, native_refs, grouped=grouped)
    for doc, text in texts.items():
        if doc in grouped:
            targets, missing, edges = grouped[doc]
            referenced.update(targets)
            if edges:
                promoting[doc] = edges
            for slot in missing:
                relation, raw = native_refs[doc]["relations"][slot]
                failures.append(f"{doc}: {relation.split(':', 1)[1]} target does not exist: {raw}")
            continue
        prepared = native_refs.get(doc)
        relations = prepared["relations"] if prepared is not None else frontmatter_relation_raw_refs(text)
        inline = prepared["inline"] if prepared is not None else INLINE_DOC_RE.findall(text)
        for relation, raw in relations:
            target = resolve(doc, raw)
            if relation not in _CHECKED_RELATIONS:
                if target:
                    referenced.add(target)
                continue
            if not target:
                failures.append(f"{doc}: {relation.split(':', 1)[1]} target does not exist: {raw}")
                continue
            referenced.add(target)
            if relation in PROMOTING_RELATIONS:
                promoting.setdefault(doc, []).append(target)
        for raw in inline:
            target = resolve(doc, raw)
            if target:
                referenced.add(target)
        links = prepared.get("links") if prepared is not None else None
        if links is None:
            links = re.findall(r"\]\(([^)\s]+?\.md)(?:#[^)]*)?\)", text)
        for raw in links:
            target = resolve(doc, raw)
            if target:
                referenced.add(target)

    if not NativeProbe.suppressed():
        anatomy.update(_probe_node_anatomy((doc for doc in nodes if doc not in anatomy), texts))
    contracts = [_node_contract(texts[doc], anatomy.get(doc)) for doc in nodes]
    orphans, masks, cycles = _node_diagnostics(nodes, referenced, contracts, promoting)
    for i, doc in enumerate(nodes):
        failures.extend(_node_contract_failures(doc, contracts[i], masks[i], resolve))
        if i in orphans:
            failures.append(f"{doc}: orphan node; no route rule or document reaches it")

    failures.extend(_cycle_failures(promoting, cycles))
    return failures


def _target_matches_snapshot(doc, raw, target, docs):
    if raw.startswith("/") or any(mark in raw for mark in ("#", "?", "://", "\\", "'", '"', "`")):
        return False
    explicit = raw.startswith(("./", "../"))
    if not explicit and raw in docs:
        return target == raw
    sibling = posixpath.normpath(posixpath.join(posixpath.dirname(doc), raw))
    if sibling.startswith("../"):
        return False
    if sibling not in docs:
        return not target
    # A root entry outside the inventory can shadow an unqualified sibling.
    return target == sibling or (not explicit and not target)


def _relation_groups(prepared, pairs):
    positions = {pair: i for i, pair in enumerate(pairs)}
    groups = {}
    total = 0
    for doc, row in prepared.items():
        if "links" not in row:
            continue
        slots = [[positions.get((doc, raw)), 2 if relation in PROMOTING_RELATIONS
                  else int(relation in _CHECKED_RELATIONS)] for relation, raw in row["relations"]]
        slots.extend([positions.get((doc, raw)), 0] for raw in row["inline"] + row["links"])
        if slots and all(i is not None for i, _ in slots):
            total += len(slots)
            if total > 16384:
                return {}
            groups[doc] = slots
    return groups


def _bound_groups(output, groups, rows, pairs, indices, paths, cache):
    if type(rows) is not list or len(rows) != len(groups):
        return
    for (doc, slots), row in zip(groups.items(), rows):
        if (type(row) is not list or len(row) != 3
                or any(type(group) is not list or any(type(i) is not int for i in group) for group in row)
                or any(pairs[i] not in cache for i, _ in slots)):
            continue
        targets = list(dict.fromkeys(indices[i] for i, _ in slots if indices[i] >= 0))
        missing = [j for j, (i, flag) in enumerate(slots) if flag and indices[i] < 0]
        edges = [indices[i] for i, flag in slots if flag == 2 and indices[i] >= 0]
        if row == [targets, missing, edges]:
            output[doc] = ([paths[i] for i in row[0]], row[1], [paths[i] for i in row[2]])


def _snapshot_resolver(root, docs, texts, prepared, *, grouped=None):
    cache = {}
    if 16 <= len(prepared) and len(docs) <= 4096 and root.is_absolute() and NativeProbe.available():
        paths = list(texts)
        positions = {path: index for index, path in enumerate(paths)}
        pairs = list(dict.fromkeys(
            (doc, raw) for doc, row in prepared.items()
            for raw in [*(value for _, value in row["relations"]), *row["inline"], *row.get("links", [])]
            if raw not in texts or texts[raw]  # Empty reads cannot establish a root shadow.
        ))
        if 16 <= len(pairs) <= 8192:
            groups = _relation_groups(prepared, pairs) if grouped is not None else {}
            reply = NativeProbe.request("--workflow-query-probe", "raw-document-refs", {
                **({"groups": list(groups.values())} if groups else {}),
                "root": str(root), "paths": paths,
                "references": [[positions[doc], raw] for doc, raw in pairs],
            })
            indices = reply.get("resolved") if type(reply) is dict else None
            if type(indices) is list and len(indices) == len(pairs):
                for key, index in zip(pairs, indices):
                    if type(index) is int and -1 <= index < len(paths):
                        target = "" if index == -1 else paths[index]
                        if _target_matches_snapshot(*key, target, docs):
                            cache[key] = target
                if groups:
                    _bound_groups(grouped, groups, reply.get("groups"), pairs, indices, paths, cache)

    def resolve(doc, raw):
        key = doc, raw
        if key not in cache:
            cache[key] = resolve_doc_ref(root, doc, raw, docs)
        return cache[key]

    return resolve


def graph_literals_match(text, row):
    """Reject omitted or reordered references, including duplicate source occurrences."""
    return (row["inline"] == INLINE_DOC_RE.findall(text)
            and ("links" not in row or row["links"] == re.findall(r"\]\(([^)\s]+?\.md)(?:#[^)]*)?\)", text)))


def _source_tokens_match(text, row):
    if type(row) is not dict:
        return False
    candidate = row if "links" in row else {"links": [], **row}
    return (_valid_graph_tokens(candidate) and graph_literals_match(text, row)
            and [tuple(pair) for pair in row["relations"]] == frontmatter_relation_raw_refs(text))


def _graph_batch(batch, indices):
    reply = NativeProbe.request("--workflow-query-probe", "guidance-node-validation", {
        "texts": [text for _, text in batch], "nodes": indices,
    })
    if type(reply) is not dict or set(reply) != {"rows", "nodes"}:
        return None
    rows, facts = reply["rows"], reply["nodes"]
    if (type(rows) is not list or len(rows) != len(batch)
            or not all(_source_tokens_match(text, row) for (_, text), row in zip(batch, rows))
            or type(facts) is not list or len(facts) != len(indices)):
        return None
    for i, row in zip(indices, facts):
        text = batch[i][1]
        if type(row) is not list or len(row) != 3 or not _valid_anatomy(text, row[:2]):
            return None
        body, expected, _ = _node_contract(text, None)
        if (row[0] != len(text) - len(body) or row[1] != expected
                or row[2] != [raw for raw in INLINE_DOC_RE.findall(body) if "<" not in raw and "*" not in raw]):
            return None
    return rows, facts


def _probe_raw_document_refs(texts, nodes, markdown_refs):
    found, anatomy = {}, {}
    # Remove exact validated inputs before packing the remaining graph requests.
    if markdown_refs:
        found.update((doc, markdown_refs[(doc, text)]) for doc, text in texts.items()
                     if 0 < len(text) <= 65536 and doc not in nodes and (doc, text) in markdown_refs)
        for doc, text in texts.items():
            if doc not in nodes:
                continue
            pair = markdown_refs.get((doc, text))
            if type(pair) is not tuple or len(pair) != 2 or len(text) > 8192:
                continue
            refs, row = pair
            if type(row) is not list or len(row) != 3 or not _valid_anatomy(text, row[:2]):
                continue
            body, expected, _ = _node_contract(text, None)
            if (row[0] == len(text) - len(body) and row[1] == expected and _valid_graph_tokens(refs)
                    and refs["inline"] == INLINE_DOC_RE.findall(text)
                    and refs.get("links") == re.findall(r"\]\(([^)\s]+?\.md)(?:#[^)]*)?\)", text)
                    and row[2] == [raw for raw in INLINE_DOC_RE.findall(body) if "<" not in raw and "*" not in raw]):
                found[doc], anatomy[doc] = refs, row
    admitted = iter((doc, text) for doc, text in texts.items() if 0 < len(text) <= 8192 and doc not in found)
    try_batch = True
    combined_supported = False
    while batch := list(islice(admitted, 16)):
        # Only try a partial final group after a full group proved support.
        if try_batch and (len(batch) == 16 or combined_supported):
            indices = [i for i, (doc, _) in enumerate(batch) if doc in nodes]
            if indices:
                combined = _graph_batch(batch, indices)
                if combined is not None:
                    combined_supported = True
                    rows, facts = combined
                    found.update((doc, row) for (doc, _), row in zip(batch, rows))
                    anatomy.update((batch[i][0], row) for i, row in zip(indices, facts))
                    continue
                try_batch = False
        reply = NativeProbe.request("--workflow-query-probe", "raw-document-refs", {
            "texts": [text for _, text in batch],
        })
        if type(reply) is not dict or set(reply) != {"rows"}:
            continue
        rows = reply["rows"]
        if not isinstance(rows, list) or len(rows) != len(batch):
            continue
        for (doc, text), row in zip(batch, rows):
            # Legacy replies omit links. Preserve that omission for Python.
            if _source_tokens_match(text, row):
                found[doc] = row
    return found, anatomy


def _node_diagnostics(nodes, referenced, contracts, edges):
    orphans = [i for i, doc in enumerate(nodes) if doc not in referenced]
    facts = [anatomy for _, anatomy, _ in contracts]
    masks = [
        int(not row["use_when"]) | (int(not row["skip_when"]) << 1)
        | (int(row["body_lines"] > NODE_MAX_BODY_LINES) << 2) | (int(not row["verification"]) << 3)
        for row in facts
    ]
    if not NativeProbe.suppressed() and nodes and len(nodes) <= 1024 and len(referenced) <= 2048:
        payload = {"nodes": nodes, "referenced": sorted(referenced), "contracts": facts,
                   "line_limit": NODE_MAX_BODY_LINES}
        if 0 < len(edges) <= 256 and sum(map(len, edges.values())) <= 4096:
            payload["edges"] = edges
        reply = NativeProbe.request("--workflow-query-probe", "guidance-node-orphans", payload)
        if (type(reply) is dict and reply.get("orphans") == orphans and reply.get("masks") == masks
                and all(type(i) is int for i in reply["orphans"] + reply["masks"])):
            graph = {key: reply[key] for key in ("cycles", "postorder") if key in reply}
            return set(reply["orphans"]), reply["masks"], graph or None
    return set(orphans), masks, None


def _valid_anatomy(text, row):
    if type(row) is not list or len(row) != 2:
        return False
    body_start, anatomy = row
    return (
        type(body_start) is int and 0 <= body_start <= len(text)
        and type(anatomy) is dict
        and set(anatomy) == {*NODE_TRIGGER_KEYS, "body_lines", "verification"}
        and all(type(anatomy[key]) is bool for key in (*NODE_TRIGGER_KEYS, "verification"))
        and type(anatomy["body_lines"]) is int
        and 0 <= anatomy["body_lines"] <= len(text) - body_start
    )


def _probe_node_anatomy(nodes, texts):
    admitted = ((doc, texts[doc]) for doc in nodes if len(texts[doc]) <= 8192)
    found = {}
    while batch := list(islice(admitted, 16)):
        payload = {"nodes": [text for _, text in batch]}
        if any(not text.isascii() for _, text in batch):
            payload["unicode"] = True
        reply = NativeProbe.request("--workflow-query-probe", "guidance-node-anatomy-batch", payload)
        if type(reply) is not dict or set(reply) != {"rows"}:
            break
        rows = reply["rows"]
        if type(rows) is not list or len(rows) != len(batch):
            break
        for (doc, text), row in zip(batch, rows):
            if _valid_anatomy(text, row):
                if not text.isascii() and row[0] != len(text) - len(_split_frontmatter(text)[1]):
                    continue
                found[doc] = (*row, None)
    return found


def _node_contract(text, prepared):
    literals = None
    if prepared is None:
        header, body = _split_frontmatter(text)
        anatomy = {key: bool(re.search(rf"^{key}:\s*(\S.*)$", header, re.M)) for key in NODE_TRIGGER_KEYS}
        anatomy["body_lines"] = len(body.splitlines())
        anatomy["verification"] = bool(re.search(rf"^{re.escape(NODE_VERIFICATION_HEADING)}\s*$", body, re.M))
    else:
        body_start, anatomy, literals = prepared
        body = text[body_start:]
    return body, anatomy, literals


def _node_contract_failures(doc, contract, mask, resolve) -> list[str]:
    body, anatomy, literals = contract
    failures = []
    for i, key in enumerate(NODE_TRIGGER_KEYS):
        if mask & (1 << i):
            failures.append(f"{doc}: node frontmatter needs a non-empty `{key}`")
    body_lines = anatomy["body_lines"]
    if mask & 4:
        failures.append(
            f"{doc}: node body has {body_lines} lines; split it below {NODE_MAX_BODY_LINES}"
        )
    if mask & 8:
        failures.append(f"{doc}: node needs a `{NODE_VERIFICATION_HEADING}` section")
    if literals is None:
        literals = [raw for raw in INLINE_DOC_RE.findall(body) if "<" not in raw and "*" not in raw]
    for raw in literals:
        if not resolve(doc, raw):
            failures.append(f"{doc}: node references a missing document: {raw}")
    return failures


def _valid_postorder(edges, order):
    if (type(order) is not list or len(order) != len(edges)
            or not all(type(node) is str for node in order) or set(order) != set(edges)):
        return False
    positions = {node: i for i, node in enumerate(order)}
    return all(positions[target] < positions[source]
               for source, targets in edges.items() for target in targets if target in positions)


def _cycle_failures(edges: dict[str, list[str]], prepared) -> list[str]:
    """Report each `requires`/`refines` cycle once, by its smallest member."""

    if not NativeProbe.suppressed() and 0 < len(edges) <= 256 and sum(map(len, edges.values())) <= 4096:
        reply = (prepared if prepared is not None else
                 NativeProbe.request("--workflow-query-probe", "guidance-node-cycles", {"edges": edges}))
        if (type(reply) is dict and reply.get("cycles") == []
                and _valid_postorder(edges, reply.get("postorder"))):
            return []
        if type(reply) is dict and set(reply) == {"cycles"}:
            cycles = reply["cycles"]
            if isinstance(cycles, list) and 0 < len(cycles) <= 4096 and all(
                isinstance(cycle, list) and 1 <= len(cycle) <= len(edges)
                and all(type(node) is str and node in edges for node in cycle)
                and len(set(cycle)) == len(cycle) and cycle[0] == min(cycle)
                and all(target in edges[node] for node, target in zip(cycle, cycle[1:] + cycle[:1]))
                for cycle in cycles
            ):
                return ["frontmatter dependency cycle: " + " -> ".join(cycle + cycle[:1]) for cycle in cycles]

    failures: list[str] = []
    reported: set[frozenset[str]] = set()
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for target in edges.get(node, []):
            if state.get(target) == 1:
                cycle = stack[stack.index(target):]
                key = frozenset(cycle)
                if key not in reported:
                    reported.add(key)
                    start = cycle.index(min(cycle))
                    ordered = [*cycle[start:], *cycle[:start], min(cycle)]
                    failures.append("frontmatter dependency cycle: " + " -> ".join(ordered))
            elif target not in state:
                visit(target)
        stack.pop()
        state[node] = 2

    for node in sorted(edges):
        if node not in state:
            visit(node)
    return failures


def _split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---\n"):
        return "", text
    end = text.find("\n---", 4)
    if end == -1:
        return "", text
    return text[4:end], text[end + 4:].lstrip("\n")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
