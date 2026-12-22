"""Optional source- and interpreter-bound bridge for the offline Figma validator.

Owner: local Figma validation probes. Allowed: stdlib and the adjacent checkout's
native transport. Forbidden: writes, network and Figma provider operations.
"""
from __future__ import annotations

import importlib.util
import io
import json
import math
import os
from pathlib import Path
import sys


def _summary_text(summary):
    # ensure_ascii makes each output character exactly one transport byte.
    limit = 1024 * 1024
    output = io.StringIO()
    visits_left = 32000

    def append(text):
        if output.tell() + len(text) > limit:
            return False
        output.write(text)
        return True

    def write_string(value):
        # Even an unescaped string needs two quotes. Encode in fixed chunks so
        # an escape-heavy input cannot allocate its full expansion before rejection.
        if len(value) + 2 > limit - output.tell():
            return False
        output.write('"')
        for start in range(0, len(value), 4096):
            escaped = json.dumps(value[start:start + 4096], ensure_ascii=True)
            if not append(escaped[1:-1]):
                return False
        return append('"')

    def write(value, depth):
        nonlocal visits_left
        visits_left -= 1
        if depth > 48 or visits_left < 0:
            return False
        kind = type(value)
        if kind is str:
            return write_string(value)
        if value is None or kind is bool or kind is float or kind is int:
            if kind is float and not math.isfinite(value):
                return False
            if kind is int and value.bit_length() > 1024:
                return False
            return append(json.dumps(value, allow_nan=False))
        if kind is not list and kind is not dict:
            return False
        if len(value) > visits_left or not append("[" if kind is list else "{"):
            return False
        entries = value.items() if kind is dict else value
        for index, item in enumerate(entries):
            if index and not append(","):
                return False
            if kind is dict:
                key, item = item
                if type(key) is not str or not write(key, depth + 1) or not append(":"):
                    return False
            if not write(item, depth + 1):
                return False
        return append("]" if kind is list else "}")

    try:
        return output.getvalue() if write(summary, 0) else None
    except (ValueError, RuntimeError, TypeError, KeyError):
        return None


def _validation_payload(summary):
    text = _summary_text(summary)
    if text is not None:
        return {"text": text}
    if type(summary) is not dict or len(summary) > 32000:
        return None
    nodes = summary.get("layoutNodes")
    if type(nodes) is not list or len(nodes) > 32000:
        return None
    # Same bit order as figma_validation_rows.rs. Keep null distinct from
    # missing (notably type), and keep malformed row positions for diagnostics.
    fields = ("id", "type", "visible", "opacity", "effectiveVisible", "visibilityReasons",
              "renderedPaints", "strokeWeight", "absoluteBoundingBox", "rotation",
              "absoluteRenderBounds", "constraints")
    rows = []
    remaining = 32000 - len(nodes)
    for node in nodes:
        if type(node) is not dict:
            if isinstance(node, dict):
                return None
            rows.append(None)
            continue
        row = [0]
        for index, key in enumerate(fields):
            if key in node:
                row[0] |= 1 << index
                row.append(node[key])
        remaining -= len(row)
        if remaining < 0:
            return _layout_shapes(summary, nodes, fields)
        rows.append(row)
    rest = _validation_rest(summary)
    text = _summary_text([rest, rows]) if rows else None
    if text is None:
        text = _validation_sections(rest, rows, remaining)
    if text is None and len(nodes) > 1:
        return _layout_shapes(summary, nodes, fields)
    return {"layout_text": text} if text is not None else None


def _validation_rest(summary):
    rest = dict(summary)
    del rest["layoutNodes"]
    # Only the metadata operands and layoutMetrics object type are observed
    # by schema validation. Neither contributes additional coverage fields.
    meta = rest.get("meta")
    if type(meta) is dict:
        rest["meta"] = {key: meta.get(key) for key in ("fileKey", "startNodeId", "generatedAt")}
    if type(rest.get("layoutMetrics")) is dict:
        rest["layoutMetrics"] = {}
    return rest


def _layout_shapes(summary, nodes, fields):
    """Share repeated validation operands independently of ID and position."""
    if 2 * len(nodes) >= 32000:
        return None
    ids, definitions = [], []
    mixed = False
    wrapped = 0
    for node in nodes:
        if type(node) is not dict:
            if isinstance(node, dict):
                return None
            mixed = True
            ids.append(None)
            definitions.append({})
            continue
        if type(node.get("id")) is str:
            ids.append(node["id"])
        else:
            # A missing ID and a literal null produce different inventory IDs.
            mixed = True
            wrapped += "id" in node
            ids.append([node["id"]] if "id" in node else [])
        shape = {key: node[key] for key in fields[1:] if key in node}
        # Bounds diagnostics observe the four coordinate types, never magnitudes.
        # Coverage only counts non-null values for the three trailing fields.
        bounds = shape.get("absoluteBoundingBox")
        if type(bounds) is dict:
            coords = {}
            for key in ("x", "y", "width", "height"):
                value = bounds.get(key)
                if type(value) is float and math.isfinite(value):
                    value = 0.0
                elif type(value) is int and value.bit_length() <= 1024:
                    value = 0
                coords[key] = value
            shape["absoluteBoundingBox"] = coords
        for key in fields[9:]:
            if shape.get(key) is not None:
                shape[key] = True
        definitions.append(shape)
    remaining = 32000 - 2 * len(nodes) - wrapped
    key = "shapes"
    shared = _intern_templates(definitions, charge_repeats=True)
    if shared is None:
        # A distinct key keeps old readers from treating widths as reasons.
        key = "observations"
        shared, remaining = _layout_observations(definitions, remaining)
    if shared is None:
        return None
    shapes, order = shared
    remaining -= len(shapes)
    if remaining < 0:
        return None
    rest = _validation_rest(summary)
    batch = {key: shapes, "idCells" if mixed else "ids": ids, "order": order}
    text = _summary_text([rest, batch])
    if text is None:
        text = _validation_sections(rest, batch, remaining)
    return {"layout_text": text} if text is not None else None


_VALIDATION_OPERANDS = {"screens": "id", "textStyles": "fontSize", "colors": "hex"}


def _validation_sections(rest, rows, remaining):
    projected = _validation_columns(rest, remaining)
    if projected is None:
        return None
    sections, remaining = projected
    if sections:
        text = _summary_text([rest, rows, sections])
        if text is not None:
            return text
        if "componentBlueprints" in sections:
            # A row wrapper plus a structure flag costs two visits per ID.
            # Keep every ID intact and bind the list marker to its row position.
            sections["componentBlueprints"] = _dense_column(sections["componentBlueprints"], flags=True)
            text = _summary_text([rest, rows, sections])
            if text is not None:
                return text
    if type(rows) is dict:
        # Templates already contain the paint and geometry observations.
        return _validation_visibility(rest, rows, sections, remaining)
    return _validation_paints(rest, rows, sections, remaining)


def _validation_columns(rest, remaining):
    """Retain each observation consumed by schema validation and coverage."""
    sections = {}
    tokens = rest.get("designTokens")
    if type(tokens) is dict:
        # Missing variables is a schema error. A present but empty or malformed
        # collection contributes zero variable rows to the coverage report.
        wrapper = tokens.get("variables")
        if isinstance(wrapper, dict) and type(wrapper) is not dict:
            return None
        variables = wrapper.get("variables") if type(wrapper) is dict else None
        if isinstance(variables, list) and type(variables) is not list:
            return None
        count = len(variables) if type(variables) is list else 0
        remaining -= count
        if remaining < 0:
            return None
        sections["designTokens"] = count if "variables" in tokens else None
        del rest["designTokens"]
    # Keep diagnostic values intact. Only coverage-only fields can be reduced
    # to presence bits, in the same order as figma_validation_columns.rs.
    inventories = {
        "assetCandidates": (("id",), ("assetPath", "imageRefs", "renderFallbackIds", "nearestComponentName")),
        "assetInventory": (("dedupKey", "usageCount"), ("nameUnclear", "nearestComponentName")),
        "components": (("componentId", "usageCount", "instanceNodeIds"), ("variantProperties",)),
    }
    column_visits = 0
    for key in ("textRuns", "effects", "flowEdges", "flowInteractions", "componentBlueprints",
                *_VALIDATION_OPERANDS, "gradients", *inventories):
        items = rest.get(key)
        if type(items) is not list or not items:
            continue
        remaining -= len(items)
        if remaining < 0:
            return None
        del rest[key]
        if key in ("textRuns", "effects"):
            sections[key] = len(items)
            continue
        column = []
        for item in items:
            if type(item) is not dict:
                if isinstance(item, dict):
                    return None
                column.append(None)
            elif key in inventories:
                fields, flags = inventories[key]
                bits = 0
                for index, field in enumerate(flags):
                    value = item.get(field)
                    if type(value) not in (list, dict, str, int, float, bool, type(None)):
                        return None
                    if value:
                        bits |= 1 << index
                column.append([*(item.get(field) for field in fields), bits])
            elif key == "componentBlueprints":
                column.append([item.get("componentId"), isinstance(item.get("structure"), list)])
            elif key in _VALIDATION_OPERANDS:
                # Null marks a malformed row, [null] a missing or null value.
                column.append([item.get(_VALIDATION_OPERANDS[key])])
            elif key == "gradients":
                stops = item.get("stops", [])
                if not isinstance(stops, list):
                    column.append(False)
                    continue
                if type(stops) is not list or len(stops) > remaining:
                    return None
                remaining -= len(stops)
                positions = []
                for stop in stops:
                    if isinstance(stop, dict) and type(stop) is not dict:
                        return None
                    positions.append([stop.get("position")] if type(stop) is dict else None)
                column.append(positions)
            else:
                source = item.get("fromNodeId")
                column.append([] if isinstance(source, (dict, list)) else source)
        sections[key] = column
        if key in inventories or key in _VALIDATION_OPERANDS:
            column_visits += len(column) + sum(len(cell) for cell in column if cell is not None)
        elif key == "gradients":
            column_visits += len(column) + sum(
                1 + (cell is not None) for stops in column if type(stops) is list for cell in stops)
    # Row wrappers and their masks alone can exhaust the JSON visit budget.
    # A dash preserves a malformed row without consuming any diagnostic cells.
    if column_visits > 32000:
        for key in inventories:
            if key in sections:
                sections[key] = _dense_column(sections[key], flags=True)
        for key in _VALIDATION_OPERANDS:
            if key in sections:
                sections[key] = _dense_column(sections[key])
        if "gradients" in sections:
            groups = sections["gradients"]
            # Keep malformed rows, non-list stops and empty lists distinct.
            sections["gradients"] = {
                "widths": [len(group) if type(group) is list else group for group in groups],
                "positions": _dense_column([cell for group in groups if type(group) is list for cell in group]),
            }
    return sections, remaining


def _dense_column(cells, *, flags=False):
    masks, values = [], []
    for cell in cells:
        if cell is None:
            masks.append("-")
        else:
            masks.append(format(cell[-1], "x") if flags else "0")
            values.extend(cell[:-1] if flags else cell)
    return {"masks": "".join(masks), "values": values}


def _paint_groups(stack, remaining):
    remaining -= len(stack)
    if remaining < 0:
        return None, -1
    groups = {}
    for field, paints in stack.items():
        if not isinstance(paints, list):
            groups[field] = None
            continue
        if type(paints) is not list or len(paints) > remaining:
            return None, -1
        remaining -= len(paints)
        cells = []
        for paint in paints:
            if isinstance(paint, dict) and type(paint) is not dict:
                return None, -1
            cells.append([paint.get("type"), paint.get("hex")] if type(paint) is dict else None)
        groups[field] = cells
    return groups, remaining


def _reason_widths(value, remaining):
    if not isinstance(value, list):
        return (None if value is None else False), remaining
    if type(value) is not list or len(value) > remaining:
        return None, -1
    result = []
    for item in value:
        if isinstance(item, str) and type(item) is not str:
            return None, -1
        result.append(len(item) if type(item) is str else None)
    return result, remaining - len(value)


def _layout_observations(definitions, remaining):
    # Each definition is a fresh, shallow projection. Charge nested cells for
    # every occurrence before interning, even if all nodes use the same paint.
    changed = False
    for shape in definitions:
        stack = shape.get("renderedPaints")
        if type(stack) is dict:
            shape["renderedPaints"], remaining = _paint_groups(stack, remaining)
            changed = True
        if "visibilityReasons" in shape:
            shape["visibilityReasons"], remaining = _reason_widths(shape["visibilityReasons"], remaining)
            changed = True
        if remaining < 0:
            return None, -1
    return (_intern_templates(definitions, charge_repeats=True) if changed else None), remaining


def _validation_paints(rest, rows, sections, remaining):
    """Keep paint field order, row positions and every diagnostic operand."""
    changed = False
    paint_bit = 1 << 6
    for row in rows:
        if not row or not row[0] & paint_bit:
            continue
        slot = 1 + bin(row[0] & (paint_bit - 1)).count("1")
        stack = row[slot]
        if type(stack) is not dict:
            continue
        groups, remaining = _paint_groups(stack, remaining)
        if remaining < 0:
            return None
        # Unknown high bit makes legacy validators decline the whole packet.
        row[0] |= 1 << 12
        row[slot] = groups
        changed = True
    if changed:
        text = _summary_text([rest, rows, sections] if sections else [rest, rows])
        if text is not None:
            return text
    return _validation_visibility(rest, rows, sections, remaining)


def _validation_geometry(rest, rows, sections, remaining):
    """Send x/y/width/height for Rust validation and non-null coverage bits."""
    if type(rows) is dict:
        return None  # Shared templates already project geometry.
    changed = False
    bounds_bit = 1 << 8
    for row in rows:
        if not row or not row[0] & (15 << 8):
            continue
        mask = row[0]
        # Last three fields are counted only. Drop nulls, keep zero/false/empty.
        for bit in (1 << 11, 1 << 10, 1 << 9):
            if mask & bit and row.pop() is None:
                mask &= ~bit
        if mask & bounds_bit:
            box = row[-1]
            if isinstance(box, dict):
                if type(box) is not dict or remaining < 4:
                    return None
                remaining -= 4
                row[-1] = [box.get(key) for key in ("x", "y", "width", "height")]
            elif box is not None:
                row[-1] = False  # Non-object bounds must still fail validation.
        if mask & (15 << 8):
            mask |= 1 << 13  # Older decoders decline this layout.
        row[0] = mask
        changed = True
    if changed:
        return _summary_text([rest, rows, sections] if sections else [rest, rows])
    return None


def _validation_visibility(rest, rows, sections, remaining):
    """Keep IDs verbatim. Reason diagnostics only observe type and emptiness."""
    inventory = rest.get("implementationInventory")
    if type(inventory) is not dict:
        return _validation_geometry(rest, rows, sections, remaining)
    rendered, excluded = inventory.get("renderedNodeIds"), inventory.get("excludedNodes")
    if type(rendered) is not list or type(excluded) is not list:
        return _validation_geometry(rest, rows, sections, remaining)
    remaining -= len(rendered) + len(excluded)
    if remaining < 0:
        return None

    def widths(value):
        nonlocal remaining
        result, remaining = _reason_widths(value, remaining)
        return result

    # Template reasons are encoded separately. Only modify masked rows here.
    # The original summary is untouched even if the final packet is declined.
    for row in rows if type(rows) is list else ():
        if row and row[0] & (1 << 5):
            slot = 1 + bin(row[0] & 31).count("1")
            row[slot] = widths(row[slot])
            if remaining < 0:
                return None
    cells = []
    for item in excluded:
        if isinstance(item, dict) and type(item) is not dict:
            return None
        cells.append([item.get("id"), widths(item.get("reasons"))] if type(item) is dict else None)
        if remaining < 0:
            return None
    del rest["implementationInventory"]
    sections["implementationInventory"] = [rendered, cells]
    if cells:
        text = _summary_text([rest, rows, sections])
        if text is not None:
            return text
        sections["implementationInventory"] = _dense_visibility(rendered, cells)
    return _summary_text([rest, rows, sections]) or _validation_geometry(rest, rows, sections, remaining)


def _dense_visibility(rendered, cells):
    # Each row ends with one marker. Lists also carry one marker per
    # reason, preserving the same cumulative budget as the row format.
    ids, markers = [], []
    for cell in cells:
        if cell is None:
            markers.append("-")
            continue
        key, widths = cell
        ids.append(key)
        if type(widths) is list:
            markers.extend("x" if n is None else "1" if n else "0" for n in widths)
            markers.append(".")
        else:
            markers.append("n" if widths is None else "f")
    return {"rendered": rendered, "ids": ids, "markers": "".join(markers)}


def _blocked_text(value, *, shared=False):
    """Intern fixed-width ID blocks, leaving actual style boundaries to Rust."""
    width = 128  # Must match BLOCK_WIDTH in figma_text_run_projection.rs.
    nodes = value.get("nodes") if type(value) is dict else value
    if type(nodes) is not list or len(nodes) > 32000 or (shared and len(nodes) < 2):
        return None
    projected = []
    remaining = 1024 * 1024
    changed = False
    indices = {}
    unique_left = 32000
    for node in nodes:
        if type(node) is not dict:
            return None
        ids = node.get("characterStyleOverrides")
        if isinstance(ids, dict):
            return None
        if (type(ids) is not list or not ids or (not shared and len(ids) < 2 * width)
                or (shared and type(node.get("styleOverrideTable")) is not dict)):
            projected.append(node)
            continue
        text = node.get("characters")
        remaining -= len(ids)
        if remaining < 0 or type(text) is not str:
            return None
        if not shared:
            indices = {}
            unique_left = 32000
        prior = len(indices)
        blocks, order = [], []
        for start in range(0, len(ids), width):
            chunk = ids[start:start + width]
            if any(type(key) is not int or not 0 <= key <= 0xffffffff for key in chunk):
                return None
            index = indices.setdefault(tuple(chunk), len(indices))
            if index == prior + len(blocks):
                unique_left -= len(chunk)
                if unique_left < 0:
                    return None
                blocks.append(chunk)
            elif index < prior:
                changed = True
            order.append(index)
        if shared:
            # A later node may refer to blocks even when this one has no repeats.
            packet = {"shared": blocks, "order": order}
        elif len(order) == len(blocks):
            projected.append(node)
            continue
        else:
            changed = True
            packet = {"blocks": blocks, "order": order}
        if len(ids) != len(text):
            # Older readers only accept two fields and infer width from text.
            packet["count"] = len(ids)
        projected.append({**node, "characterStyleOverrides": packet})
    # Old paired and standalone readers both decline this envelope.
    return _summary_text({"blockedNodes": projected}) if changed else None


def _indexed_text(value):
    """Encode irregular override IDs as printable ASCII slots in first-use order."""
    nodes = value.get("nodes") if type(value) is dict else value
    if type(nodes) is not list or len(nodes) > 32000:
        return None
    remaining = 1024 * 1024
    projected = []
    for node in nodes:
        if type(node) is not dict or node.get("type") != "TEXT":
            return None
        ids = node.get("characterStyleOverrides")
        if isinstance(ids, dict):
            return None
        if not isinstance(ids, list) or not ids:
            projected.append(node)
            continue
        remaining -= len(ids)
        if (remaining < 0 or type(ids) is not list or type(node.get("characters")) is not str
                or type(node.get("styleOverrideTable")) is not dict):
            return None
        slots, indices = {}, bytearray()
        for key in ids:
            if type(key) is not int or not 0 <= key <= 0xffffffff:
                return None
            code = slots.setdefault(key, 33 + len(slots))
            if code > 126:
                return None
            indices.append(code)
        encoded = {"palette": list(slots), "indices": indices.decode("ascii"), "count": len(ids)}
        projected.append({**node, "characterStyleOverrides": encoded})
    if remaining == 1024 * 1024:
        return None
    return _summary_text({"blockedNodes": projected})


def _visibility_text(nodes):
    """Only excluded rows can contribute names, types and visibility reasons."""
    if type(nodes) is not list or not nodes or 3 + 3 * len(nodes) > 32000:
        return None
    rows = []
    for node in nodes:
        if type(node) is not dict:
            return None
        visible = node.get("effectiveVisible")
        row = [node.get("id"), visible]
        if visible is False:
            row.extend((node.get("name", ""), node.get("type", ""), node.get("visibilityReasons", [])))
        rows.append(row)
    # Preserve every ID and the exact visibility value for Rust, including
    # duplicates, missing IDs, and integer flags that are not booleans.
    return _summary_text({"visibility_rows": rows})


def _asset_candidate_text(value):
    """Share only identical candidate inputs. Ancestry remains per occurrence."""
    nodes = value.get("nodes") if type(value) is dict else value
    if type(nodes) is not list or 2 * len(nodes) + 5 > 32000:
        return None
    definitions, ids = [], []
    for node in nodes:
        if type(node) is not dict or type(node.get("id", "")) is not str:
            return None
        ids.append(node.get("id", ""))
        definitions.append({k: v for k, v in node.items() if k != "id"})
    shared = _intern_templates(definitions)
    if shared is None:
        return None
    # A legacy reader requires objects in every position and rejects this tag.
    batch = ["asset-templates", *shared, ids]
    return _summary_text(dict(value, nodes=batch) if type(value) is dict else batch)


def _inventory_text(rows):
    """Intern repeated metadata without deciding group membership or ID order."""
    if type(rows) is not list or 2 * len(rows) + 7 > 32000:
        return None
    templates, slots, order, ids = [], {}, [], []
    refs_left = 32000
    for row in rows:
        if type(row) is not dict or not row.get("dedupKey") or len(row) > 6:
            return None
        metadata = {}
        for key, value in row.items():
            if key == "imageRefs" and type(value) is list:
                refs_left -= len(value)
                if refs_left < 0 or any(type(ref) is not str for ref in value):
                    return None
            elif key not in ("id", "dedupKey", "name", "type", "nearestComponentName") or type(value) is not str:
                return None
            if key != "id":
                metadata[key] = value
        signature = tuple((key, tuple(value) if key == "imageRefs" else value)
                          for key, value in metadata.items())
        slot = slots.setdefault(signature, len(templates))
        if slot == len(templates):
            templates.append(metadata)
        order.append(slot)
        ids.append(row.get("id", ""))
    if len(templates) < len(rows):
        text = _summary_text({"templates": templates, "order": order, "ids": ids})
        if text is not None:
            return text
    # Individual names prevent metadata reuse. Keep IDs, image refs, types
    # and nearest names local. Only their presence affects ordering/selection.
    if 4 * len(rows) + 3 > 32000:
        return None
    return _summary_text({"occurrences": [
        [row["dedupKey"], row.get("name", ""),
         int(bool(row.get("id"))) + 2 * bool(row.get("nearestComponentName"))]
        for row in rows]})


def _intern_templates(nodes, *, charge_repeats=False):
    """Share identical ordered JSON, including names and numeric types."""
    if type(nodes) is not list or not nodes or len(nodes) > 32000:
        return None
    templates, slots, order = [], {}, []
    remaining = 1024 * 1024
    for node in nodes:
        if type(node) is not dict:
            return None
        signature = _summary_text(node)
        if signature is None:
            return None
        index = slots.setdefault(signature, len(templates))
        if charge_repeats or index == len(templates):
            remaining -= len(signature)
            if remaining < 0:
                return None
        if index == len(templates):
            templates.append(node)
        order.append(index)
    if len(templates) == len(nodes):
        return None
    return templates, order


def _variable_text(value):
    """Drop only map keys and repeated field names, never split the alias graph."""
    meta = value.get("meta") if type(value) is dict else None
    if type(meta) is not dict:
        return None
    collections, variables = meta.get("variableCollections"), meta.get("variables")
    if (type(collections) is not dict or type(variables) is not dict
            or len(collections) + len(variables) > 32000):
        return None
    groups, rows = [], []
    for row in collections.values():
        if type(row) is not dict:
            return None
        groups.append([row.get("id", ""), row.get("name", ""), row.get("modes", []),
                       row.get("defaultModeId", "")])
    for row in variables.values():
        if type(row) is not dict:
            return None
        rows.append([row.get("id", ""), row.get("name", ""), row.get("resolvedType", ""),
                     row.get("variableCollectionId", ""), row.get("valuesByMode", {})])
    # An array is rejected by object-only readers, avoiding a false empty result.
    text = _summary_text(["variableRows", groups, rows])
    if text is not None or len(rows) < 2 or len(rows) * 4 > 32000:
        return text
    # The embedded ID and name are occurrence fields. Share the remaining
    # ordered modes without coalescing duplicates or breaking alias chains.
    shared = _intern_templates([
        {"resolvedType": kind, "variableCollectionId": collection, "valuesByMode": modes}
        for _, _, kind, collection, modes in rows
    ], charge_repeats=True)
    if shared is None:
        return None
    templates, order = shared
    refs = [[row[0], row[1], slot] for row, slot in zip(rows, order)]
    return _summary_text(["variableSlots", groups, [templates, refs]])


def _catalog_text(value):
    """Intern instance definitions, keeping non-instance ID claims in preorder."""
    screens = value.get("screenRows") if type(value) is dict else None
    if type(screens) is not dict or len(screens) > 32000:
        return None
    definitions, references, projected = [], [], {}
    remaining = 32000
    for screen, rows in screens.items():
        if type(rows) is not list or len(rows) > remaining:
            return None
        remaining -= len(rows)
        cells = []
        for row in rows:
            if type(row) is str:
                cells.append(row)
                continue
            if type(row) is not dict or row.get("type") != "INSTANCE":
                return None
            remaining -= 2
            if remaining < 0:
                return None
            definitions.append({k: v for k, v in row.items() if k != "id"})
            cell = [row.get("id", "")]
            references.append(cell)
            cells.append(cell)
        projected[screen] = cells
    packet = {key: item for key, item in value.items() if key != "screenRows"}
    shared = _intern_templates(definitions)
    if shared is not None:
        templates, order = shared
        for cell, slot in zip(references, order):
            cell.append(slot)
        text = _summary_text(dict(packet, instanceScreens=projected, instanceTemplates=templates))
        if text is not None:
            return text
    # Locally renamed instances can still share their component and variants.
    # Keep each name on its occurrence until Rust has applied overlap and visibility.
    if len(references) > remaining:
        return None
    names = [definition.pop("name", "") for definition in definitions]
    if any(type(name) is not str for name in names):
        return None
    shared = _intern_templates(definitions)
    if shared is None:
        return None
    templates, order = shared
    for cell, slot, name in zip(references, order, names):
        cell[1:] = [slot, name]
    return _summary_text(dict(packet, namedInstanceScreens=projected, instanceTemplates=templates))


def _style_text(value):
    """Separate repeated style definitions from ordered samples and sparse runs."""
    paired = type(value) is dict
    nodes = value.get("nodes") if paired else value
    if type(nodes) is not list or len(nodes) > 32000:
        return None
    definitions, samples, runs = [], [], []
    for node in nodes:
        if type(node) is not dict or node.get("type") != "TEXT":
            return None
        sample = node.get("characters", node.get("name", ""))
        if type(sample) is not str:
            return None
        samples.append(sample)
        definitions.append({k: node[k] for k in ("style", "styleOverrideTable") if k in node})
        ids = node.get("characterStyleOverrides")
        if paired and isinstance(ids, list) and ids:
            runs.append(node)
    shared = _intern_templates(definitions)
    if shared is None:
        return None
    packet = {"styleTemplates": shared[0], "order": shared[1], "samples": samples}
    if paired:
        packet["runNodes"] = runs
    text = _summary_text(packet)
    if text is None and runs:
        batch = _run_templates(runs)
        if batch is not None:
            packet["runNodes"] = batch
            text = _summary_text(packet)
    if text is not None:
        return text
    # Only coalesce adjacent identical observations. Standalone run labels
    # and override ranges still belong to their original nodes.
    slots, values, weights = [], [], []
    for slot, sample in zip(shared[1], samples):
        if slots and slots[-1] == slot and values[-1] == sample:
            weights[-1] += 1
        else:
            slots.append(slot)
            values.append(sample)
            weights.append(1)
    if len(slots) == len(samples):
        return None
    packet.update(order=slots, samples=values, weights=weights)
    return _summary_text(packet)


def _run_templates(nodes):
    """Share override sequences across nodes, leaving range detection to Rust."""
    if type(nodes) is not list or len(nodes) > 32000:
        return None
    patterns, labels = [], []
    tag = "run-templates"
    remaining = 1024 * 1024
    for node in nodes:
        if type(node) is not dict or node.get("type") != "TEXT":
            return None
        ids = node.get("characterStyleOverrides")
        if not isinstance(ids, list) or not ids or not isinstance(node.get("styleOverrideTable"), dict):
            continue
        remaining -= len(ids)
        if (remaining < 0 or type(ids) is not list or type(node.get("characters")) is not str
                or any(type(key) is not int or not 0 <= key <= 0xffffffff for key in ids)):
            return None
        if len(ids) != len(node["characters"]):
            tag = "uneven-run-templates"
        patterns.append({k: node[k] for k in ("type", "style", "styleOverrideTable",
                                             "characterStyleOverrides") if k in node})
        labels.append({k: node[k] for k in ("id", "name", "characters") if k in node})
    shared = _intern_templates(patterns)
    return [tag, *shared, labels] if shared else None


def _paint_templates(nodes):
    shared = _intern_templates(nodes)
    if shared is None:
        return None
    # Older readers require every node to be an object and decline this tag.
    return ["paint-templates", *shared]


def _document_rows(documents):
    """Bound raw traversal before projecting style sources or blueprint fields."""
    if type(documents) is not dict or len(documents) > 32000:
        return None
    remaining = 32000
    rows = []
    for root in documents.values():
        pending = [(root, 0)]
        while pending:
            node, depth = pending.pop()
            remaining -= 1
            if remaining < 0 or depth > 128:
                return None
            if type(node) is not dict:
                if isinstance(node, dict):
                    return None
                rows.append((0, None))
                continue
            children = node.get("children")
            if children is not None:
                if type(children) is not list or len(children) + len(pending) > remaining:
                    return None
                pending.extend((child, depth + 1) for child in reversed(children))
            rows.append((len(children) if children else 0, node))
    return rows


def _referenced_style_text(value):
    """Preserve preorder and reference field order, including unsuccessful samples."""
    if type(value) is not dict or set(value) != {"file_styles", "documents"}:
        return None
    rows = _document_rows(value["documents"])
    if rows is None:
        return None
    fields = ("styles", "fills", "strokes", "background", "backgroundColor", "effects", "style")
    sources = []
    for _, node in rows:
        if node is None:
            continue
        refs = node.get("styles")
        if isinstance(refs, dict):
            if type(refs) is not dict:
                return None
            if refs:
                sources.append({key: node[key] for key in fields if key in node})
    packet = {"file_styles": value["file_styles"], "styleSources": sources}
    text = _summary_text(packet)
    if text is not None:
        return text
    shared = _paint_templates(sources)
    if shared is not None:
        packet["styleSources"] = shared
        text = _summary_text(packet)
        if text is not None:
            return text
    # Style IDs can differ even when the paint, text or effect is identical.
    # Keep each ordered reference map separate from its reusable source.
    if 3 * len(sources) > 32000:
        return None
    definitions = [{k: v for k, v in source.items() if k != "styles"} for source in sources]
    shared = _intern_templates(definitions, charge_repeats=True)
    if shared is None:
        return None
    templates, order = shared
    uses = [[slot, source["styles"]] for slot, source in zip(order, sources)]
    return _summary_text({"file_styles": value["file_styles"], "styleSlots": [templates, uses]})


def _blueprint_rows(value):
    if "forest" not in value:
        docs = value.get("documents")
        return (len(docs), _document_rows(docs)) if type(docs) is dict else (0, None)
    forest = value["forest"]
    if "documents" in value or type(forest) is not dict:
        return 0, None
    shapes = forest.get("shapes")
    records = forest.get("preorder")
    if type(records) is not list or 4 * len(records) > 32000:
        return 0, None
    rows = []
    for record in records:
        if type(record) is not list or len(record) < 2:
            return 0, None
        size, node, *cells = record
        if shapes is not None and node is not None:
            if (type(shapes) is not list or type(node) is not int or not 0 <= node < len(shapes)
                    or type(shapes[node]) is not list or len(shapes[node]) != len(cells)):
                return 0, None
            node = dict(zip(shapes[node], cells))
        elif cells:
            return 0, None
        rows.append((size, node))
    return forest.get("roots"), rows


def _blueprint_text(value):
    """Share repeated structure without deciding visibility or representative size."""
    if type(value) is not dict or type(value.get("components")) is not list:
        return None
    roots, rows = _blueprint_rows(value)
    if not rows or 4 * len(rows) + len(value["components"]) > 32000:
        return None
    definitions, records = [], []
    for size, node in rows:
        if type(node) is not dict:
            return None
        detail = {k: node[k] for k in ("name", "type", "characters", "componentId") if k in node}
        bounds = node.get("absoluteBoundingBox")
        if bounds is not None:
            if type(bounds) is not dict:
                return None
            detail["absoluteBoundingBox"] = {k: bounds[k] for k in ("width", "height") if k in bounds}
        definitions.append(detail)
        records.append([size, None, node.get("id", "")])
    catalog = []
    for item in value["components"]:
        if type(item) is not dict:
            return None
        catalog.append({k: item[k] for k in ("componentId", "name", "componentSetName", "variantProperties")
                        if k in item})
    packet = {k: v for k, v in value.items() if k not in ("documents", "forest", "components")}
    packet["components"] = catalog
    for field in ("blueprintTemplates", "contentTemplates"):
        if field == "contentTemplates":
            # Unique labels should not force a copy of every node's geometry.
            # These are local projections, never the original document nodes.
            if 6 * len(records) + len(catalog) > 32000:
                return None
            for detail, record in zip(definitions, records):
                name, text = detail.pop("name", ""), detail.pop("characters", "")
                if type(name) is not str or type(text) is not str:
                    return None
                record.extend((name, text))
        shared = _intern_templates(definitions)
        if shared is not None:
            templates, order = shared
            for record, slot in zip(records, order):
                record[1] = slot
            packet["forest"] = {"roots": roots, "preorder": records, field: templates}
            encoded = _summary_text(packet)
            if encoded is not None:
                return encoded
    return None


def _binding_rows(labels):
    """Keep the ordered lookup inputs shared by both color projections."""
    if type(labels) is not dict or set(labels) != {"collections", "variables"}:
        return None
    groups, variables = labels["collections"], labels["variables"]
    if (type(groups) is not list or type(variables) is not list
            or len(groups) + len(variables) > 32000
            or any(type(row) is not dict for rows in (groups, variables) for row in rows)):
        return None
    return ["binding-rows",
            [[row.get("id", ""), row.get("name", "")] for row in groups],
            [[row.get("id", ""), row.get("name", ""), row.get("collectionId", "")] for row in variables]]


def _paint_text(value, section=None):
    with_labels = section in (None, "solid-colors")
    if with_labels and (type(value) is not dict or set(value) != {"nodes", "variables"}):
        return None
    nodes = value["nodes"] if with_labels else value
    batch = _paint_templates(nodes)
    if batch is not None:
        packet = {"nodes": batch, "variables": value["variables"]} if with_labels else batch
        text = _summary_text(packet if section is None else [section, packet])
        if text is not None:
            return text
    if type(nodes) is not list or len(nodes) > 32000:
        return None
    if with_labels:
        labels = _binding_rows(value["variables"])
        if labels is None:
            return None
        packet = {"nodes": batch if batch is not None else nodes, "variables": labels}
        text = _summary_text(packet if section is None else [section, packet])
        if text is not None:
            return text
    # A layer name affects ordered source samples, never paint identity.
    # Keep the full occurrence sequence for Rust, including blank names.
    if 2 * len(nodes) + 5 > 32000:
        return None
    names, definitions = [], []
    for node in nodes:
        if type(node) is not dict or type(node.get("name", "")) is not str:
            return None
        names.append(node.get("name", ""))
        definitions.append({k: v for k, v in node.items() if k != "name"})
    shared = _intern_templates(definitions)
    if shared is None:
        return None
    batch = ["paint-sources", *shared, names]
    packet = {"nodes": batch, "variables": labels} if with_labels else batch
    return _summary_text(packet if section is None else [section, packet])


def _named_style_text(payload, *, bundled):
    """Keep style order and metadata at the source when the list itself is too large."""
    if type(payload) is not list or len(payload) != 2:
        return None
    styles, docs = payload
    if (type(styles) is not list or type(docs) is not dict or len(styles) + len(docs) > 32000
            or any(type(key) is not str for key in docs)):
        return None
    shared = _intern_templates(list(docs.values()))
    details = docs
    if shared is not None:
        templates, order = shared
        groups = [[[], template] for template in templates]
        for key, slot in zip(docs, order):
            groups[slot][0].append(key)
        details = ["named-details", groups]
        batch = [styles, details]
        text = _summary_text(["named-style-groups", batch] if bundled else {"named": batch})
        if text is not None:
            return text
    # Count each row, key and value. Do not admit a single oversized field
    # merely because the bridge could omit its metadata.
    if (len(styles) < 2 or any(type(s) is not dict or s.get("style_type") not in ("FILL", "TEXT", "EFFECT")
            or type(s.get("node_id", "")) is not str for s in styles)
            or sum(1 + 2 * len(s) for s in styles) <= 32000):
        return None
    batch = [{"ids": [s.get("node_id", "") for s in styles],
              "kinds": "".join(s["style_type"][0] for s in styles)}, details]
    return _summary_text(["named-style-groups", batch] if bundled else {"named": batch})


def _named_slot_rows(payload, groups, kinds):
    from copy import deepcopy
    from figma_util import extract_text_style, normalize_node_id

    if type(payload) is not list or len(payload) != 2 or len(groups) != len(kinds):
        return None
    styles, docs = payload
    if type(styles) is not list or type(docs) is not dict or len(styles) + len(docs) > 32000:
        return None
    by_kind = {kind: [] for kind in kinds}
    for item in styles:
        if type(item) is not dict or item.get("style_type") not in kinds:
            return None
        by_kind[item["style_type"]].append(item)
    expected = {"FILL": ("hexValues", "gradientValues"), "EFFECT": ("effects",)}
    if by_kind.get("TEXT"):
        expected["TEXT"] = tuple(extract_text_style({}))
    remaining = 1024 * 1024
    restored, normalized = [], {}
    for kind, group in zip(kinds, groups):
        if type(group) is not list or len(group) != 3 or group[0] != "named-slots":
            return None
        _, table, refs = group
        items = by_kind[kind]
        if (type(table) is not list or type(refs) is not list or len(refs) != len(items)
                or len(table) > len(items)):
            return None
        rows, widths, assigned = [], [], {}
        for item, ref in zip(items, refs):
            if type(ref) is not list or len(ref) != 2:
                return None
            key, slot = ref
            raw = item.get("node_id", "")
            if type(raw) is not str:
                return None
            if raw not in normalized:
                normalized[raw] = normalize_node_id(raw)
            if (type(key) is not str or normalized[raw] != key
                    or type(slot) is not int or not 0 <= slot < len(table)
                    or slot > len(widths) or assigned.setdefault(key, slot) != slot):
                return None
            fields = table[slot]
            if slot == len(widths):
                if type(fields) is not dict or tuple(fields) != expected[kind]:
                    return None
                if kind != "TEXT" and any(type(v) is not list for v in fields.values()):
                    return None
                widths.append(len(json.dumps(fields, ensure_ascii=False, allow_nan=False).encode()))
            remaining -= widths[slot] + len(key.encode())
            if remaining < 0:
                return None
            base = {name: item.get(name, "") for name in ("key", "name", "description")}
            rows.append({**base, "nodeId": key, **deepcopy(fields)})
        if len(table) != len(widths):
            return None
        restored.append(rows)
    return restored


def _screen_text(payload):
    """Keep screen order and raw dimensions. Rust joins image paths by ID."""
    if type(payload) is not list or len(payload) != 2:
        return None
    documents, images = payload
    if type(documents) is not dict or type(images) is not dict or len(documents) > 32000:
        return None
    cells, paths = {}, {}
    for key, document in documents.items():
        if type(key) is not str or type(document) is not dict:
            return None
        bounds = document.get("absoluteBoundingBox")
        if type(bounds) is not dict:
            if type(bounds) not in (list, str, bool, float, int, type(None)) or bounds:
                return None
            bounds = {}
        cells[key] = [document.get("name", ""), document.get("type", ""),
                      bounds.get("width"), bounds.get("height")]
        if key in images:
            paths[key] = images[key]
    # A legacy three-field request begins with a document map, never a tag.
    return _summary_text(["screen-rows", ["screen-cells", cells, paths]])


def _summary_index_text(payload):
    """Keep source positions intact and send the rendered set as one column."""
    if type(payload) is not list or len(payload) != 2:
        return None
    ids, rendered = payload
    if (type(ids) is not list or type(rendered) is not list
            or not 0 < len(ids) <= 32000 or len(rendered) > len(ids)
            or any(type(key) is not str for key in ids)):
        return None
    # IDs are opaque here. Rust normalizes source IDs before testing membership.
    remaining = 1024 * 1024
    for key in rendered:
        if type(key) is not str or not key:
            return None
        remaining -= len(key) + 1
        if remaining < 0 or "\n" in key:
            return None
    if rendered:
        text = _summary_text(["summary-index", ["rendered-lines", ids, "\n".join(rendered)]])
        if text is not None:
            return text
    # Keep the original IDs once. Flags refer to exact raw spellings only,
    # with normalized IDs absent from the raw column carried separately.
    remaining = 1024 * 1024
    for key in ids:
        remaining -= len(key) + 1
        if remaining < 0 or "\n" in key:
            return None
    keys = set(rendered)
    mask = "".join("1" if key in keys else "0" for key in ids)
    extra = list(keys.difference(ids))
    return _summary_text(["summary-index", ["source-lines", "\n".join(ids), mask, extra]])


def _indexed_prototype_sources(nodes):
    """Leave raw action and trigger metadata with the caller, preserving positions."""
    if type(nodes) is not list or len(nodes) > 32000:
        return None
    remaining = 32000 - len(nodes)
    projected = []
    for node in nodes:
        if type(node) is not dict:
            return None
        row = {k: node[k] for k in ("id", "transitionNodeID", "transitionDuration", "transitionEasing") if k in node}
        groups = node.get("interactions", [])
        if type(groups) is not list or len(groups) > remaining:
            return None
        remaining -= len(groups)
        interactions = []
        for group in groups:
            if type(group) is not dict:
                return None
            trigger = group.get("trigger", {})
            actions = group.get("actions", [])
            if type(trigger) is not dict or type(actions) is not list or len(actions) > remaining:
                return None
            remaining -= len(actions)
            selected = []
            for action in actions:
                if type(action) is not dict:
                    return None
                keys = ("type", "navigation", "destinationId", "destinationID", "destinationNodeID")
                item = {k: action[k] for k in keys if k in action}
                transition = action.get("transition")
                if isinstance(transition, dict):
                    if type(transition) is not dict:
                        return None
                    fields = ("type", "duration", "easing", "direction", "matchLayers", "easingFunctionCubicBezier")
                    item["transition"] = {k: transition[k] for k in fields if k in transition}
                selected.append(item)
            interactions.append({"trigger": {"type": trigger.get("type")}, "actions": selected})
        if interactions:
            row["interactions"] = interactions
        projected.append(row)
    return {"indexed": projected}


def _compact_bundle_text(value):
    if type(value) is not list or len(value) != 2 or type(value[0]) is not str:
        return None
    kind, payload = value
    if kind == "summary-index":
        return _summary_index_text(payload)
    if kind == "screen-rows":
        return _screen_text(payload)
    if kind == "named-style-groups":
        return _named_style_text(payload, bundled=True)
    if kind in ("effects", "gradients", "solid-colors"):
        return _paint_text(payload, kind)
    if kind == "prototype-links":
        if type(payload) is not list or len(payload) != 4:
            return None
        nodes, edges, _, rendered = payload
        if type(edges) is not list or len(edges) > 32000 or any(type(e) is not dict for e in edges):
            return None
        # Only sources participate in visibility. Keep destinations and
        # arbitrary edge metadata in the original summary.
        ids = [edge.get("fromNodeId", "") for edge in edges]
        packet = [nodes, ids, rendered if ids else []]
        text = _summary_text(["prototype-selection", packet])
        if text is not None:
            return text
        packet[0] = _indexed_prototype_sources(nodes)
        if packet[0] is None:
            return None
        text = _summary_text(["prototype-selection", packet])
        if text is not None or not ids:
            return text
        # Intern exact source spellings. Rust normalizes the IDs and tests
        # visibility before expanding the original edge order.
        sources, order = {}, bytearray()
        for source in ids:
            if type(source) is not str:
                return None
            slot = sources.setdefault(source, len(sources))
            order.extend(slot.to_bytes(2, "big"))
        if len(sources) == len(ids):
            return None
        packet[1] = {"sources": list(sources), "order": order.hex()}
        return _summary_text(["prototype-selection", packet])
    return _coverage_text(kind, payload)


def _coverage_text(kind, payload):
    """Only the fields observed by coverage, in figma_coverage_rows.rs order."""
    sections = payload if kind == "coverage-batch" else {kind: payload}
    if type(sections) is not dict or not 1 <= len(sections) <= 5:
        return None
    text = _coverage_rows(sections, packed=False)
    if text is None:
        return _coverage_rows(sections, packed=True)
    return text


def _coverage_states(items, fields, assets):
    """Preserve null, falsey and truthy cells. Rust selects the predicate per column."""
    states = bytearray()
    ids = []
    for item in items:
        if type(item) is not dict:
            if not assets or isinstance(item, dict):
                return None
            continue
        if assets:
            node_id = item.get("id")
            if isinstance(node_id, str) and type(node_id) is not str:
                return None
            ids.append(node_id if type(node_id) is str else None)
        for field in fields:
            value = item.get(field)
            if type(value) not in (list, dict, str, int, float, bool, type(None)):
                return None
            states.append(48 if value is None else 49 + bool(value))
    text = states.decode("ascii")
    return {"ids": ids, "states": text} if assets else text


def _coverage_rows(sections, packed):
    columns = {
        "asset-coverage": ("id", "assetPath", "imageRefs", "renderFallbackIds", "nearestComponentName"),
        "icon-coverage": ("nameUnclear", "nearestComponentName"),
        "component-coverage": ("usageCount", "variantProperties"),
        "layout-coverage": ("renderedPaints", "opacity", "strokeWeight", "rotation",
                            "absoluteRenderBounds", "constraints"),
    }
    compact = {}
    remaining = 32000
    for key, data in sections.items():
        if type(data) is not list:
            return None
        if key in ("implementation-coverage", "layout-coverage"):
            if len(data) != 2 or any(type(part) is not list for part in data):
                return None
            data, extra = data
            remaining -= len(extra)
        remaining -= len(data)
        if remaining < 0:
            return None
        if key == "implementation-coverage":
            excluded = ("".join("1" if isinstance(row, dict) else "0" for row in extra) if packed
                        else [{} if isinstance(row, dict) else None for row in extra])
            compact[key] = [data, excluded]
            continue
        if key not in columns:
            return None
        if packed and key == "component-coverage":
            states = _coverage_states(data, ("variantProperties",), False)
            if states is None:
                return None
            usage = []
            for item in data:
                value = item.get("usageCount")
                if isinstance(value, (int, float)) and type(value) not in (bool, int, float):
                    return None
                usage.append(value if type(value) in (int, float) else None)
            compact[key] = {"usage": usage, "states": states}
            continue
        if packed:
            assets = key == "asset-coverage"
            states = _coverage_states(data, columns[key][int(assets):], assets)
            if states is None:
                return None
            compact[key] = [states, extra] if key == "layout-coverage" else states
            continue
        rows = []
        for item in data:
            if type(item) is not dict:
                if key != "asset-coverage" or isinstance(item, dict):
                    return None
                continue
            remaining -= len(columns[key])
            if remaining < 0:
                return None
            row = []
            for field in columns[key]:
                cell = item.get(field)
                # Containers contribute only emptiness or nullability. Keep IDs
                # and numbers intact and leave deduplication and sums to Rust.
                row.append([None] if type(cell) in (dict, list) and cell else cell)
            rows.append(row)
        compact[key] = [rows, extra] if key == "layout-coverage" else rows
    return _summary_text(["coverage-rows", compact])


def _bundle_view(value):
    """Keep schema operands, replacing only manifest-only lists by lengths."""
    if type(value) is not dict or "arguments" not in value:
        return None
    summary = value.get("summary")
    if type(summary) is not dict or len(summary) > 32000:
        return None
    tokens, styles = summary.get("designTokens"), summary.get("referencedStyles", {})
    if type(tokens) is not dict or type(styles) is not dict or type(tokens.get("variables")) is not dict:
        return None
    keys = ("colorStyles", "textStyles", "effectStyles")
    groups = [tokens.get(key) for key in keys]
    groups.append(tokens["variables"].get("variables", []))
    groups.extend(styles.get(key, []) for key in keys)
    if any(type(group) is not list for group in groups):
        return None
    lengths = list(map(len, groups))
    if sum(lengths) > 32000:
        return None
    view = dict(summary)
    del view["designTokens"]
    view.pop("referencedStyles", None)
    packet = {"arguments": value["arguments"], "style_lengths": lengths, "bundle_view": view}
    text = _summary_text(packet)
    if text is None:
        columns = _validation_payload(view)
        if not columns or "layout_text" not in columns:
            return None
        packet["bundle_view"] = json.loads(columns["layout_text"])
        text = _summary_text(packet)
    return (text, lengths) if text is not None else None


def request(operation, value, source_file):
    if os.environ.get("MORU_LAUNCHER_BACKEND") == "python":
        return None
    root = Path(source_file).resolve().parent.parent.parent
    transport = root / "scripts/support/native_probe_transport.py"
    if not transport.is_file() or transport.resolve() != transport:
        return None
    spec = importlib.util.spec_from_file_location("_moru_figma_probe_transport", transport)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except OSError:
        return None
    if not module.NativeProbe.available():
        return None
    lengths = None
    if operation in ("figma-summary-schema", "figma-validate-loaded"):
        payload = _validation_payload(value)
        if payload is None:
            return None
        if operation == "figma-validate-loaded":
            operation = "figma-validate-cli"
    elif operation in ("figma-smoke-analysis", "figma-smoke-frames", "figma-smoke-verdict",
                     "figma-smoke-result", "figma-smoke-file-result", "figma-target", "figma-plan", "figma-bundle-manifest", "figma-bundle-prepare",
                     "figma-prototype-interactions", "figma-variables", "figma-component-catalog", "figma-asset-candidates", "figma-asset-inventory",
                     "figma-component-blueprints", "figma-referenced-styles",
                     "figma-screen-dimensions", "figma-layout-metrics", "figma-layout-nodes", "figma-visibility-inventory",
                     "figma-text-styles", "figma-text-runs", "figma-paint-candidates",
                     "figma-named-fill", "figma-named-text", "figma-named-effect",
                     "figma-render-group", "figma-render-fallbacks", "figma-render-propagate",
                     "figma-nodes-partition", "figma-render-cap",
                     "figma-flow-admission", "figma-flow-frontier",
                     "figma-render-response", "figma-render-warnings", "figma-frame-eligibility", "figma-style-missing",
                     "figma-flow-tree", "figma-flow-edges", "figma-bundle-projection",
                     "figma-asset-signature", "figma-retry-delay", "figma-render-node-id"):
        text = _summary_text(value)
        if text is None and operation in ("figma-bundle-prepare", "figma-bundle-manifest"):
            projected = _bundle_view(value)
            if projected is None:
                return None
            text, lengths = projected
        if text is None and operation == "figma-variables":
            text = _variable_text(value)
        if text is None and operation == "figma-visibility-inventory":
            text = _visibility_text(value)
        if text is None and operation in ("figma-asset-inventory", "figma-asset-candidates"):
            text = _inventory_text(value) if operation == "figma-asset-inventory" else _asset_candidate_text(value)
        if text is None and operation == "figma-component-catalog":
            text = _catalog_text(value)
        if text is None and operation == "figma-component-blueprints":
            text = _blueprint_text(value)
        if text is None and operation == "figma-referenced-styles":
            text = _referenced_style_text(value)
        if text is None and operation.startswith("figma-named-") and type(value) is dict:
            text = _named_style_text(value.get("named"), bundled=False)
        if text is None and operation == "figma-paint-candidates":
            text = _paint_text(value)
        if text is None and operation == "figma-bundle-projection":
            text = _compact_bundle_text(value)
        with_runs = operation == "figma-text-runs" or (operation == "figma-text-styles" and type(value) is dict)
        if text is None and with_runs:
            text = _blocked_text(value)
        if text is None and operation == "figma-text-styles":
            text = _style_text(value)
        if text is None and operation == "figma-text-runs":
            batch = _run_templates(value)
            text = _summary_text(batch) if batch else None
        if text is None and with_runs:
            text = _blocked_text(value, shared=True)
        if text is None and with_runs:
            text = _indexed_text(value)
        if text is None:
            return None
        payload = {"text": text}
    elif operation == "figma-validate-cli":
        payload = {"path": value}
    else:
        return None
    digits = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else -1
    payload.update(source_root=str(root),
                   python_profile=f"{sys.implementation.name}:{sys.hexversion}:{sys.getrecursionlimit()}:{digits}")
    receipt = module.NativeProbe.request("--completion-probe", operation, payload)
    if lengths is not None:
        # This view must never supply serialized documents or display sections.
        expected = {"manifest", "problems"} if operation == "figma-bundle-prepare" else {"manifest"}
        if type(receipt) is not dict or set(receipt) != expected or type(receipt["manifest"]) is not dict:
            return None
        counts = receipt["manifest"].get("summary")
        if type(counts) is not dict or list(counts.values())[3:10] != lengths:
            return None
    return receipt


def extraction_rows(operation, value, source_file):
    receipt = request(operation, value, source_file)
    if type(receipt) is not dict or set(receipt) != {"result_json"} or type(receipt["result_json"]) is not str:
        return None
    try:
        rows = json.loads(receipt["result_json"])
        if type(rows) is list and rows:
            if (operation == "figma-bundle-projection" and type(value) is list
                    and len(value) == 2 and value[0] == "named-style-groups"
                    and type(rows[0]) is list and rows[0][:1] == ["named-slots"]):
                return _named_slot_rows(value[1], rows, ("FILL", "TEXT", "EFFECT"))
            if (operation in ("figma-named-fill", "figma-named-text", "figma-named-effect")
                    and type(value) is dict and "named" in value and rows[0] == "named-slots"):
                restored = _named_slot_rows(value["named"], [rows], [operation.split("-")[-1].upper()])
                return None if restored is None else restored[0]
    except (ValueError, RecursionError):
        return None
    return rows if type(rows) is list else None


def bundle_projection(kind, payload, source_file, *, indices=None):
    rows = extraction_rows("figma-bundle-projection", [kind, payload], source_file)
    if rows is None:
        return None
    if indices is not None and (
        any(type(i) is not int or not 0 <= i < indices for i in rows)
        or len(set(rows)) != len(rows)
    ):
        return None
    return rows


def request_text_rows(operation, nodes, source_file):
    if type(nodes) is not list or len(nodes) > 32000 or any(type(node) is not dict for node in nodes):
        return None
    fields = ("type", "name", "characters", "style", "styleOverrideTable")
    if operation == "figma-text-runs":
        fields += ("id", "characterStyleOverrides")
    selected = [{key: node[key] for key in fields if key in node} for node in nodes if node.get("type") == "TEXT"]
    if not selected:
        return []
    receipt = request(operation, selected, source_file)
    if type(receipt) is not dict or set(receipt) != {"rows_json"} or type(receipt["rows_json"]) is not str:
        return None
    try:
        rows = json.loads(receipt["rows_json"])
    except (ValueError, RecursionError):
        return None
    return rows if type(rows) is list and all(type(row) is dict for row in rows) else None


def prepared_indices(operation, rows, source_file, *, fallback=None):
    indices = extraction_rows(operation, rows, source_file)
    if indices is not None and all(
        type(index) is int and 0 <= index < len(rows)
        and (position == 0 or indices[position - 1] < index)
        for position, index in enumerate(indices)
    ):
        return indices
    if fallback is not None:
        return fallback()
    return [index for index, selected in enumerate(rows) if selected]
