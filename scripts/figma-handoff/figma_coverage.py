"""Fidelity coverage calculation for Figma handoff summaries."""

from __future__ import annotations

import math
from typing import Any

from figma_native_probe import bundle_projection


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _sequence(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _coverage_sections(sections):
    if not sections:
        return {}
    if len(sections) == 1:
        key, payload = next(iter(sections.items()))
        return {key: bundle_projection(key, payload, __file__)}
    rows = bundle_projection("coverage-batch", sections, __file__)
    if type(rows) is not list or len(rows) != len(sections):
        return {}
    results = {}
    for row in rows:
        if (type(row) is not list or len(row) != 2 or type(row[0]) is not str
                or row[0] not in sections or row[0] in results):
            return {}
        results[row[0]] = row[1] if type(row[1]) is list else None
    return results


def _component_counts(components, counts):
    if (counts and len(counts) == 2 and type(counts[1]) is int and 0 <= counts[1] <= len(components)
            and (type(counts[0]) is int or (type(counts[0]) is float and math.isfinite(counts[0])
                 and any(type(row.get("usageCount")) is float for row in components)))
            and counts[0] >= 0):
        instances, variants = counts
    else:
        instances = sum(item.get("usageCount", 0) for item in components
                        if _is_number(item.get("usageCount", 0)))
        variants = sum(1 for item in components if item.get("variantProperties"))
    return instances, variants


def coverage_report(summary: Any) -> dict[str, Any]:
    root = _mapping(summary)
    layout_nodes = [item for item in _sequence(root.get("layoutNodes")) if isinstance(item, dict)]
    candidates = _sequence(root.get("assetCandidates"))
    warnings = [warning for warning in _sequence(root.get("warnings")) if isinstance(warning, str)]
    variables = _sequence(_mapping(_mapping(root.get("designTokens")).get("variables")).get("variables"))
    components = [item for item in _sequence(root.get("components")) if isinstance(item, dict)]
    inventory = [item for item in _sequence(root.get("assetInventory")) if isinstance(item, dict)]
    implementation_inventory = _mapping(root.get("implementationInventory"))
    ids = _sequence(implementation_inventory.get("renderedNodeIds"))
    excluded = _sequence(implementation_inventory.get("excludedNodes"))
    sections = {}
    if candidates:
        sections["asset-coverage"] = candidates
    if inventory:
        sections["icon-coverage"] = inventory
    if ids or excluded:
        sections["implementation-coverage"] = [ids, excluded]
    if layout_nodes or warnings:
        sections["layout-coverage"] = [layout_nodes, warnings]
    if components:
        sections["component-coverage"] = components
    results = _coverage_sections(sections)
    counts = results.get("asset-coverage")
    keys = ("total", "withPath", "imageFillTotal", "imageFillWithPath",
            "withFallbackChain", "withNearestComponent")
    if (counts and len(counts) == len(keys)
            and all(type(n) is int and 0 <= n <= counts[0] <= len(candidates) for n in counts)
            and counts[3] <= min(counts[1], counts[2])):
        asset_stats = dict(zip(keys, counts))
    else:
        assets = [item for item in candidates if isinstance(item, dict)]
        unique_assets: dict[str, dict[str, Any]] = {}
        for asset in assets:
            asset_id = asset.get("id")
            if isinstance(asset_id, str) and asset_id and asset_id not in unique_assets:
                unique_assets[asset_id] = asset
        asset_values = list(unique_assets.values())
        image_fills = [asset for asset in asset_values if asset.get("imageRefs")]
        asset_stats = {
            "total": len(asset_values),
            "withPath": sum(bool(item.get("assetPath")) for item in asset_values),
            "imageFillTotal": len(image_fills),
            "imageFillWithPath": sum(bool(item.get("assetPath")) for item in image_fills),
            "withFallbackChain": sum(bool(item.get("renderFallbackIds")) for item in asset_values),
            "withNearestComponent": sum(bool(item.get("nearestComponentName")) for item in asset_values),
        }
    stats = results.get("icon-coverage")
    if (stats and len(stats) == 3 and all(type(n) is int for n in stats)
            and 0 <= stats[2] <= stats[1] <= stats[0] == len(inventory)):
        icons = dict(zip(("unique", "nameUnclear", "namedByComponent"), stats))
    else:
        icons = {
            "unique": len(inventory),
            "nameUnclear": sum(bool(item.get("nameUnclear")) for item in inventory),
            "namedByComponent": sum(
                bool(item.get("nameUnclear") and item.get("nearestComponentName"))
                for item in inventory
            ),
        }
    totals = results.get("implementation-coverage")
    if (totals and len(totals) == 2 and all(type(n) is int for n in totals)
            and 0 <= totals[0] <= len(ids) and 0 <= totals[1] <= len(excluded)):
        rendered_count, excluded_count = totals
    else:
        rendered_count = len({item for item in ids if isinstance(item, str)})
        excluded_count = sum(isinstance(item, dict) for item in excluded)

    layout_keys = ("withRenderedPaints", "withOpacity", "withStrokeWeight",
                   "withRotation", "withRenderBounds", "withConstraints")
    projection = results.get("layout-coverage")
    if (projection and len(projection) == 8
            and all(type(n) is int and 0 <= n <= len(layout_nodes) for n in projection[:6])
            and all(type(n) is int and 0 <= n <= len(warnings) for n in projection[6:])):
        layout_counts = dict(zip(layout_keys, projection[:6]))
        asset_warning_count, variable_warning_count = projection[6:]
    else:
        fields = ("opacity", "strokeWeight", "rotation", "absoluteRenderBounds", "constraints")
        layout_counts = {"withRenderedPaints": sum(bool(node.get("renderedPaints")) for node in layout_nodes)}
        for key, field in zip(layout_keys[1:], fields):
            layout_counts[key] = sum(node.get(field) is not None for node in layout_nodes)
        asset_warning_count = sum("not renderable standalone" in warning for warning in warnings)
        variable_warning_count = sum("Variables" in warning or "variables" in warning for warning in warnings)
    instances, variants = _component_counts(components, results.get("component-coverage"))
    return {
        "screens": len(_sequence(root.get("screens"))),
        "components": {
            "total": len(components),
            "instances": instances,
            "withVariant": variants,
            "blueprints": len(_sequence(root.get("componentBlueprints"))),
        },
        "layoutNodes": {
            "total": len(layout_nodes),
            "rendered": rendered_count if implementation_inventory else len(layout_nodes),
            "excluded": excluded_count,
            **layout_counts,
        },
        "colors": len(_sequence(root.get("colors"))),
        "gradients": len(_sequence(root.get("gradients"))),
        "textStyles": len(_sequence(root.get("textStyles"))),
        "textRuns": len(_sequence(root.get("textRuns"))),
        "effects": len(_sequence(root.get("effects"))),
        "assets": asset_stats,
        "iconInventory": icons,
        "variables": {"count": len(variables), "metadataAvailable": bool(variables)},
        "warnings": {
            "total": len(warnings),
            "assetNotRenderable": asset_warning_count,
            "variables": variable_warning_count,
            "other": len(warnings) - asset_warning_count - variable_warning_count,
        },
    }
