from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from figma_native_probe import request as _probe
from figma_util import normalize_node_id

__all__ = ["AssetAnalysis"]

_SIGNATURE_FIELDS = (
    "type", "name", "size", "absoluteBoundingBox", "fills", "strokes",
    "strokeWeight", "strokeAlign", "individualStrokeWeights", "cornerRadius",
    "rectangleCornerRadii", "effects", "opacity", "blendMode", "fillGeometry", "strokeGeometry",
)
_INVENTORY_FIELDS = ("dedupKey", "id", "type", "imageRefs", "name", "nearestComponentName")
_ANCESTRY_FIELDS = ("id", "name", "componentId")


def _native_assets(operation: str, payload: Any) -> list[dict[str, Any]] | None:
    receipt = _probe(operation, payload, __file__)
    if type(receipt) is not dict or set(receipt) != {"assets_json"} or type(receipt["assets_json"]) is not str:
        return None
    return _decoded_assets(receipt["assets_json"])


def _decoded_assets(encoded):
    if type(encoded) is not str:
        return None
    try:
        assets = json.loads(encoded)
    except (ValueError, RecursionError):
        return None
    if type(assets) is list and all(type(row) is dict for row in assets):
        return assets
    return None


def _asset_dedup_key(node: dict[str, Any], image_refs: list[str]) -> str:
    if image_refs:
        return "img:" + ",".join(sorted(image_refs))
    signature = {field: node[field] for field in _SIGNATURE_FIELDS if field in node}
    digest = hashlib.sha1(json.dumps(signature, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return "vec:" + digest


_GENERIC_NAME_PREFIXES = (
    "vector", "rectangle", "group", "union", "ellipse", "subtract", "frame",
    "mask", "shape", "path", "intersect", "exclude", "line",
)


def _is_generic_name(name: Any) -> bool:
    text = str(name or "").strip().lower()
    return not text or any(text.startswith(prefix) for prefix in _GENERIC_NAME_PREFIXES)


def _pick_representative_name(names: list[str], nearest_names: list[str]) -> str:
    for name in names:
        if not _is_generic_name(name):
            return name
    if nearest_names:
        return nearest_names[0]
    return names[0] if names else ""


def _build_asset_inventory(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if type(candidates) is list and 0 < len(candidates) <= 32000 and all(type(row) is dict for row in candidates):
        # Geometry, export settings and render ancestors do not affect grouping.
        payload = [{key: row[key] for key in _INVENTORY_FIELDS if key in row} for row in candidates]
        receipt = _probe("figma-asset-inventory", payload, __file__)
        if type(receipt) is dict and set(receipt) == {"groups"}:
            assets = _restore_groups(payload, receipt["groups"])
            if assets is not None:
                return assets
        if type(receipt) is dict and set(receipt) == {"assets_json"}:
            assets = _decoded_assets(receipt["assets_json"])
            if assets is not None and _matches_inventory(candidates, assets):
                return assets
    return _build_asset_inventory_reference(candidates)


def _restore_groups(rows, groups):
    if (type(groups) is not list or not 0 < len(groups) <= len(rows) or 4 * len(rows) + 3 > 32000
            or any(type(row.get(k, "")) is not str for row in rows
                   for k in ("dedupKey", "id", "name", "type", "nearestComponentName"))):
        return None
    seen = bytearray(len(rows))
    keys, inventory, previous = set(), [], None
    for group in groups:
        if type(group) is not list or len(group) != 4:
            return None
        members, specific, nearest, first = group
        if (type(members) is not list or not members or len(members) > len(rows)
                or any(i is not None and type(i) is not int for i in group[1:])):
            return None
        last, ids, key = -1, [], None
        for i in members:
            if type(i) is not int or not last < i < len(rows) or seen[i]:
                return None
            seen[i], last = 1, i
            row = rows[i]
            if key is None:
                key = row.get("dedupKey")
                if type(key) is not str or not key or key in keys:
                    return None
                keys.add(key)
            if row.get("dedupKey") != key:
                return None
            if row.get("id"):
                ids.append(row["id"])
        # Check each selected position against the first eligible member.
        if (first != next((i for i in members if rows[i].get("name")), None)
                or nearest != next((i for i in members if rows[i].get("nearestComponentName")), None)
                or specific != next((i for i in members if not _is_generic_name(rows[i].get("name"))), None)):
            return None
        rank = (-len(ids), key)
        if previous is not None and rank <= previous:
            return None
        previous = rank
        source = rows[members[0]]
        label = rows[nearest]["nearestComponentName"] if nearest is not None else ""
        representative = (rows[specific]["name"] if specific is not None else
                          label or (rows[first]["name"] if first is not None else ""))
        entry = {"dedupKey": key, "name": representative, "type": source.get("type", ""),
                 "usageCount": len(ids), "nodeIds": ids, "nameUnclear": specific is None}
        if source.get("imageRefs"):
            entry["imageRefs"] = source["imageRefs"]
        if label:
            entry["nearestComponentName"] = label
        inventory.append(entry)
    return inventory if all(seen) else None


def _build_asset_inventory_reference(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for candidate in candidates:
        key = candidate.get("dedupKey") or candidate.get("id") or ""
        group = groups.get(key)
        if group is None:
            group = {
                "type": candidate.get("type", ""),
                "nodeIds": [],
                "names": [],
                "imageRefs": candidate.get("imageRefs") or [],
                "nearestNames": [],
            }
            groups[key] = group
            order.append(key)
        if candidate.get("id"):
            group["nodeIds"].append(candidate["id"])
        if candidate.get("name"):
            group["names"].append(str(candidate["name"]))
        nearest = candidate.get("nearestComponentName")
        if nearest:
            group["nearestNames"].append(str(nearest))

    inventory: list[dict[str, Any]] = []
    for key in order:
        group = groups[key]
        entry: dict[str, Any] = {
            "dedupKey": key,
            "name": _pick_representative_name(group["names"], group["nearestNames"]),
            "type": group["type"],
            "usageCount": len(group["nodeIds"]),
            "nodeIds": group["nodeIds"],
            "nameUnclear": all(_is_generic_name(name) for name in group["names"]) if group["names"] else True,
        }
        if group["imageRefs"]:
            entry["imageRefs"] = group["imageRefs"]
        if group["nearestNames"]:
            entry["nearestComponentName"] = group["nearestNames"][0]
        inventory.append(entry)
    inventory.sort(key=lambda entry: (-entry["usageCount"], entry["dedupKey"]))
    return inventory


def _summarize_asset_candidates(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    assets, _ = _native_asset_candidates(nodes)
    return _summarize_asset_candidates_reference(nodes) if assets is None else assets


def _ancestry_payload(documents):
    from figma_layout_analysis import _layout_documents

    if len(documents) > 32000 or any(type(key) is not str for key in documents):
        return None
    roots = list(documents.values())
    projected = _layout_documents(roots, fields=_ANCESTRY_FIELDS)
    if projected is roots:
        return None
    if type(projected) is dict:
        # Fetched screen keys can differ from root IDs. They exclude render
        # fallbacks but do not change which duplicate wins the ancestry walk.
        return {"document_forest": [list(documents), projected]}
    return {"documents": dict(zip(documents, projected))}


def _candidate_batches(nodes: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    assets = _native_assets("figma-asset-candidates", nodes) if len(nodes) <= 32000 else None
    if assets is not None or len(nodes) <= 1:
        return assets
    midpoint = len(nodes) // 2
    left = _candidate_batches(nodes[:midpoint])
    if left is None:
        return None
    right = _candidate_batches(nodes[midpoint:])
    return None if right is None else left + right


def _native_asset_candidates(
    nodes: list[dict[str, Any]],
    *,
    documents: dict[str, dict[str, Any]] | None = None,
    component_labels: dict[str, str] | None = None,
) -> tuple[list[dict] | None, list[dict] | None]:
    if (os.environ.get("MORU_LAUNCHER_BACKEND") == "python" or type(nodes) is not list
            or not nodes or any(type(node) is not dict for node in nodes)):
        return None, None
    fields = ("id", "exportSettings", *_SIGNATURE_FIELDS)
    projected = [{key: node[key] for key in fields if key in node} for node in nodes]
    if documents is None:
        return _candidate_batches(projected), None
    if len(nodes) > 32000:
        return None, None
    ancestry = _ancestry_payload(documents)
    if ancestry is None:
        return None, None
    receipt = _probe("figma-asset-candidates", {
        "nodes": projected, **ancestry, "component_labels": component_labels or {},
    }, __file__)
    if type(receipt) is not dict or set(receipt) not in ({"assets_json"}, {"assets_json", "inventory_json"}):
        return None, None
    candidates = _decoded_assets(receipt.get("assets_json"))
    if candidates is None:
        return None, None
    inventory = _decoded_assets(receipt.get("inventory_json"))
    if inventory is not None and not _matches_inventory(candidates, inventory):
        inventory = None
    return candidates, inventory


def _split_asset_context(nodes, documents, labels):
    # Geometry can be batched independently. First-seen parents, screen
    # exclusions and component labels must share the complete document index.
    if (os.environ.get("MORU_LAUNCHER_BACKEND") == "python" or type(nodes) is not list
            or not 1 < len(nodes) <= 32000 or any(type(node) is not dict for node in nodes)):
        return None, None
    ancestry = _ancestry_payload(documents)
    if ancestry is None:
        return None, None
    candidates = _summarize_asset_candidates(nodes)
    if len(candidates) > len(nodes):
        return None, None
    context = {**ancestry, "component_labels": labels or {}}
    return _attach_asset_ancestry(candidates, context), candidates


def _attach_asset_ancestry(candidates, context):
    if not candidates:
        return None
    fields = {"id", "type", "name", "exportSettings", "imageRefs", "dedupKey"}
    ids = []
    for row in candidates:
        if (set(row) != fields or type(row["id"]) is not str or type(row["dedupKey"]) is not str
                or not row["dedupKey"].startswith(("vec:", "img:")) or type(row["imageRefs"]) is not list
                or any(type(ref) is not str for ref in row["imageRefs"])):
            return None
        ids.append(row["id"])
    receipt = _probe("figma-asset-candidates", {"asset_ids": ids, **context}, __file__)
    if type(receipt) is not dict or set(receipt) != {"ancestry_json"}:
        return None
    rows = _decoded_assets(receipt["ancestry_json"])
    if rows is None or len(rows) != len(ids):
        return None
    seen = {}
    for key, row in zip(ids, rows):
        if (row.get("id") != key or set(row) - {"id", "renderFallbackIds", "nearestComponentName"}
                or row != seen.setdefault(key, row)):
            return None
        if "nearestComponentName" in row:
            name = row["nearestComponentName"]
            if type(name) is not str or not name:
                return None
        if "renderFallbackIds" in row:
            chain = row["renderFallbackIds"]
            if (type(chain) is not list or not 1 <= len(chain) <= 3
                    or any(type(p) is not dict or set(p) != {"id", "name"} or type(p["id"]) is not str
                           or not p["id"] or type(p["name"]) is not str for p in chain)):
                return None
    return [{**candidate, **row} for candidate, row in zip(candidates, rows)]


def _matches_inventory(candidates, inventory):
    groups = {}
    for candidate in candidates:
        key = candidate.get("dedupKey") or candidate.get("id") or ""
        if type(key) is not str:
            return False
        ids = groups.setdefault(key, [])
        if candidate.get("id"):
            ids.append(candidate["id"])
    if len(groups) != len(inventory):
        return False
    previous = None
    for row in inventory:
        if (type(row.get("name")) is not str or type(row.get("type")) is not str
                or type(row.get("nameUnclear")) is not bool):
            return False
        key = row.get("dedupKey")
        if type(key) is not str or key not in groups or row.get("nodeIds") != groups[key]:
            return False
        if type(row.get("usageCount")) is not int or row["usageCount"] != len(groups.pop(key)):
            return False
        rank = (-row["usageCount"], key)
        if previous is not None and rank <= previous:
            return False
        previous = rank
    return True


def _summarize_asset_candidates_reference(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for node in nodes:
        export_settings = node.get("exportSettings") or []
        image_refs: list[str] = []
        for field in ("fills", "strokes"):
            for paint in node.get(field, []) or []:
                if isinstance(paint, dict) and paint.get("type") == "IMAGE" and paint.get("imageRef"):
                    image_refs.append(str(paint["imageRef"]))
        if export_settings or image_refs or node.get("type") in {"VECTOR", "BOOLEAN_OPERATION"}:
            candidates.append(
                {
                    "id": normalize_node_id(str(node.get("id", ""))),
                    "name": node.get("name", ""),
                    "type": node.get("type", ""),
                    "exportSettings": export_settings,
                    "imageRefs": image_refs,
                    "dedupKey": _asset_dedup_key(node, image_refs),
                }
            )
    return candidates


class AssetAnalysis:
    """Asset candidate and deduplicated inventory analysis family."""

    build_asset_inventory = staticmethod(_build_asset_inventory)
    summarize_asset_candidates = staticmethod(_summarize_asset_candidates)
