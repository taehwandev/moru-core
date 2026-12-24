from __future__ import annotations

from collections import Counter
import json
import os
from typing import Any

from figma_native_probe import _intern_templates, request as _probe, request_text_rows
from figma_util import extract_text_style, format_number, is_number, normalize_node_id, round_number
from figma_visibility_analysis import VisibilityAnalysis

__all__ = ["LayoutAnalysis"]

_NUMERIC_KEYS = (
    "itemSpacing", "counterAxisSpacing", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft",
    "cornerRadius", "minWidth", "maxWidth", "minHeight", "maxHeight",
)
_ENUM_KEYS = (
    "layoutMode", "primaryAxisAlignItems", "counterAxisAlignItems", "counterAxisAlignContent",
    "layoutWrap", "primaryAxisSizingMode", "counterAxisSizingMode", "layoutPositioning",
)


def _typed_metric(key, value):
    radii = key == "rectangleCornerRadii" and type(value) is list and len(value) == 4
    values = value if radii else (value,)
    if any(type(v) not in (bool, int, float, str, type(None))
           or (type(v) is int and v.bit_length() > 1024)
           or (type(v) is str and len(v) > 1024 * 1024) for v in values):
        return None
    # A boolean, an integer and a float may compare equal in Python.
    return type(value), tuple((type(v), v) for v in values)


def _metric_batch(rows):
    # Avoid interning small requests. Each key and its value take two visits.
    visits = 1 + len(rows)
    for row in rows:
        radii = row.get("rectangleCornerRadii")
        visits += 2 * len(row) + (len(radii) if type(radii) is list else 0)
    if visits <= 32000:
        return rows
    indices, unique, order = {}, [], []
    remaining = 32000 - len(rows) - 5  # envelope, two keys and two lists
    for row in rows:
        signature = []
        for key, value in row.items():
            typed = _typed_metric(key, value)
            if typed is None:
                return rows
            signature.append((key, typed))
        index = indices.setdefault(tuple(signature), len(unique))
        if index == len(unique):
            remaining -= 1 + 2 * len(row) + (4 if type(row.get("rectangleCornerRadii")) is list else 0)
            if remaining < 0:
                return _metric_columns(rows)
            unique.append(row)
        order.append(index)
    return {"templates": unique, "order": order} if len(unique) < len(rows) else rows


def _metric_columns(rows):
    # Distinct combinations can still fit by sharing the field names. Null
    # padding keeps the corner-radius override aligned with its source row.
    keys = dict.fromkeys(key for row in rows for key in row)
    remaining = 32000 - 5 - 2 * len(keys)
    if not keys or len(rows) > 32000:
        return rows
    columns = {key: [] for key in keys}
    paired = "cornerRadius" in keys and "rectangleCornerRadii" in keys
    for row in rows:
        for key, value in row.items():
            remaining -= 1
            if remaining < 0:
                return _metric_dictionaries(rows, keys)
            if key == "rectangleCornerRadii" and type(value) is list:
                remaining -= len(value)
                if remaining < 0:
                    return _metric_dictionaries(rows, keys)
                if len(value) != 4:
                    return rows
                values = value
            else:
                values = (value,)
            if any(type(v) not in (int, float, str, bool, type(None)) for v in values):
                return rows
            columns[key].append(value)
        # Only the two corner fields interact. Keep their samples aligned even
        # when the other distributions can omit missing values independently.
        if paired and ("cornerRadius" in row) != ("rectangleCornerRadii" in row):
            if remaining < 1:
                return _metric_dictionaries(rows, keys)
            columns["rectangleCornerRadii" if "cornerRadius" in row else "cornerRadius"].append(None)
            remaining -= 1
    gaps = sum(len(rows) - len(column) for column in columns.values())
    if gaps > remaining:
        return {"observations": len(rows), "samples": columns}
    if gaps:
        columns = {key: [row.get(key) for row in rows] for key in keys}
    return {"observations": len(rows), "columns": columns}


def _metric_dictionaries(rows, keys):
    """Share independent samples when whole-row combinations do not repeat."""
    remaining, wire, columns = 32000 - 5 - len(rows), 1024 * 1024, {}
    wide = len(rows) * len(keys) > 240000
    for key in dict.fromkeys("cornerRadius" if k == "rectangleCornerRadii" else k for k in keys):
        remaining -= 4  # key, pair, dictionary, packed references
        indices, values, order = {}, [], bytearray()
        corners = key == "cornerRadius"
        for row in rows:
            if key not in row and not (corners and "rectangleCornerRadii" in row):
                continue
            value = row.get(key)
            typed = _typed_metric(key, value)
            if typed is None:
                return rows
            cost = 1
            if corners:
                radii = row.get("rectangleCornerRadii")
                signature = _typed_metric("rectangleCornerRadii", radii)
                if signature is None:
                    return rows
                typed, value = (typed, signature), [value, radii]
                cost = 3 + (4 if type(radii) is list else 0)
            slot = indices.setdefault(typed, len(values))
            if slot == len(values):
                remaining -= cost
                if remaining < 0:
                    return rows
                values.append(value)
            order.extend(slot.to_bytes(2, "big"))
        packed = "!" + order[1::2].hex() if wide and len(values) <= 256 else order.hex()
        wire -= len(packed)
        if wire < 0:
            return rows
        columns[key] = [values, packed]
    return {"observations": len(rows), "dictionaries": columns}


def _restore_metric_groups(groups, selected):
    """Validate each field's complete sample budget before accepting grouped frequencies."""
    if type(groups) is not dict or not groups:
        return None
    totals = {}
    for row in selected:
        radii = row.get("rectangleCornerRadii")
        separate = type(radii) is list and len(radii) == 4
        for key, value in row.items():
            if key == "rectangleCornerRadii":
                key = "cornerRadius"
                weight = sum(map(is_number, radii)) if separate else 0
            elif key == "cornerRadius" and separate:
                continue
            elif key in _NUMERIC_KEYS:
                weight = int(is_number(value))
            else:
                weight = int(type(value) is str and bool(value))
            if weight:
                totals[key] = totals.get(key, 0) + weight
    if totals.keys() != groups.keys():
        return None
    metrics = {}
    for key in (*_NUMERIC_KEYS, *_ENUM_KEYS):
        if key not in groups:
            continue
        remaining = totals[key]
        previous = remaining + 1
        rows, seen = [], set()
        if type(groups[key]) is not list:
            return None
        for group in groups[key]:
            if type(group) is not list or len(group) != 2:
                return None
            count, values = group
            if (type(count) is not int or not 0 < count < previous or type(values) is not list
                    or not values or count * len(values) > remaining):
                return None
            previous = count
            remaining -= count * len(values)
            for value in values:
                if type(value) is not str or not value or value in seen:
                    return None
                seen.add(value)
                rows.append({"value": value, "count": count})
        if remaining:
            return None
        metrics[key] = rows
    return metrics


def _summarize_layout_metrics(nodes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    if (type(nodes) is list and nodes and len(nodes) <= 32000
            and os.environ.get("MORU_LAUNCHER_BACKEND") != "python"
            and all(type(node) is dict for node in nodes)):
        fields = (*_NUMERIC_KEYS, *_ENUM_KEYS, "rectangleCornerRadii")
        selected = [{key: node[key] for key in fields if key in node} for node in nodes]
        batch = _metric_batch(selected)
        receipt = _probe("figma-layout-metrics", batch, __file__)
        if (batch is selected and type(receipt) is dict and set(receipt) == {"metrics"}
                and type(receipt["metrics"]) is dict):
            return receipt["metrics"]
        if (batch is not selected and type(receipt) is dict and type(receipt.get("observations")) is int
                and receipt["observations"] == len(nodes)):
            if set(receipt) == {"metrics_json", "observations"}:
                metrics = _metric_rows(receipt["metrics_json"], len(nodes))
            elif set(receipt) == {"metric_groups", "observations"}:
                metrics = _restore_metric_groups(receipt["metric_groups"], selected)
            else:
                metrics = None
            if metrics:
                return metrics
    return _summarize_layout_metrics_reference(nodes)


def _summarize_layout_metrics_reference(nodes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    numeric_counters: dict[str, Counter[str]] = {key: Counter() for key in _NUMERIC_KEYS}
    enum_counters: dict[str, Counter[str]] = {key: Counter() for key in _ENUM_KEYS}
    for node in nodes:
        radii = node.get("rectangleCornerRadii")
        has_individual_radii = isinstance(radii, list) and len(radii) == 4
        for key in _NUMERIC_KEYS:
            if key == "cornerRadius" and has_individual_radii:
                continue
            value = node.get(key)
            if is_number(value):
                numeric_counters[key][format_number(value)] += 1
        if has_individual_radii:
            for radius in radii:
                if is_number(radius):
                    numeric_counters["cornerRadius"][format_number(radius)] += 1
        for key in _ENUM_KEYS:
            value = node.get(key)
            if isinstance(value, str) and value:
                enum_counters[key][value] += 1
    result: dict[str, list[dict[str, Any]]] = {}
    for key, counter in (*numeric_counters.items(), *enum_counters.items()):
        if counter:
            result[key] = [{"value": value, "count": count} for value, count in counter.most_common()]
    return result


_LAYOUT_FIELDS = (
    "layoutMode", "layoutWrap", "primaryAxisAlignItems", "counterAxisAlignItems", "counterAxisAlignContent",
    "primaryAxisSizingMode", "counterAxisSizingMode", "layoutPositioning", "layoutAlign", "layoutGrow",
    "layoutSizingHorizontal", "layoutSizingVertical", "itemSpacing", "counterAxisSpacing", "paddingTop",
    "paddingRight", "paddingBottom", "paddingLeft", "cornerRadius", "rectangleCornerRadii", "minWidth",
    "maxWidth", "minHeight", "maxHeight", "constraints", "clipsContent", "overflowDirection", "opacity",
    "blendMode", "isMask", "maskType", "rotation", "relativeTransform", "size", "strokeWeight",
    "strokeAlign", "individualStrokeWeights", "strokeDashes", "visible",
)
_LAYOUT_INPUT = frozenset((*_LAYOUT_FIELDS, "id", "name", "type", "absoluteBoundingBox",
                           "absoluteRenderBounds", "componentId", "componentProperties",
                           "background", "backgroundColor", "fills", "strokes"))


_GEOMETRY_KEYS = {
    "absoluteBoundingBox": {"x", "y", "width", "height"},
    "absoluteRenderBounds": {"x", "y", "width", "height"},
    "constraints": {"horizontal", "vertical"},
    "size": {"x", "y"},
    "individualStrokeWeights": {"top", "right", "bottom", "left"},
}


_PAINT_FIELDS = ("background", "backgroundColor", "fills", "strokes")
_PROPERTY_FIELDS = ("componentProperties",)
_SHARED_FIELDS = _PAINT_FIELDS + _PROPERTY_FIELDS


def _layout_visits(value, budget, depth=0):
    """Count nested keys and values only until the ordinary request is full."""
    if type(value) not in (list, dict):
        return 0
    count = len(value) * (2 if type(value) is dict else 1)
    if depth >= 48 or count > budget:
        return budget + 1
    for item in value.values() if type(value) is dict else value:
        count += _layout_visits(item, budget - count, depth + 1)
        if count > budget:
            break
    return count


def _share_layout_fields(nodes, fields):
    # One slot per object in preorder, including overlaps and empty parents.
    stacks = [{k: node[k] for k in fields if k in node} for node in nodes]
    shared = _intern_templates(stacks, charge_repeats=True)
    if shared is None or not any(shared[0][i] and n > 1 for i, n in Counter(shared[1]).items()):
        return None
    for node, stack in zip(nodes, stacks):
        for key in stack:
            del node[key]
    return shared


def _layout_documents(documents, *, fields=_LAYOUT_INPUT):
    if os.environ.get("MORU_LAUNCHER_BACKEND") == "python" or type(documents) is not list:
        return documents
    remaining = 32000
    deep = False
    visits = 1
    ordered = []
    painted = False
    properties = False

    def project(nodes, depth):
        nonlocal remaining, deep, visits, painted, properties
        remaining -= len(nodes)
        visits += len(nodes)
        if depth > 128 or remaining < 0:
            raise ValueError
        # Each children array consumes two levels of the 48-level JSON budget.
        if depth >= 23 and nodes:
            deep = True
        rows = []
        for node in nodes:
            if type(node) is not dict:
                rows.append(node)
                continue
            remaining -= len(node)
            if remaining < 0:
                raise ValueError
            row = {k: v for k, v in node.items() if k in fields}
            if fields is _LAYOUT_INPUT:
                ordered.append(row)
                for key in _SHARED_FIELDS:
                    if key not in row:
                        continue
                    if key == "componentProperties":
                        properties = True
                    else:
                        painted = True
                    if visits <= 32000:
                        visits += _layout_visits(row[key], 32000 - visits)
            if "children" in node:
                children = node["children"]
                row["children"] = project(children, depth + 1) if type(children) is list else children
            # A mapping's own visit is included in the outer value count.
            if fields is _LAYOUT_INPUT:
                for key in _GEOMETRY_KEYS:
                    if type(row.get(key)) is dict:
                        visits += 2 * len(row[key])
            visits += 2 * len(row)
            rows.append(row)
        return rows

    try:
        rows = project(documents, 0)
        if (painted or properties) and visits > 32000:
            # Instances can share properties even when every paint differs.
            packet = {}
            if painted:
                paints = _share_layout_fields(ordered, _PAINT_FIELDS)
                if paints:
                    packet["paintRows"], packet["paintOrder"] = paints
            if properties:
                props = _share_layout_fields(ordered, _PROPERTY_FIELDS)
                if props:
                    packet["propertyRows"], packet["propertyOrder"] = props
            if packet:
                key = "propertyForest" if "propertyRows" in packet else "paintForest"
                packet[key] = _layout_preorder(rows, share_fields=True, geometry=True)
                return packet
        if deep or visits > 32000:
            return _layout_preorder(rows, share_fields=visits > 32000, geometry=fields is _LAYOUT_INPUT)
        return rows
    except (ValueError, RecursionError):
        return documents


def _layout_preorder(rows, *, share_fields=False, geometry=False):
    """Consume projected copies only. Null slots preserve original source paths."""
    pending = list(reversed(rows))
    records = []
    shapes = {}
    while pending:
        node = pending.pop()
        if type(node) is not dict:
            if isinstance(node, dict):
                raise ValueError
            records.append([0, None])
            continue
        children = node.pop("children", [])
        if type(children) is not list:
            raise ValueError
        if share_fields:
            keys, cells = [], []
            for key, value in node.items():
                # Blueprint callers share whole instances and only read width and height.
                allowed = geometry and _GEOMETRY_KEYS.get(key)
                if (allowed and type(value) is dict and 0 < len(value) <= len(allowed)
                        and all(type(k) is str and k in allowed for k in value)):
                    keys.append((key, *value))
                    cells.append(list(value.values()))
                else:
                    keys.append(key)
                    cells.append(value)
            slot = shapes.setdefault(tuple(keys), len(shapes))
            records.append([len(children), slot, *cells])
        else:
            records.append([len(children), node])
        pending.extend(reversed(children))
    if shapes:
        fields = [[list(k) if type(k) is tuple else k for k in keys] for keys in shapes]
        return {"roots": len(rows), "preorder": records, "shapes": fields}
    return {"roots": len(rows), "preorder": records}


def _summarize_layout_nodes(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if type(documents) is list and documents:
        receipt = _probe("figma-layout-nodes", _layout_documents(documents), __file__)
        if type(receipt) is dict and set(receipt) == {"layout_nodes_json"} and type(receipt["layout_nodes_json"]) is str:
            try:
                entries = json.loads(receipt["layout_nodes_json"])
            except (ValueError, RecursionError):
                pass
            else:
                if type(entries) is list and all(type(entry) is dict for entry in entries):
                    return entries
    return _summarize_layout_nodes_reference(documents)


def _layout_inventory(documents: list[dict[str, Any]], *, source_paths=None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows, inventory, paths, _ = _layout_snapshot(documents, source_paths is not None, False)
    if source_paths is not None:
        source_paths.extend(paths)
    return rows, inventory


def _metric_rows(encoded, rendered_count):
    if type(encoded) is not str:
        return None
    try:
        metrics = json.loads(encoded)
    except (ValueError, RecursionError):
        return None
    if type(metrics) is not dict or not metrics.keys() <= set(_NUMERIC_KEYS + _ENUM_KEYS):
        return None
    for key, rows in metrics.items():
        if type(rows) is not list or not rows:
            return None
        budget = rendered_count * (4 if key == "cornerRadius" else 1)
        seen = set()
        previous = budget
        for row in rows:
            if (type(row) is not dict or set(row) != {"value", "count"}
                    or type(row["value"]) is not str or row["value"] in seen
                    or type(row["count"]) is not int or not 0 < row["count"] <= min(previous, budget)):
                return None
            previous = row["count"]
            budget -= previous
            seen.add(row["value"])
    return metrics


def _layout_snapshot(documents, with_paths=True, with_metrics=True):
    request = {"documents": _layout_documents(documents)}
    keys = {"layout_nodes_json", "inventory_json"}
    if with_paths:
        request["sourcePaths"] = True
    if with_metrics:
        request["includeMetrics"] = True
    receipt = _probe("figma-layout-nodes", request, __file__) if documents else None
    if type(receipt) is dict:
        if with_paths and "source_paths_json" in receipt:
            keys.add("source_paths_json")
        if with_metrics and "identified_metrics_json" in receipt:
            keys.add("identified_metrics_json")
        elif with_metrics and "metrics_json" in receipt:
            keys.add("metrics_json")
    if (type(receipt) is dict and set(receipt) == keys
            and all(type(value) is str for value in receipt.values())):
        try:
            rows = json.loads(receipt["layout_nodes_json"])
            inventory = json.loads(receipt["inventory_json"])
        except (ValueError, RecursionError):
            pass
        else:
            if (type(rows) is list and all(type(row) is dict for row in rows)
                    and type(inventory) is dict and set(inventory) == {"renderedNodeIds", "excludedNodes"}
                    and type(inventory["renderedNodeIds"]) is list and type(inventory["excludedNodes"]) is list
                    and all(type(key) is str for key in inventory["renderedNodeIds"])
                    and all(type(row) is dict for row in inventory["excludedNodes"])
                    and all(type(row.get("id")) is str for row in rows)
                    and sum(bool(row["id"]) for row in rows)
                    == len(inventory["renderedNodeIds"]) + len(inventory["excludedNodes"])):
                paths = []
                if "source_paths_json" in keys:
                    try:
                        paths = json.loads(receipt["source_paths_json"])
                    except (ValueError, RecursionError):
                        paths = None
                    if type(paths) is not list or len(paths) != len(rows):
                        paths = []
                anonymous = len(rows) > len(inventory["renderedNodeIds"]) + len(inventory["excludedNodes"])
                metric_key = "identified_metrics_json" if anonymous else "metrics_json"
                metrics = _metric_rows(receipt.get(metric_key), len(inventory["renderedNodeIds"]))
                return rows, inventory, paths, metrics
    rows = _summarize_layout_nodes(documents)
    return rows, VisibilityAnalysis.build_inventory(rows), [], None


def _summarize_layout_nodes_reference(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten layout trees once even when fetched roots overlap."""
    result: list[dict[str, Any]] = []
    seen_node_ids: set[str] = set()
    entry_by_id: dict[str, dict[str, Any]] = {}

    def walk(
        node: Any,
        parent_id: str | None,
        depth: int,
        ancestor_reasons: list[str],
    ) -> None:
        if not isinstance(node, dict):
            return
        node_id = normalize_node_id(str(node.get("id", "")))
        duplicate = bool(node_id and node_id in seen_node_ids)
        if node_id and not duplicate:
            seen_node_ids.add(node_id)
        own_reasons = VisibilityAnalysis.own_reasons(node)
        visibility_reasons = [*ancestor_reasons, *own_reasons]
        if duplicate and node_id and visibility_reasons:
            entry = entry_by_id[node_id]
            merged_reasons = list(
                dict.fromkeys([*entry.get("visibilityReasons", []), *visibility_reasons])
            )
            entry["effectiveVisible"] = False
            entry["visibilityReasons"] = merged_reasons
        elif not duplicate:
            entry = _layout_node_entry(
                node,
                parent_id,
                depth,
                visibility_reasons,
            )
            if entry:
                result.append(entry)
                if node_id:
                    entry_by_id[node_id] = entry
        current_id = node_id or parent_id
        child_reasons = [
            *ancestor_reasons,
            *(VisibilityAnalysis.ancestor_reasons(node, node_id) if own_reasons else []),
        ]
        for child in node.get("children", []) or []:
            walk(child, current_id, depth + 1, child_reasons)

    for document in documents:
        walk(document, None, 0, [])
    return result


def _layout_node_entry(
    node: dict[str, Any],
    parent_id: str | None,
    depth: int,
    visibility_reasons: list[str],
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": normalize_node_id(str(node.get("id", ""))),
        "name": node.get("name", ""),
        "type": node.get("type", ""),
        "parentId": parent_id,
        "depth": depth,
        "effectiveVisible": not visibility_reasons,
    }
    if visibility_reasons:
        entry["visibilityReasons"] = visibility_reasons
    bounds = _rounded_mapping(node.get("absoluteBoundingBox"))
    if bounds:
        entry["absoluteBoundingBox"] = bounds
    render_bounds = _rounded_mapping(node.get("absoluteRenderBounds"))
    if render_bounds:
        entry["absoluteRenderBounds"] = render_bounds
    for field in _LAYOUT_FIELDS:
        if field in node:
            entry[field] = _round_layout_value(node[field])
    component_id = node.get("componentId")
    if isinstance(component_id, str) and component_id:
        entry["componentId"] = normalize_node_id(component_id)
    component_properties = _flatten_component_properties(node.get("componentProperties"))
    if component_properties:
        entry["componentProperties"] = component_properties
    rendered_paints = VisibilityAnalysis.rendered_paints(node)
    if rendered_paints:
        entry["renderedPaints"] = rendered_paints
    return entry if len(entry) > 5 else {}


def _flatten_component_properties(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {
        str(name): prop.get("value")
        for name, prop in value.items()
        if isinstance(prop, dict)
    }


def _round_layout_value(value: Any) -> Any:
    if is_number(value):
        return round_number(value)
    if isinstance(value, dict):
        return _rounded_mapping(value)
    if isinstance(value, list):
        return [_round_layout_value(item) for item in value]
    return value


def _rounded_mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {str(key): _round_layout_value(child) for key, child in value.items()}


def _summarize_text_runs(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = request_text_rows("figma-text-runs", nodes, __file__)
    return _summarize_text_runs_reference(nodes) if rows is None else rows


def _summarize_text_runs_reference(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for node in nodes:
        if node.get("type") != "TEXT":
            continue
        characters = str(node.get("characters", ""))
        overrides = node.get("characterStyleOverrides")
        override_table = node.get("styleOverrideTable")
        base_style = node.get("style")
        if not characters or not isinstance(overrides, list) or not isinstance(override_table, dict):
            continue
        if not isinstance(base_style, dict):
            base_style = {}
        run_start = 0
        current_override = overrides[0] if overrides else None
        for index, override_id in enumerate(overrides[1:], start=1):
            if override_id != current_override:
                _append_text_run(result, node, characters, base_style, override_table, run_start, index, current_override)
                run_start = index
                current_override = override_id
        _append_text_run(
            result, node, characters, base_style, override_table, run_start,
            min(len(overrides), len(characters)), current_override,
        )
    return result


def _append_text_run(
    result: list[dict[str, Any]],
    node: dict[str, Any],
    characters: str,
    base_style: dict[str, Any],
    override_table: dict[str, Any],
    start: int,
    end: int,
    override_id: Any,
) -> None:
    if end <= start or override_id in (None, 0, "0"):
        return
    override = override_table.get(str(override_id))
    if not isinstance(override, dict):
        return
    result.append(
        {
            "nodeId": normalize_node_id(str(node.get("id", ""))),
            "nodeName": node.get("name", ""),
            "range": {"start": start, "end": end},
            "text": characters[start:end],
            "overrideId": str(override_id),
            "resolvedStyle": extract_text_style({**base_style, **override}),
        }
    )


class LayoutAnalysis:
    """Layout metrics, flattened nodes, and text-run analysis family."""

    build_implementation_inventory = staticmethod(VisibilityAnalysis.build_inventory)
    summarize_layout_metrics = staticmethod(_summarize_layout_metrics)
    layout_inventory = staticmethod(_layout_inventory)
    layout_snapshot = staticmethod(_layout_snapshot)
    summarize_layout_nodes = staticmethod(_summarize_layout_nodes)
    summarize_text_runs = staticmethod(_summarize_text_runs)
