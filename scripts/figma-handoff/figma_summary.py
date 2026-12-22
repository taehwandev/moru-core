from __future__ import annotations

import datetime as dt
import json
from typing import Any

from figma_asset_analysis import AssetAnalysis, _native_asset_candidates, _split_asset_context
from figma_color_analysis import ColorAnalysis
from figma_component_analysis import ComponentAnalysis
from figma_interaction_analysis import _interaction_plan, _restore_interactions, summarize_flow_interactions
from figma_layout_analysis import LayoutAnalysis
from figma_native_probe import bundle_projection, request as _probe
from figma_style_parse import StyleParser
from figma_util import iter_nodes, normalize_node_id, round_number
from figma_variable_parse import parse_variables

__all__ = ["build_summary"]


def build_summary(
    file_key: str,
    start_node_id: str,
    source_url: str | None,
    node_documents: dict[str, dict[str, Any]],
    flow_edges: list[dict[str, str]],
    image_paths: dict[str, str],
    named_styles: dict[str, Any],
    style_node_details: dict[str, dict[str, Any]],
    variables: dict[str, Any],
    file_styles: dict[str, dict[str, Any]],
    warnings: list[str],
    component_index: dict[str, Any] | None = None,
) -> dict[str, Any]:
    screens = _screen_rows(node_documents, image_paths)

    parsed_variables = parse_variables(variables)
    documents = list(node_documents.values())
    layout_nodes, implementation_inventory, source_paths, metrics = LayoutAnalysis.layout_snapshot(documents)
    rendered_node_ids = set(implementation_inventory["renderedNodeIds"])
    indexed = _layout_sources(documents, source_paths, layout_nodes, rendered_node_ids)
    implementation_nodes, node_names = indexed if indexed is not None else _summary_index(node_documents, rendered_node_ids)
    interactions, visible_edges = _flow_links(
        implementation_nodes, flow_edges, node_names, rendered_node_ids,
    )
    components, component_labels = ComponentAnalysis.catalog(
        node_documents,
        component_index,
        rendered_node_ids,
    )
    if component_labels is None:
        component_labels = _component_labels(components)
    asset_candidates, inventory = _asset_candidates_with_fallback(
        implementation_nodes,
        node_documents,
        component_labels,
    )
    summary = {
        "schemaVersion": 4,
        "meta": {
            "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "fileKey": file_key,
            "startNodeId": start_node_id,
            "sourceUrl": source_url,
        },
        "screens": screens,
        "flowEdges": visible_edges,
        "flowInteractions": interactions,
        "designTokens": {
            **_named_style_groups(named_styles, style_node_details),
            "variables": parsed_variables,
        },
        "referencedStyles": StyleParser.build_referenced_styles(file_styles, node_documents),
        "components": components,
        "componentBlueprints": ComponentAnalysis.summarize_component_blueprints(
            node_documents,
            components,
            asset_candidates=asset_candidates,
            included_node_ids=rendered_node_ids,
        ),
    }
    colors, gradients, effects = ColorAnalysis.summarize_paint_effect_candidates(implementation_nodes, parsed_variables)
    text_styles, text_runs = _summary_text_rows(implementation_nodes)
    summary.update({
        "colors": colors,
        "gradients": gradients,
        "textStyles": text_styles,
        "textRuns": text_runs,
        "effects": ColorAnalysis.summarize_effects(implementation_nodes) if effects is None else effects,
        "layoutMetrics": metrics if indexed is not None and metrics is not None
        else LayoutAnalysis.summarize_layout_metrics(implementation_nodes),
        "layoutNodes": layout_nodes,
        "implementationInventory": implementation_inventory,
        "assetCandidates": asset_candidates,
        "assetInventory": inventory,
        "warnings": warnings,
    })
    return summary


def _summary_text_rows(nodes):
    fields = ("type", "id", "name", "characters", "style", "styleOverrideTable", "characterStyleOverrides")
    selected = [{key: node[key] for key in fields if key in node}
                for node in nodes if node.get("type") == "TEXT"] if len(nodes) <= 32000 else []
    receipt = _probe("figma-text-styles", {"nodes": selected}, __file__) if selected else None
    styles = runs = None
    if type(receipt) is dict and set(receipt) == {"rows_json", "runs_json"}:
        styles = _text_section(receipt["rows_json"], ("count", "samples"))
        runs = _text_section(receipt["runs_json"], ("nodeId", "range", "text", "overrideId", "resolvedStyle"))
    if styles is None:
        styles = ColorAnalysis.summarize_text_styles(nodes)
    if runs is None:
        runs = LayoutAnalysis.summarize_text_runs(nodes)
    return styles, runs


def _text_section(encoded, required):
    if type(encoded) is not str:
        return None
    try:
        rows = json.loads(encoded)
    except (ValueError, RecursionError):
        return None
    if type(rows) is list and all(type(row) is dict and all(key in row for key in required) for row in rows):
        return rows
    return None


def _named_style_groups(named_styles, documents):
    meta = named_styles.get("meta", {})
    styles = meta.get("styles", [])
    keys = ("colorStyles", "textStyles", "effectStyles")
    if type(styles) is list and not styles:
        return {key: [] for key in keys}
    if (type(styles) is list and type(documents) is dict
            and all(type(row) is dict for row in styles)
            and all(type(doc) is dict for doc in documents.values())):
        fields = ("style_type", "node_id", "key", "name", "description")
        selected = []
        counts = dict.fromkeys(("FILL", "TEXT", "EFFECT"), 0)
        for row in styles:
            kind = row.get("style_type")
            if type(kind) is str and kind in counts:
                counts[kind] += 1
                selected.append({k: row[k] for k in fields if k in row})
        details = {key: {k: doc[k] for k in ("fills", "style", "effects") if k in doc}
                   for key, doc in documents.items()}
        groups = bundle_projection("named-style-groups", [selected, details], __file__)
        if type(groups) is list and len(groups) == len(keys):
            required = ({"hexValues", "gradientValues"}, {"fontFamily", "fontSize"}, {"effects"})
            if all(type(rows) is list and len(rows) == count
                   and all(type(row) is dict and type(row.get("nodeId")) is str
                           and {"key", "name", "description"} <= row.keys()
                           and fields <= row.keys() for row in rows)
                   for rows, count, fields in zip(groups, counts.values(), required)):
                return dict(zip(keys, groups))
    return {
        "colorStyles": StyleParser.parse_named_color_styles(named_styles, documents),
        "textStyles": StyleParser.parse_named_text_styles(named_styles, documents),
        "effectStyles": StyleParser.parse_named_effect_styles(named_styles, documents),
    }


def _layout_sources(documents, paths, rows, rendered):
    if not paths or len(paths) != len(rows):
        return None
    selected, names = [], {}
    previous = []
    for path, row in zip(paths, rows):
        if (type(path) is not list or not 1 <= len(path) <= 129
                or any(type(index) is not int or index < 0 for index in path)
                or path <= previous or type(row.get("depth")) is not int or len(path) != row["depth"] + 1):
            return None
        previous = path
        children = documents
        for index in path:
            if type(children) is not list or index >= len(children) or type(children[index]) is not dict:
                return None
            node = children[index]
            children = node.get("children")
        key = row.get("id")
        raw = node.get("id", "")
        if type(key) is not str or type(raw) is not str or key in names:
            return None
        if raw != key and normalize_node_id(raw) != key:
            return None
        if not key:
            continue
        names[key] = str(node.get("name", ""))
        if key in rendered:
            selected.append(node)
    return (selected, names) if rendered <= names.keys() else None


def _bind_index_flags(rows, nodes, rendered):
    if (len(rows) != 3 or type(rows[1]) is not str or len(rows[1]) != len(nodes)
            or type(rows[2]) is not list or len(rows[2]) > len(nodes)):
        return None
    changes = {}
    previous = -1
    for pair in rows[2]:
        if (type(pair) is not list or len(pair) != 2 or type(pair[0]) is not int
                or not previous < pair[0] < len(nodes) or type(pair[1]) is not str):
            return None
        previous = pair[0]
        changes[previous] = pair[1]
    selected, names = [], {}
    for i, (node, state) in enumerate(zip(nodes, rows[1])):
        raw = node.get("id", "")
        if type(raw) is not str:
            return None
        key = changes.get(i, raw)
        if "%" in raw or "-" in raw or raw.strip() != raw:
            if key != normalize_node_id(raw):
                return None
        elif i in changes:
            return None
        if state == "-":
            if key and key not in names:
                return None
            continue
        if not key or key in names or state != ("v" if key in rendered else "h"):
            return None
        if state == "v":
            selected.append(node)
        names[key] = str(node.get("name", ""))
    return selected, names


def _summary_index(documents, rendered):
    nodes = [node for document in documents.values() for node in iter_nodes(document)]
    rows = bundle_projection("summary-index", [[node.get("id", "") for node in nodes], list(rendered)], __file__)
    if rows and rows[0] == "index-flags":
        bound = _bind_index_flags(rows, nodes, rendered)
        if bound is not None:
            return bound
    elif rows:
        selected, names = [], {}
        previous = -1
        for row in rows:
            if (type(row) is not list or len(row) != 3 or type(row[2]) is not bool or type(row[0]) is not int
                    or not previous < row[0] < len(nodes) or type(row[1]) is not str
                    or not row[1] or row[1] in names):
                break
            previous, key, visible = row
            if visible:
                selected.append(nodes[previous])
            names[key] = str(nodes[previous].get("name", ""))
        else:
            return selected, names
    unique = {}
    for node in nodes:
        node_id = normalize_node_id(str(node.get("id", "")))
        if node_id:
            unique.setdefault(node_id, node)
    visible = [node for key, node in unique.items() if key in rendered]
    names = {key: str(node.get("name", "")) for key, node in unique.items() if node.get("id")}
    return visible, names


def _screen_slots(documents, images):
    # A screen-cells entry alone visits its key, list and four values. Only
    # switch once those visits would exceed the existing writer budget.
    if type(images) is not dict or 6 * len(documents) <= 32000:
        return None
    remaining = 32000 - 7 - 2 * len(documents) - len(images)
    if remaining < 3 or not all(type(key) is str for key in images):
        return None
    indices, table, slots = {}, [], {}
    for key, doc in documents.items():
        bounds = doc.get("absoluteBoundingBox") or {}
        if type(key) is not str or type(bounds) is not dict:
            return None
        pair = [bounds.get("width"), bounds.get("height")]
        if any(type(n) not in (int, float, bool, type(None)) for n in pair):
            return None
        pair = [None if type(n) is bool else n for n in pair]
        # Preserve distinctions such as 2 (integer) and 2.0 (binary64).
        slot = indices.setdefault(tuple((type(n), n) for n in pair), len(table))
        if slot == len(table):
            remaining -= 3
            if remaining < 0:
                return None
            table.append(pair)
        slots[key] = slot
    return ["screen-slots", table, slots, list(images)] if len(table) < len(slots) else None


def _restore_screens(packet, result, documents, images):
    tag, table, slots, paths = packet
    if type(result) is not list or len(result) != 3 or result[0] != tag:
        return None
    _, sizes, order = result
    if (type(sizes) is not list or len(sizes) != len(table)
            or type(order) is not list or len(order) != len(documents)):
        return None
    for raw, size in zip(table, sizes):
        if type(size) is not list or len(size) != 2:
            return None
        # Verify each distinct result once, including ties, numeric types
        # and signed zero. A tolerance cannot distinguish the two tie cases.
        for before, after in zip(raw, size):
            expected = round_number(before)
            if type(after) is not type(expected) or repr(after) != repr(expected):
                return None
    rows = []
    for (key, doc), entry in zip(documents.items(), order):
        if type(entry) is not list or len(entry) != 2:
            return None
        slot, image = entry
        if type(slot) is not int or slot != slots[key]:
            return None
        if image is None:
            if key in images:
                return None
            path = None
        elif type(image) is int and 0 <= image < len(paths) and paths[image] == key:
            path = images[paths[image]]
        else:
            return None
        width, height = sizes[slot]
        rows.append(dict(id=key, name=doc.get("name", ""), type=doc.get("type", ""),
                         width=width, height=height, imagePath=path))
    return rows


def _screen_rows(documents, image_paths):
    if not documents:
        return []
    fields = ("id", "name", "type", "width", "height", "imagePath")
    metadata = {
        node_id: {key: document[key] for key in ("name", "type", "absoluteBoundingBox") if key in document}
        for node_id, document in documents.items()
    }
    packet = _screen_slots(metadata, image_paths)
    native = bundle_projection("screen-rows", packet or [metadata, image_paths], __file__)
    if packet is not None:
        native = _restore_screens(packet, native, metadata, image_paths)
    if (native is not None and len(native) == len(documents)
            and all(type(row) is dict and tuple(row) == fields and row["id"] == node_id
                    and all(row[k] is None or type(row[k]) in (int, float) for k in ("width", "height"))
                    for row, node_id in zip(native, documents))):
        return native
    dimensions = _screen_dimensions(documents)
    return [
        dict(zip(fields, (node_id, document.get("name", ""), document.get("type", ""),
                          *dimensions[node_id], image_paths.get(node_id))))
        for node_id, document in documents.items()
    ]


def _selected_links(rows, mask, edges, names):
    linked = visible = None
    fields = {"fromNodeId", "fromName", "triggerType", "actionType", "navigation", "toNodeId",
              "destinationSource", "transition", "rawTrigger", "rawAction", "toName"}
    if type(rows) is list and all(
        type(row) is dict and row.keys() == fields and row["toName"] == ""
        and type(row["fromNodeId"]) is str and type(row["transition"]) is dict
        and type(row["toNodeId"]) in (str, type(None)) for row in rows
    ):
        linked = [{**row, "toName": names.get(row["toNodeId"], "")} for row in rows]
    if type(mask) is str and len(mask) == len(edges) and set(mask) <= {"0", "1"}:
        decisions, selected = {}, []
        for edge, bit in zip(edges, mask):
            if type(edge) is not dict:
                return linked, None
            source = edge.get("fromNodeId", "")
            if type(source) is not str or decisions.setdefault(source, bit) != bit:
                return linked, None
            if bit == "1":
                if "toNodeId" not in edge:
                    return linked, None
                selected.append(edge)
        visible = [{**edge, "toName": names.get(edge["toNodeId"], "")} for edge in selected]
    return linked, visible


def _flow_links(nodes, edges, names, rendered):
    fields = ("id", "name", "transitionNodeID", "transitionDuration", "transitionEasing", "interactions")
    sources = [{key: node[key] for key in fields if key in node}
               for node in nodes if node.get("transitionNodeID") or node.get("interactions")]
    if not sources and not edges:
        return [], []
    native = bundle_projection("prototype-links", [sources, edges, names, list(rendered)], __file__)
    if type(native) is list and len(native) == 3 and native[0] in (
            "prototype-selection", "prototype-indexed", "prototype-plan"):
        rows = native[1]
        if native[0] == "prototype-indexed":
            rows = _restore_interactions(rows, sources)
        elif native[0] == "prototype-plan":
            rows = _interaction_plan(rows, sources)
            # Unprojected requests may include malformed triggers. The
            # reference visitor substitutes an empty object for these.
            if rows is not None and any(
                type(group.get("trigger", {})) is not dict
                for node in sources for group in node.get("interactions", [])
            ):
                rows = None
            if rows is not None:
                for row in rows:
                    row["toName"] = ""
        linked, visible = _selected_links(rows, native[2], edges, names)
    else:
        linked, visible = native if type(native) is list and len(native) == 2 else (None, None)

    def valid(rows):
        return type(rows) is list and all(type(row) is dict and type(row.get("toName")) is str for row in rows)

    def valid_interaction(row):
        return (type(row.get("fromNodeId")) is str and "toNodeId" in row
                and type(row["toNodeId"]) in (str, type(None))
                and row["toName"] == names.get(row["toNodeId"], ""))

    if not valid(linked) or bool(sources) != bool(linked) or not all(map(valid_interaction, linked)):
        interactions = summarize_flow_interactions(nodes)
        linked = [{**row, "toName": names.get(row.get("toNodeId", ""), "")} for row in interactions]
    if not valid(visible) or len(visible) > len(edges):
        visible = [
            {**edge, "toName": names.get(edge["toNodeId"], "")}
            for edge in edges
            if normalize_node_id(str(edge.get("fromNodeId", ""))) in rendered
        ]
    return linked, visible


def _component_labels(components):
    pairs = bundle_projection("component-labels", components, __file__)
    if _string_pairs(pairs) and len(pairs) == len(components):
        return dict(pairs)
    return {row["componentId"]: row.get("componentSetName") or row.get("name") or "" for row in components}


def _string_pairs(rows):
    return rows is not None and all(
        type(row) is list and len(row) == 2 and all(type(value) is str for value in row) for row in rows
    )


def _screen_dimensions(node_documents):
    pairs = []
    for document in node_documents.values():
        bounds = document.get("absoluteBoundingBox") or {}
        pairs.append([bounds.get("width"), bounds.get("height")])
    if not pairs:
        return {}
    receipt = _probe("figma-screen-dimensions", pairs, __file__)
    encoded = receipt.get("dimensions_json") if type(receipt) is dict else None
    if type(encoded) is str:
        try:
            rows = json.loads(encoded)
        except (ValueError, RecursionError):
            rows = None
        if (
            type(rows) is list and len(rows) == len(pairs)
            and all(type(row) is list and len(row) == 2
                    and all(value is None or type(value) in (int, float) for value in row)
                    for row in rows)
        ):
            return dict(zip(node_documents, rows))
    return {key: (round_number(width), round_number(height))
            for key, (width, height) in zip(node_documents, pairs)}


def _asset_candidates_with_fallback(
    all_nodes: list[dict[str, Any]],
    node_documents: dict[str, dict[str, Any]],
    component_labels: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict]]:
    candidates = inventory = prepared = None
    if type(node_documents) is dict:
        candidates, inventory = _native_asset_candidates(all_nodes, documents=node_documents, component_labels=component_labels)
        if candidates is None:
            candidates, prepared = _split_asset_context(all_nodes, node_documents, component_labels)
    if candidates is None:
        candidates = _asset_candidates_with_fallback_reference(
            all_nodes, node_documents, component_labels, prepared=prepared)
    if inventory is None:
        inventory = AssetAnalysis.build_asset_inventory(candidates)
    return candidates, inventory


def _asset_candidates_with_fallback_reference(
    all_nodes: list[dict[str, Any]],
    node_documents: dict[str, dict[str, Any]],
    component_labels: dict[str, str] | None = None,
    *,
    prepared: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    component_labels = component_labels or {}
    parent_by_id: dict[str, str | None] = {}
    name_by_id: dict[str, str] = {}
    component_by_id: dict[str, str] = {}

    def walk(node: dict[str, Any], parent_id: str | None) -> None:
        node_id = normalize_node_id(str(node.get("id", "")))
        current_id = node_id or parent_id
        if node_id and node_id not in parent_by_id:
            parent_by_id[node_id] = parent_id
            name_by_id[node_id] = str(node.get("name", ""))
            component_id = node.get("componentId")
            if isinstance(component_id, str) and component_id:
                component_by_id[node_id] = normalize_node_id(component_id)
        for child in node.get("children", []) or []:
            if isinstance(child, dict):
                walk(child, current_id)

    for document in node_documents.values():
        walk(document, None)

    def nearest_component_name(candidate_id: str) -> str:
        cursor: str | None = candidate_id
        depth = 0
        while cursor is not None and depth < 8:
            component_id = component_by_id.get(cursor)
            if component_id:
                return component_labels.get(component_id, "")
            cursor = parent_by_id.get(cursor)
            depth += 1
        return ""

    screen_ids = set(node_documents.keys())
    candidates = AssetAnalysis.summarize_asset_candidates(all_nodes) if prepared is None else prepared
    for candidate in candidates:
        candidate_id = candidate.get("id", "")
        chain: list[dict[str, str]] = []
        cursor = parent_by_id.get(candidate_id)
        depth = 0
        while cursor is not None and depth < 3:
            if cursor not in screen_ids:
                chain.append({"id": cursor, "name": name_by_id.get(cursor, cursor)})
            cursor = parent_by_id.get(cursor)
            depth += 1
        if chain:
            candidate["renderFallbackIds"] = chain
        nearest_name = nearest_component_name(candidate_id)
        if nearest_name:
            candidate["nearestComponentName"] = nearest_name
    return candidates
