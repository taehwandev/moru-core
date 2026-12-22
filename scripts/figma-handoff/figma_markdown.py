from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable

__all__ = ["render_markdown"]


def _format_effect_list(effects: list[dict[str, Any]], fallback: str = "(no details)") -> str:
    parts = []
    for effect in effects:
        effect_type = effect.get("type", "")
        if effect_type in {"DROP_SHADOW", "INNER_SHADOW"}:
            parts.append(
                f"{effect_type}({effect.get('color') or '?'} offset={effect.get('offsetX')},{effect.get('offsetY')} "
                f"r={effect.get('radius')})"
            )
        else:
            parts.append(f"{effect_type}(r={effect.get('radius')})")
    return " ".join(parts) if parts else fallback


def _format_gradient(gradient: dict[str, Any]) -> str:
    stops = " -> ".join(f"{stop.get('hex') or '?'}@{stop.get('position')}" for stop in gradient.get("stops", []))
    handles = " -> ".join(f"{handle.get('x')},{handle.get('y')}" for handle in gradient.get("handlePositions", []))
    angle = gradient.get("angleDegrees")
    details = f" angle={angle}deg" if angle is not None else ""
    details += f" handles={handles}" if handles else ""
    return f"{gradient.get('type', '')}({stops}{details})" if stops else str(gradient.get("type", ""))


def _format_interaction(interaction: dict[str, Any]) -> str:
    trigger = interaction.get("triggerType") or "trigger?"
    action = interaction.get("actionType") or "action?"
    navigation = f"/{interaction['navigation']}" if interaction.get("navigation") else ""
    destination = interaction.get("toNodeId")
    target = ""
    if destination:
        target_name = f" {interaction.get('toName')}" if interaction.get("toName") else ""
        target = f" -> `{destination}`{target_name}"
    transition = interaction.get("transition") if isinstance(interaction.get("transition"), dict) else {}
    bits = [str(value) for value in (transition.get("type"), transition.get("easingType")) if value]
    if transition.get("durationSeconds") is not None:
        bits.insert(1, f"{transition['durationSeconds']}s")
    transition_text = f" ({', '.join(bits)})" if bits else ""
    source = " [transitionNodeID]" if interaction.get("destinationSource") == "transitionNodeID" else ""
    return f"`{interaction['fromNodeId']}` {interaction.get('fromName', '')} {trigger} {action}{navigation}{target}{transition_text}{source}"


def _line_height(style: dict[str, Any]) -> tuple[Any, str]:
    if style.get("lineHeightPx") is not None:
        return style["lineHeightPx"], str(style.get("lineHeightUnit", ""))
    if style.get("lineHeightPercentFontSize") is not None:
        return style["lineHeightPercentFontSize"], "FONT_SIZE_%"
    if style.get("lineHeightPercent") is not None:
        return style["lineHeightPercent"], "PERCENT"
    return None, str(style.get("lineHeightUnit", ""))


def _format_text_style(style: dict[str, Any]) -> str:
    family = style.get("fontFamily") or style.get("fontPostScriptName")
    if not family:
        return " (font information unavailable)"
    line_height, unit = _line_height(style)
    spacing = style.get("letterSpacing")
    spacing_text = f" ls={spacing}({style.get('letterSpacingUnit', '')})" if spacing is not None else ""
    return f" {family} {style.get('fontWeight')} {style.get('fontSize')}px lh={line_height}({unit}){spacing_text}"


def _format_variable_value(value: Any) -> str:
    if isinstance(value, dict) and value.get("hex"):
        return str(value["hex"])
    if isinstance(value, dict) and value.get("alias"):
        resolved = f" = {value['resolvedHex']}" if value.get("resolvedHex") else ""
        return f"-> {value.get('aliasName') or value.get('alias')}{resolved}"
    return str(value)


def _named_color_row(style: dict[str, Any]) -> str:
    values = [*(f"`{value}`" for value in style.get("hexValues", [])), *(_format_gradient(value) for value in style.get("gradientValues", []))]
    details = f" {' '.join(values)}" if values else " (color details unavailable)"
    description = f" — {style['description']}" if style.get("description") else ""
    return f"- `{style['name']}`{details}{description}"


def _referenced_color_row(style: dict[str, Any]) -> str:
    values = [*(f"`{value}`" for value in style.get("hexValues", [])), *(_format_gradient(value) for value in style.get("gradientValues", []))]
    if not values and style.get("hex"):
        values.append(f"`{style['hex']}`")
    if not values and style.get("gradient"):
        values.append(_format_gradient(style["gradient"]))
    details = f" {' '.join(values)}" if values else " (color details unavailable)"
    return f"- `{style['name']}`{details}{' [remote]' if style.get('remote') else ''}"


def _text_candidate_row(style: dict[str, Any]) -> str:
    family = style.get("fontFamily") or style.get("fontPostScriptName") or "unknown"
    line_height, unit = _line_height(style)
    spacing = style.get("letterSpacing")
    spacing_text = f" letterSpacing={spacing}({style.get('letterSpacingUnit', '')})" if spacing is not None else ""
    samples = " / ".join(style.get("samples", [])[:2])
    return (
        f"- `{family}` size={style.get('fontSize')} weight={style.get('fontWeight')} "
        f"lineHeight={line_height}({unit}){spacing_text} align={style.get('textAlignHorizontal', '')} "
        f"x{style['count']} ({samples})"
    )


def _text_run_row(run: dict[str, Any]) -> str:
    text = str(run.get("text", "")).replace("\n", " ")[:60]
    range_info = run.get("range", {})
    return (
        f"- `{run['nodeId']}` {run.get('nodeName', '')} {range_info.get('start')}..{range_info.get('end')} "
        f"`{text}`{_format_text_style(run.get('resolvedStyle', {}))}"
    )


_LAYOUT_DETAILS = (
    "layoutMode", "layoutWrap", "layoutPositioning", "layoutAlign", "layoutGrow",
    "primaryAxisSizingMode", "counterAxisSizingMode", "itemSpacing", "opacity", "rotation",
    "strokeWeight", "strokeAlign",
)


def _format_layout_node(node: dict[str, Any]) -> str:
    details = " ".join(f"{key}={node[key]}" for key in _LAYOUT_DETAILS if node.get(key) is not None)
    paint_details = _format_rendered_paints(node.get("renderedPaints", {}))
    if paint_details:
        details = " ".join(part for part in (details, paint_details) if part)
    parent = f" parent=`{node['parentId']}`" if node.get("parentId") else ""
    return f"`{node['id']}` {node.get('name', '')} ({node.get('type', '')}){parent}{' ' + details if details else ''}"


def _format_rendered_paints(paint_stack: dict[str, Any]) -> str:
    fields: list[str] = []
    for field, paints in paint_stack.items():
        if not isinstance(paints, list):
            continue
        values: list[str] = []
        for paint in paints:
            if not isinstance(paint, dict):
                continue
            if paint.get("hex"):
                values.append(str(paint["hex"]))
            elif isinstance(paint.get("gradient"), dict):
                values.append(_format_gradient(paint["gradient"]))
            else:
                values.append(str(paint.get("type", "")))
        if values:
            fields.append(f"{field}=[{'; '.join(values)}]")
    return " ".join(fields)


def _format_excluded_node(node: dict[str, Any]) -> str:
    reasons = ", ".join(str(reason) for reason in node.get("reasons", [])) or "reason unavailable"
    return f"- `{node.get('id', '')}` {node.get('name', '')} ({node.get('type', '')}) — {reasons}"


def _format_layout_metric(key: str, values: list[dict[str, Any]]) -> str:
    value_text = ", ".join("{}({})".format(item["value"], item["count"]) for item in values[:10])
    return f"- {key}: {value_text}"


def _section(lines: list[str], title: str, rows: Iterable[str], empty: str = "- None") -> None:
    rendered = list(rows)
    lines.extend(["", f"## {title}", "", *(rendered or [empty])])


def _render_visibility_gate(lines: list[str], summary: dict[str, Any]) -> None:
    inventory = summary.get("implementationInventory")
    if not isinstance(inventory, dict):
        _section(
            lines,
            "Implementation Visibility Gate",
            (),
            "- Legacy summary without an implementation inventory. Resolve node and ancestor visibility from `layoutNodes` and the rendered frame before implementation.",
        )
        return

    rendered_node_ids = inventory.get("renderedNodeIds", [])
    excluded_nodes = inventory.get("excludedNodes", [])
    lines.extend(_visibility_policy(len(rendered_node_ids), len(excluded_nodes)))
    _section(
        lines,
        "Do Not Implement — Excluded Nodes",
        (_format_excluded_node(node) for node in excluded_nodes),
    )


def _visibility_policy(rendered, excluded):
    return [
        "", "## Implementation Visibility Gate", "",
        f"- Implement only the {rendered} nodes in `implementationInventory.renderedNodeIds`.",
        f"- Do not implement the {excluded} nodes listed under `excludedNodes`, including their controls, callbacks, actions, assets, or styles.",
        "- A listed component or raw layout node is not implementation evidence unless it is effectively visible in the rendered state.",
    ]


def _render_implementation_checklist(lines: list[str]) -> None:
    lines.extend([
        "", "## Platform-neutral Implementation Checklist", "",
        "- Read the target repository's instructions, screen entry points, navigation, and state ownership first.",
        "- Start from `implementationInventory.renderedNodeIds`; never implement a node in `excludedNodes`.",
        "- Map each visible node's exact `renderedPaints` to the target product's tokens. A nearby token is valid only when it reproduces the same paint stack.",
        "- Implement reusable components from `componentBlueprints` and `components` first.",
        "- Use the full-frame image only as a comparison reference; implement the actual structure and individual assets.",
        "- Before completion, compare visible controls and emitted actions in both directions and require zero unmatched implementation items.",
        "- Follow the target repository's current accessibility, responsive behavior, tests, and preview rules.",
        "", "## Missing State Log", "", "- Add states that Figma does not specify to this section during implementation.",
    ])


_NO_FLOW = "- No prototype transition was found in the Figma JSON. The prototype may have no connection or the API payload may not include it."


def _markdown_overview_reference(summary: dict[str, Any]) -> list[str]:
    meta = summary["meta"]
    lines = [
        "# Figma Handoff", "",
        "This file is a shared implementation reference generated from the Figma REST API. It is not an automatic conversion; it gives iOS and Android implementers a common view of the screen structure and token candidates.",
        "", "## Source", "",
        f"- fileKey: `{meta['fileKey']}`", f"- startNodeId: `{meta['startNodeId']}`", f"- generatedAt: `{meta['generatedAt']}`",
    ]
    if meta.get("sourceUrl"):
        lines.append(f"- sourceUrl: {meta['sourceUrl']}")

    def screen_row(screen: dict[str, Any]) -> str:
        size = f" / {screen['width']}x{screen['height']}" if screen.get("width") is not None and screen.get("height") is not None else ""
        image = f" / image: `{screen['imagePath']}`" if screen.get("imagePath") else ""
        return f"- `{screen['id']}` {screen.get('name', '')} ({screen.get('type', '')}{size}){image}"

    _section(lines, "Screens", (screen_row(screen) for screen in summary["screens"]))
    _render_visibility_gate(lines, summary)
    _section(
        lines, "Prototype Flow Edges",
        (f"- `{edge['fromNodeId']}` {edge.get('fromName', '')} -> `{edge['toNodeId']}`{' ' + edge['toName'] if edge.get('toName') else ''}" for edge in summary["flowEdges"]),
        _NO_FLOW,
    )
    interactions = summary.get("flowInteractions", [])
    interaction_rows = [f"- {_format_interaction(item)}" for item in interactions[:120]]
    if len(interactions) > 120:
        interaction_rows.append(f"- ... and {len(interactions) - 120} more")
    _section(lines, "Prototype Interaction Details", interaction_rows)
    return lines


def _markdown_tokens_reference(summary: dict[str, Any]) -> list[str]:
    lines = []
    tokens = summary.get("designTokens", {})
    _section(lines, "Design Tokens — Color Styles", (_named_color_row(style) for style in tokens.get("colorStyles", [])))
    _section(lines, "Design Tokens — Text Styles", (
        f"- `{style['name']}`{_format_text_style(style)}{' — ' + style['description'] if style.get('description') else ''}"
        for style in tokens.get("textStyles", [])
    ))
    _section(lines, "Design Tokens — Effect Styles", (
        f"- `{style['name']}` {_format_effect_list(style.get('effects', []))}{' — ' + style['description'] if style.get('description') else ''}"
        for style in tokens.get("effectStyles", [])
    ))
    variable_data = tokens.get("variables", {})
    collection_names = {item.get("id", ""): item.get("name", "") for item in variable_data.get("collections", [])}
    variables = variable_data.get("variables", [])
    variable_rows = []
    for variable in variables[:60]:
        modes = variable.get("valuesByMode", {})
        value = next(iter(modes.values()), "") if modes else ""
        name = f"{collection_names.get(variable.get('collectionId', ''), '')}/{variable['name']}"
        variable_rows.append(f"- `{name}` ({variable.get('resolvedType', '')}) = {_format_variable_value(value)}")
    if len(variables) > 60:
        variable_rows.append(f"- ... and {len(variables) - 60} more (see raw/variables.json)")
    _section(lines, "Design Tokens — Variables", variable_rows)

    referenced = summary.get("referencedStyles", {})
    _section(lines, "Referenced Color Styles (from node payload)", (_referenced_color_row(style) for style in referenced.get("colorStyles", [])))
    _section(lines, "Referenced Text Styles (from node payload)", (f"- `{style['name']}`{_format_text_style(style)}{' [remote]' if style.get('remote') else ''}" for style in referenced.get("textStyles", [])))
    _section(lines, "Referenced Effect Styles (from node payload)", (f"- `{style['name']}` {_format_effect_list(style.get('effects', []))}{' [remote]' if style.get('remote') else ''}" for style in referenced.get("effectStyles", [])))

    return lines


def _markdown_candidates_reference(summary: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    components = summary.get("components", [])
    component_rows = []
    for component in components[:60]:
        variants = component.get("variantProperties") or {}
        variant_text = f" [{', '.join(f'{key}={value}' for key, value in variants.items())}]" if variants else ""
        label = component.get("componentSetName") or component.get("name", "")
        component_rows.append(f"- `{component['componentId']}` {label}{variant_text} x{component['usageCount']} ({len(component.get('usedInScreens', []))} screens)")
    _section(lines, "Components (usage order — rendered implementation work list)", component_rows, "- None (no visible instances or component definitions in the payload)")

    blueprint_rows = []
    for blueprint in summary.get("componentBlueprints", [])[:8]:
        size = blueprint.get("size") or {}
        size_text = f" {size.get('w')}x{size.get('h')}" if size else ""
        blueprint_rows.append(f"- `{blueprint['componentId']}` **{blueprint.get('name', '')}**{size_text} x{blueprint['usageCount']}")
        for item in blueprint.get("structure", [])[:24]:
            indent = "  " * item.get("depth", 1)
            reference = f" → comp `{item['componentId']}`" if item.get("componentId") else ""
            asset = f" [asset {item['assetDedupKey'][:14]}]" if item.get("assetDedupKey") else ""
            text = f" \"{item['text']}\"" if item.get("text") else ""
            dims = f" {item['w']}x{item['h']}" if item.get("w") is not None and item.get("h") is not None else ""
            blueprint_rows.append(f"  {indent}- {item.get('name', '')} ({item.get('type', '')}){dims}{reference}{asset}{text}")
    _section(lines, "Component Blueprints (internal structure — assemble from this)", blueprint_rows)

    _section(lines, "Rendered Color Candidates (usage order)", (
        f"- `{color['hex']}` x{color['count']}{' [var: ' + (color.get('boundVariableNames') or color.get('boundVariableIds'))[0] + ']' if (color.get('boundVariableNames') or color.get('boundVariableIds')) else ''} ({', '.join(color.get('sources', [])[:3])})"
        for color in summary["colors"][:20]
    ))
    _section(lines, "Gradient Candidates (rendered nodes only)", (f"- {_format_gradient(item)} x{item['count']} ({', '.join(item.get('sources', [])[:3])})" for item in summary.get("gradients", [])[:20]))
    _section(lines, "Text Style Candidates (usage order)", (_text_candidate_row(style) for style in summary["textStyles"][:20]))
    _section(lines, "Text Override Runs", (_text_run_row(run) for run in summary.get("textRuns", [])[:60]))
    _section(lines, "Effect Candidates", (f"- {_format_effect_list([effect])} x{effect['count']} ({', '.join(effect.get('sources', [])[:2])})" for effect in summary.get("effects", [])[:20]))
    return lines


def _markdown_layout_reference(summary: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    _section(lines, "Layout Metric Candidates", (_format_layout_metric(key, values) for key, values in summary["layoutMetrics"].items()))
    rendered_layout_nodes = [
        node
        for node in summary.get("layoutNodes", [])
        if node.get("effectiveVisible") is not False
    ]
    _section(
        lines,
        "Rendered Layout Nodes (implementation allowlist)",
        (f"- {_format_layout_node(node)}" for node in rendered_layout_nodes[:120]),
    )
    _section(lines, "Unique Icon Inventory (deduplication — avoid duplicate implementations)", (
        f"- {item.get('name', '')}{' (component: ' + item['nearestComponentName'] + ')' if item.get('nearestComponentName') else ''} ({item.get('type', '')}) x{item['usageCount']}{' ⚠️name unclear' if item.get('nameUnclear') else ''}"
        for item in summary.get("assetInventory", [])[:60]
    ))
    _section(lines, "Rendered Asset Candidates", (
        f"- `{asset['id']}` {asset.get('name', '')} ({asset.get('type', '')})"
        f"{' [component: ' + asset['nearestComponentName'] + ']' if asset.get('nearestComponentName') else ''}"
        for asset in summary["assetCandidates"][:50]
    ))
    _render_implementation_checklist(lines)
    _section(lines, "Warnings", (f"- {warning}" for warning in summary["warnings"])) if summary["warnings"] else None
    return lines


def _standalone_sections(summary):
    if type(summary) is not dict or not Path(__file__).with_name("figma_summary_validate.py").is_file():
        return {}
    from figma_summary_validate import _probe

    if _probe is None:
        return {}
    receipt = _probe("figma-bundle-prepare", {"summary": summary, "markdown_only": True}, __file__)
    return _checked_sections(receipt)


def _checked_sections(receipt):
    headers = {
        "overview": ["# Figma Handoff"],
        "tokens": ["", "## Design Tokens — Color Styles"],
        "candidates": ["", "## Components (usage order — rendered implementation work list)"],
        "layout": ["", "## Layout Metric Candidates"],
    }
    if type(receipt) is not dict or set(receipt) - {"markdown_" + name for name in headers}:
        return {}
    result = {}
    for name, header in headers.items():
        lines = receipt.get("markdown_" + name)
        if type(lines) is list and all(type(line) is str for line in lines) and lines[:len(header)] == header:
            result[name] = lines
    return result


def _exclusion_slots(inventory):
    if type(inventory) is not dict:
        return None
    rendered = inventory.get("renderedNodeIds", [])
    excluded = inventory.get("excludedNodes")
    if type(rendered) is not list or type(excluded) is not list or not excluded:
        return None
    remaining = 32000 - len(rendered) - len(excluded)
    if remaining < 0:
        return None
    visits = len(rendered)
    widths = []
    for node in excluded:
        if type(node) is not dict or any(type(node.get(k, "")) is not str for k in ("id", "name", "type")):
            return None
        reasons = node.get("reasons", [])
        if type(reasons) is not list or len(reasons) > remaining or any(type(r) is not str for r in reasons):
            return None
        remaining -= len(reasons)
        visits += 1 + 2 * len(node) + len(reasons)
        # One empty reason produces the default text. Two empty reasons
        # produce the separator, so both slots must be kept.
        widths.append(-1 if reasons == [""] else len(reasons))
    return [len(rendered), widths] if visits > 32000 else None


def _exclusion_template(width):
    reasons = ", ".join(["\0"] * width) if width > 0 else "reason unavailable"
    return "- `\0` \0 (\0) — " + reasons


def _exclusion_packet(slots, has_layout):
    rendered, widths = slots
    counts = {}
    for width in widths:
        counts[width] = counts.get(width, 0) + 1
    # Keep fitting legacy packets. Each NUL occupies six JSON bytes.
    if has_layout:
        size = 0
        for width, count in counts.items():
            line = _exclusion_template(width)
            size += count * (len(line.encode()) + 5 * line.count("\0") + 3)
        if size <= 1024 * 1024:
            return slots
    return [rendered, list(counts), list(counts.values())]


def _bind_exclusions(lines, excluded, slots, packet):
    title = "## Implementation Visibility Gate"
    if lines.count(title) != 1:
        return None
    start = lines.index(title) - 1
    header = _visibility_policy(slots[0], len(excluded)) + ["", "## Do Not Implement — Excluded Nodes", ""]
    first = start + len(header)
    end = first + len(packet[1])
    if lines[start:first] != header or lines[end:end + 2] != ["", "## Prototype Flow Edges"]:
        return None
    templates = {}
    for line, width in zip(lines[first:end], packet[1]):
        if line != _exclusion_template(width):
            return None
        templates[width] = line.replace("\0", "{}")
    bound = lines[:first]
    for node, width in zip(excluded, slots[1]):
        fields = [node.get(key, "") for key in ("id", "name", "type")]
        if width > 0:
            fields.extend(node["reasons"])
        bound.append(templates[width].format(*fields))
    return bound + lines[end:]


def _variable_preview(tokens):
    data = tokens.get("variables") if type(tokens) is dict else None
    if type(data) is not dict:
        return None
    groups, variables = data.get("collections", []), data.get("variables")
    if (type(groups) is not list or type(variables) is not list
            or not 60 < len(variables) <= 32000 - len(groups)):
        return None
    collections = []
    for group in groups:
        if type(group) is not dict or type(group.get("id", "")) is not str:
            return None
        collections.append({"id": group.get("id", ""), "name": group.get("name", "")})
    rows = []
    for var in variables[:60]:
        if type(var) is not dict or type(var.get("name")) is not str or type(var.get("collectionId", "")) is not str:
            return None
        modes = var.get("valuesByMode", {})
        if type(modes) is not dict:
            return None
        # Insertion order selects the displayed value, even if it is false or null.
        first = dict([next(iter(modes.items()))]) if modes else {}
        rows.append({"name": var["name"], "collectionId": var.get("collectionId", ""),
                     "resolvedType": var.get("resolvedType", ""), "valuesByMode": first})
    return len(variables), {"collections": collections, "variables": rows}


def _matches_variable_preview(lines, preview):
    total, data = preview
    title = "## Design Tokens — Variables"
    if lines.count(title) != 1:
        return False
    start = lines.index(title) + 2
    end = start + len(data["variables"])
    if lines[end:end + 3] != [f"- ... and {total - 60} more (see raw/variables.json)",
                              "", "## Referenced Color Styles (from node payload)"]:
        return False
    names = {row["id"]: row["name"] for row in data["collections"]}
    for line, var in zip(lines[start:end], data["variables"]):
        name = f"{names.get(var['collectionId'], '')}/{var['name']}"
        if not line.startswith(f"- `{name}` ({var['resolvedType']}) = "):
            return False
    return True


def _worklist_preview(summary):
    components = summary.get("components", [])
    blueprints = summary.get("componentBlueprints", [])
    if type(components) is not list or type(blueprints) is not list:
        return None
    remaining = 32000 - len(components) - len(blueprints)
    if remaining < 0:
        return None
    counts, widths, visible, plans = [], [], [], []
    for row in components[:60]:
        if type(row) is not dict or type(row.get("componentId")) is not str or "usageCount" not in row:
            return None
        screens = row.get("usedInScreens", [])
        if type(screens) not in (list, dict, str) or len(screens) > remaining:
            return None
        counts.append(len(screens))
        remaining -= len(screens)
        visible.append({k: row[k] for k in ("componentId", "componentSetName", "name", "variantProperties",
                                           "usageCount") if k in row})
    fields = ("depth", "name", "type", "w", "h", "componentId", "assetDedupKey", "text")
    for row in blueprints[:8]:
        if type(row) is not dict or type(row.get("componentId")) is not str or "usageCount" not in row:
            return None
        items = row.get("structure", [])
        if type(items) is not list or len(items) > remaining or any(type(item) is not dict for item in items[:24]):
            return None
        widths.append(len(items))
        remaining -= len(items)
        plan = {k: row[k] for k in ("componentId", "name", "size", "usageCount") if k in row}
        plan["structure"] = [{k: item[k] for k in fields if k in item} for item in items[:24]]
        plans.append(plan)
    if len(components) <= 60 and len(blueprints) <= 8 and not any(n > 24 for n in widths) and not any(counts):
        return None
    return [len(components), len(blueprints), counts, widths], visible, plans


def _matches_worklist(lines, preview):
    spec, components, blueprints = preview
    i = 3
    for row, count in zip(components, spec[2]):
        if (i >= len(lines) or not lines[i].startswith(f"- `{row['componentId']}` ")
                or not lines[i].endswith(f" x{row['usageCount']} ({count} screens)")):
            return False
        i += 1
    i += not components
    if lines[i:i + 3] != ["", "## Component Blueprints (internal structure — assemble from this)", ""]:
        return False
    i += 3
    for row in blueprints:
        if (i >= len(lines) or not lines[i].startswith(f"- `{row['componentId']}` **")
                or not lines[i].endswith(f" x{row['usageCount']}")):
            return False
        i += 1 + len(row["structure"])
    i += not blueprints
    return lines[i:i + 3] == ["", "## Rendered Color Candidates (usage order)", ""]


def _prototype_preview(summary):
    edges = summary.get("flowEdges")
    actions = summary.get("flowInteractions", [])
    if (type(edges) is not list or type(actions) is not list or len(edges) > 32000 - len(actions)
            or (len(actions) <= 120 and len(edges) <= 120)):
        return None
    unique, order, rows = {}, [], []
    for edge in edges:
        if type(edge) is not dict:
            return None
        for key in ((edge.get("fromNodeId"), edge.get("fromName", "")),
                    (edge.get("toNodeId"), edge.get("toName", ""))):
            if type(key[0]) is not str or type(key[1]) is not str:
                return None
            if key not in unique:
                unique[key] = len(unique)
                rows.extend(key)
            order.append(unique[key])
    visible = []
    fields = ("fromNodeId", "fromName", "triggerType", "actionType", "navigation", "toNodeId",
              "toName", "destinationSource")
    for row in actions[:120]:
        if type(row) is not dict or type(row.get("fromNodeId")) is not str:
            return None
        item = {k: row[k] for k in fields if k in row}
        transition = row.get("transition")
        if isinstance(transition, dict):
            if type(transition) is not dict:
                return None
            item["transition"] = {k: transition[k] for k in ("type", "easingType", "durationSeconds") if k in transition}
        visible.append(item)
    return [len(actions), order], rows, visible


def _matches_prototype(lines, preview):
    (total, order), endpoints, visible = preview
    title = "## Prototype Flow Edges"
    if lines.count(title) != 1:
        return False
    start = lines.index(title) + 2
    end = start + max(1, len(order) // 2)
    if lines[end:end + 3] != ["", "## Prototype Interaction Details", ""]:
        return False
    if not order and lines[start] != _NO_FLOW:
        return False
    sources, targets = {}, {}
    for i in range(0, len(order), 2):
        src, dst = order[i], order[i + 1]
        if src not in sources:
            sources[src] = f"- `{endpoints[2 * src]}` {endpoints[2 * src + 1]} -> "
        if dst not in targets:
            name = endpoints[2 * dst + 1]
            targets[dst] = f"`{endpoints[2 * dst]}`" + (" " + name if name else "")
        line = lines[start + i // 2]
        if (len(line) != len(sources[src]) + len(targets[dst])
                or not line.startswith(sources[src]) or not line.endswith(targets[dst])):
            return False
    details = lines[end + 3:]
    if not visible:
        return details == ["- None"]
    if total > 120:
        if details[-1:] != [f"- ... and {total - 120} more"]:
            return False
        details = details[:-1]
    return len(details) == len(visible) and all(
        line.startswith(f"- `{row['fromNodeId']}` ") for line, row in zip(details, visible))


_STYLE_FIELDS = {
    "colorStyles": ("hexValues", "gradientValues", "hex", "gradient"),
    "textStyles": ("fontFamily", "fontPostScriptName", "fontWeight", "fontSize", "lineHeightPx",
                   "lineHeightUnit", "lineHeightPercentFontSize", "lineHeightPercent", "letterSpacing",
                   "letterSpacingUnit"),
    "effectStyles": ("effects",),
}


def _style_preview(summary):
    groups, edits = [], {}
    remaining = 32000
    for owner in ("designTokens", "referencedStyles"):
        data = summary.get(owner, {})
        if type(data) is not dict:
            return None
        remote = owner == "referencedStyles"
        for kind, fields in _STYLE_FIELDS.items():
            rows = data.get(kind, [])
            if type(rows) is not list or len(rows) > remaining:
                return None
            remaining -= len(rows)
            groups.append(None)
            if len(rows) < 2:
                continue
            names, suffixes, values = [], [], []
            for row in rows:
                if type(row) is not dict or type(row.get("name")) is not str:
                    return None
                suffix = row.get("remote", False) if remote else row.get("description", "")
                if type(suffix) is not (bool if remote else str):
                    return None
                names.append(row["name"])
                suffixes.append(suffix)
                values.append({k: row[k] for k in fields if k in row})
            try:
                from figma_native_probe import _intern_templates
            except ImportError:
                return None
            shared = _intern_templates(values, charge_repeats=True)
            if shared is not None:
                templates, order = shared
                edits.setdefault(owner, {})[kind] = templates
                groups[-1] = [order, names, suffixes]
    return (groups, edits) if edits else None


def _matches_styles(lines, groups):
    titles = ["## Design Tokens — " + kind + " Styles" for kind in ("Color", "Text", "Effect")]
    titles += ["## Referenced " + kind + " Styles (from node payload)" for kind in ("Color", "Text", "Effect")]
    for i, (title, group) in enumerate(zip(titles, groups)):
        if group is None:
            continue
        if lines.count(title) != 1:
            return False
        start = lines.index(title) + 2
        order, names, suffixes = group
        end = start + len(order)
        if i == 5:
            if end != len(lines):
                return False
        elif lines[end:end + 3] != ["", "## Design Tokens — Variables" if i == 2 else titles[i + 1], ""]:
            return False
        seen = {}
        for line, index, name, extra in zip(lines[start:end], order, names, suffixes):
            head = f"- `{name}`"
            tail = (" [remote]" if i >= 3 else " — " + extra) if extra else ""
            if not line.startswith(head) or not line.endswith(tail):
                return False
            detail = line[len(head):len(line) - len(tail)]
            if not detail.startswith(" ") or seen.setdefault(index, detail) != detail:
                return False
    return True


def _screen_preview(screens):
    if type(screens) is not list or not 1 < len(screens) <= 32000 // 2:
        return None
    remaining = 1024 * 1024
    labels, shapes = [], []
    for screen in screens:
        if type(screen) is not dict:
            return None
        key, name, kind = screen.get("id"), screen.get("name", ""), screen.get("type", "")
        path = screen.get("imagePath")
        width, height = screen.get("width"), screen.get("height")
        if (type(key) is not str or "\0" in key or type(name) is not str or type(kind) is not str
                or type(path) not in (str, type(None))
                or any(type(n) not in (int, float, type(None)) for n in (width, height))):
            return None
        remaining -= len(key) + len(name) + 1
        if remaining < 0:
            return None
        # Split only at the first separator. Names can contain arbitrary text.
        labels.append(key + "\0" + name)
        shapes.append(dict(type=kind, width=width, height=height, imagePath="\0" if path else None))
    try:
        from figma_native_probe import _intern_templates
    except ImportError:
        return None
    shared = _intern_templates(shapes, charge_repeats=True)
    if shared is None:
        return None
    templates, order = shared
    return [labels, order], templates


def _bind_screens(lines, screens, preview):
    title = "## Screens"
    if lines.count(title) != 1:
        return None
    start = lines.index(title) + 2
    end = start + len(screens)
    if lines[end:end + 3] != ["", "## Implementation Visibility Gate", ""]:
        return None
    (_, order), shapes = preview
    suffixes = []
    for shape in shapes:
        w, h = shape["width"], shape["height"]
        size = f" / {w}x{h}" if w is not None and h is not None else ""
        image = " / image: `\0`" if shape["imagePath"] else ""
        suffixes.append(f" ({shape['type']}{size}){image}")
    bound = lines[:start]
    for screen, slot, line in zip(screens, order, lines[start:end]):
        head = f"- `{screen['id']}` {screen.get('name', '')}"
        suffix = suffixes[slot]
        if len(line) != len(head) + len(suffix) or not line.startswith(head) or not line.endswith(suffix):
            return None
        if screen.get("imagePath"):
            line = line[:-2] + screen["imagePath"] + "`"
        bound.append(line)
    return bound + lines[end:]


_DISPLAY_LIMITS = {"colors": 20, "gradients": 20, "textStyles": 20, "textRuns": 60,
                   "effects": 20, "assetInventory": 60, "assetCandidates": 50}


def _display_totals(summary, metrics):
    groups = [summary.get(key, []) for key in _DISPLAY_LIMITS]
    if any(type(rows) is not list for rows in groups):
        return None
    if (all(len(rows) <= cap for rows, cap in zip(groups, _DISPLAY_LIMITS.values()))
            and all(len(rows) <= 10 for rows in metrics.values())):
        return None
    totals = list(map(len, groups))
    totals.extend(map(len, metrics.values()))
    return totals if sum(totals) <= 32000 else None


def _trim_sources(view):
    for key, limits in (("colors", {"sources": 3, "boundVariableNames": 1, "boundVariableIds": 1}),
                        ("gradients", {"sources": 3}), ("effects", {"sources": 2}), ("textStyles", {"samples": 2})):
        for index, row in enumerate(view.get(key, [])):
            if type(row) is dict:
                fields = {k: row[k][:n] for k, n in limits.items() if type(row.get(k)) in (list, str)}
                view[key][index] = {**row, **fields}


def _display_sections(receipt, view):
    cuts = receipt.get("display_rows")
    expected = [len(view.get(k, [])) for k in _DISPLAY_LIMITS]
    expected.extend(map(len, view["layoutMetrics"].values()))
    if type(cuts) is not list or any(type(n) is not int for n in cuts) or cuts != expected:
        return {}
    sections = _checked_sections({k: v for k, v in receipt.items() if k not in ("layout_rows", "display_rows")})
    return sections if _matches_display(sections, view) else {}


def _matches_display(sections, view):
    candidates = sections.get("candidates", [])
    layout = sections.get("layout", [])
    titles = ("Rendered Color Candidates (usage order)", "Gradient Candidates (rendered nodes only)",
              "Text Style Candidates (usage order)", "Text Override Runs", "Effect Candidates",
              "Unique Icon Inventory (deduplication — avoid duplicate implementations)", "Rendered Asset Candidates")
    for i, (key, title) in enumerate(zip(_DISPLAY_LIMITS, titles)):
        lines = layout if key in ("assetInventory", "assetCandidates") else candidates
        header = "## " + title
        if lines.count(header) != 1:
            return False
        start = lines.index(header) + 2
        rows = view.get(key, [])
        end = start + max(1, len(rows))
        if end > len(lines) or (not rows and lines[start:end] != ["- None"]):
            return False
        if key == "effects":
            if end != len(lines):
                return False
        elif lines[end:end + 2] != ["", "## " + (titles[i + 1] if i + 1 < len(titles)
                                                   else "Platform-neutral Implementation Checklist")]:
            return False
        field = {"colors": "hex", "textRuns": "nodeId", "assetCandidates": "id"}.get(key)
        for line, row in zip(lines[start:end], rows):
            if type(row) is not dict or not line.startswith("- "):
                return False
            if field and (field not in row or not line.startswith(f"- `{row[field]}` ")):
                return False
    metrics = view["layoutMetrics"]
    end = 3 + max(1, len(metrics))
    return (layout[end:end + 2] == ["", "## Rendered Layout Nodes (implementation allowlist)"]
            and all(line.startswith(f"- {key}: ") for line, key in zip(layout[3:end], metrics)))


def _dense_sections(summary):
    """Project only the display operands of oversized reports."""
    if type(summary) is not dict or os.environ.get("MORU_LAUNCHER_BACKEND") == "python":
        return {}
    preview = _variable_preview(summary.get("designTokens"))
    worklist = _worklist_preview(summary)
    prototype = _prototype_preview(summary)
    styles = _style_preview(summary)
    screens = _screen_preview(summary.get("screens"))
    slots = _exclusion_slots(summary.get("implementationInventory"))
    nodes = summary.get("layoutNodes", [])
    metrics = summary.get("layoutMetrics")
    if (type(metrics) is not dict or len(metrics) > 32000
            or any(type(values) is not list for values in metrics.values())
            or type(nodes) is not list or len(nodes) > 32000
            or any(type(node) is not dict for node in nodes)
            or not Path(__file__).with_name("figma_summary_validate.py").is_file()):
        return {}
    totals = None
    if (preview is None and worklist is None and prototype is None and styles is None and screens is None
            and (len(nodes) <= 120 or sum(1 + 2 * len(node) for node in nodes) <= 32000)):
        totals = _display_totals(summary, metrics)
        if totals is None and slots is None:
            return {}
    from figma_summary_validate import _probe

    if _probe is None:
        return {}
    fields = ("id", "name", "type", "parentId", "renderedPaints", *_LAYOUT_DETAILS)
    flags = "".join("0" if node.get("effectiveVisible") is False else "1" for node in nodes)
    samples = {}
    for i, flag in enumerate(flags):
        if flag == "1":
            samples[str(i)] = {key: nodes[i][key] for key in fields if key in nodes[i]}
            if len(samples) == 120:
                break
    view = {k: summary[k] for k in (
        "meta", "screens", "implementationInventory", "flowEdges", "flowInteractions", "designTokens",
        "referencedStyles", "warnings") if k in summary}
    view["layoutMetrics"] = {key: values[:10] for key, values in metrics.items()}
    for key, limit in (("components", 60), ("componentBlueprints", 8), *_DISPLAY_LIMITS.items()):
        if key in summary:
            if type(summary[key]) is not list:
                return {}
            view[key] = summary[key][:limit]
    packet = {"markdown_view": view, "visibility": flags, "samples": samples}
    if totals is not None:
        packet["display_totals"] = totals
        _trim_sources(view)
    if screens is not None:
        packet["screen_groups"], view["screens"] = screens
    if prototype is not None:
        packet["prototype"], view["flowEdges"], view["flowInteractions"] = prototype
    if worklist is not None:
        packet["worklist"], view["components"], view["componentBlueprints"] = worklist
    if preview is not None:
        packet["variable_total"], data = preview
        view["designTokens"] = dict(view["designTokens"], variables=data)
    if styles is not None:
        packet["style_groups"], edits = styles
        for owner, replacements in edits.items():
            view[owner] = {**view[owner], **replacements}
    if slots is not None:
        del view["implementationInventory"]
        packet["exclusions"] = _exclusion_packet(slots, bool(flags))
    receipt = _probe("figma-bundle-prepare", packet, __file__)
    positions = receipt.get("layout_rows") if type(receipt) is dict else None
    if (type(positions) is not list or any(type(i) is not int for i in positions)
            or positions != list(map(int, samples))):
        return {}
    if preview is not None:
        total = receipt.get("variable_total")
        if type(total) is not int or total != preview[0]:
            return {}
        receipt = {k: v for k, v in receipt.items() if k != "variable_total"}
    if worklist is not None:
        sizes = receipt.get("component_rows")
        if (type(sizes) is not list or any(type(n) is not int for n in sizes)
                or sizes != [len(worklist[1]), *(len(row["structure"]) for row in worklist[2])]):
            return {}
        receipt = {k: v for k, v in receipt.items() if k != "component_rows"}
    sections = (_display_sections(receipt, view) if totals is not None
                else _checked_sections({k: v for k, v in receipt.items() if k != "layout_rows"}))
    if screens is not None and "overview" in sections:
        overview = _bind_screens(sections.pop("overview"), summary["screens"], screens)
        if overview is not None:
            sections["overview"] = overview
    if styles is not None and "tokens" in sections and not _matches_styles(sections["tokens"], styles[0]):
        del sections["tokens"]
    if prototype is not None and "overview" in sections and not _matches_prototype(sections["overview"], prototype):
        del sections["overview"]
    if worklist is not None and "candidates" in sections and not _matches_worklist(sections["candidates"], worklist):
        del sections["candidates"]
    if preview is not None and "tokens" in sections and not _matches_variable_preview(sections["tokens"], preview):
        del sections["tokens"]
    if slots is not None and "overview" in sections:
        overview = _bind_exclusions(sections.pop("overview"), summary["implementationInventory"]["excludedNodes"],
                                    slots, packet["exclusions"])
        if overview is not None:
            sections["overview"] = overview
    lines = sections.get("layout", [])
    title = "## Rendered Layout Nodes (implementation allowlist)"
    if title not in lines:
        return {}
    start = lines.index(title) + 2
    end = start + max(1, len(positions))
    if lines[end:end + 2] != ["", "## Unique Icon Inventory (deduplication — avoid duplicate implementations)"]:
        return {}
    if not positions and lines[start:end] != ["- None"]:
        return {}
    for line, node in zip(lines[start:end], samples.values()):
        if type(node.get("id")) is not str or not line.startswith(f"- `{node['id']}` "):
            return {}
    return sections


def render_markdown(
    summary: dict[str, Any], *, overview: list[str] | None = None, tokens: list[str] | None = None,
    candidates: list[str] | None = None, layout: list[str] | None = None,
) -> str:
    if overview is tokens is candidates is layout is None:
        return _render_sections(summary, **_standalone_sections(summary))
    return _render_sections(summary, overview=overview, tokens=tokens, candidates=candidates, layout=layout)


def _render_sections(
    summary: dict[str, Any], *, overview: list[str] | None = None, tokens: list[str] | None = None,
    candidates: list[str] | None = None, layout: list[str] | None = None,
) -> str:
    if overview is tokens is candidates is layout is None:
        dense = _dense_sections(summary)
        overview, tokens, candidates, layout = (dense.get(k) for k in ("overview", "tokens", "candidates", "layout"))
    sections = (
        (overview, _markdown_overview_reference), (tokens, _markdown_tokens_reference),
        (candidates, _markdown_candidates_reference), (layout, _markdown_layout_reference),
    )
    lines = [line for native, reference in sections for line in (reference(summary) if native is None else native)]
    return "\n".join(lines) + "\n"
