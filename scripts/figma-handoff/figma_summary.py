from __future__ import annotations

import datetime as dt
import json
from typing import Any

from figma_asset_analysis import AssetAnalysis, _native_asset_candidates
from figma_color_analysis import ColorAnalysis
from figma_component_analysis import ComponentAnalysis
from figma_interaction_analysis import summarize_flow_interactions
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


def _summary_index(documents, rendered):
    nodes = [node for document in documents.values() for node in iter_nodes(document)]
    rows = bundle_projection("summary-index", [[node.get("id", "") for node in nodes], list(rendered)], __file__)
    if rows:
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


def _screen_rows(documents, image_paths):
    if not documents:
        return []
    fields = ("id", "name", "type", "width", "height", "imagePath")
    metadata = {
        node_id: {key: document[key] for key in ("name", "type", "absoluteBoundingBox") if key in document}
        for node_id, document in documents.items()
    }
    native = bundle_projection("screen-rows", [metadata, image_paths], __file__)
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


def _restore_interactions(rows, sources):
    """Accept only a complete in-order plan before attaching original objects."""
    if type(rows) is not list:
        return None
    restored = []
    for n, node in enumerate(sources):
        groups = node.get("interactions", [])
        if type(groups) is not list:
            return None
        for i, group in enumerate(groups or [{}], start=1 if groups else 0):
            if type(group) is not dict:
                return None
            trigger = group.get("trigger", {}) if i else None
            actions = group.get("actions", [])
            if type(actions) is not list:
                return None
            for a, action in enumerate(actions or [None], start=1 if actions else 0):
                if len(restored) >= len(rows):
                    return None
                entry = rows[len(restored)]
                if type(entry) is not list or len(entry) != 2:
                    return None
                slot, result = entry
                if (type(slot) is not list or slot != [n, i, a] or any(type(x) is not int for x in slot)
                        or type(result) is not dict or set(result) != {
                            "fromNodeId", "triggerType", "actionType", "navigation", "toNodeId",
                            "destinationSource", "transition"}):
                    return None
                restored.append({"fromNodeId": result["fromNodeId"], "fromName": str(node.get("name", "")),
                                 **result, "rawTrigger": trigger, "rawAction": action, "toName": ""})
    return restored if len(restored) == len(rows) else None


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
        selected = [edge for edge, bit in zip(edges, mask) if bit == "1"]
        if all(type(edge) is dict and "toNodeId" in edge for edge in selected):
            visible = [{**edge, "toName": names.get(edge["toNodeId"], "")} for edge in selected]
    return linked, visible


def _flow_links(nodes, edges, names, rendered):
    fields = ("id", "name", "transitionNodeID", "transitionDuration", "transitionEasing", "interactions")
    sources = [{key: node[key] for key in fields if key in node}
               for node in nodes if node.get("transitionNodeID") or node.get("interactions")]
    if not sources and not edges:
        return [], []
    native = bundle_projection("prototype-links", [sources, edges, names, list(rendered)], __file__)
    if type(native) is list and len(native) == 3 and native[0] in ("prototype-selection", "prototype-indexed"):
        rows = _restore_interactions(native[1], sources) if native[0] == "prototype-indexed" else native[1]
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
    candidates = inventory = None
    if type(node_documents) is dict:
        candidates, inventory = _native_asset_candidates(all_nodes, documents=node_documents, component_labels=component_labels)
    if candidates is None:
        candidates = _asset_candidates_with_fallback_reference(all_nodes, node_documents, component_labels)
    if inventory is None:
        inventory = AssetAnalysis.build_asset_inventory(candidates)
    return candidates, inventory


def _asset_candidates_with_fallback_reference(
    all_nodes: list[dict[str, Any]],
    node_documents: dict[str, dict[str, Any]],
    component_labels: dict[str, str] | None = None,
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
    candidates = AssetAnalysis.summarize_asset_candidates(all_nodes)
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
