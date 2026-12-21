from __future__ import annotations

from copy import deepcopy
import json
import os
from typing import Any

from figma_native_probe import _indexed_prototype_sources, request as _probe
from figma_util import normalize_node_id, round_number

__all__ = ["summarize_flow_interactions"]


def summarize_flow_interactions(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if (os.environ.get("MORU_LAUNCHER_BACKEND") != "python" and type(nodes) is list
            and all(type(node) is dict for node in nodes)):
        fields = ("id", "name", "transitionNodeID", "transitionDuration", "transitionEasing", "interactions")
        # Children are summarized separately. Do not encode their subtrees for every ancestor.
        payload = [{key: node[key] for key in fields if key in node} for node in nodes]
        rows = _native_interaction_batches(payload)
        if rows is not None:
            return rows
    return _summarize_flow_interactions_reference(nodes)


def _native_interactions(nodes: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    # A repeated trigger can overflow the response even when the input fits.
    # Unsupported group shapes retain the original permissive visitor.
    projected = None
    if len(nodes) > 1 or (nodes and nodes[0].get("interactions")):
        projected = _indexed_prototype_sources(nodes)
    receipt = _probe("figma-prototype-interactions", projected or nodes, __file__)
    if projected is not None:
        if type(receipt) is not dict or set(receipt) != {"plan"}:
            return None
        return _interaction_plan(receipt["plan"], nodes)
    if type(receipt) is not dict or set(receipt) != {"interactions"} or type(receipt["interactions"]) is not str:
        return None
    try:
        rows = json.loads(receipt["interactions"])
    except (ValueError, RecursionError):
        return None
    return rows if type(rows) is list and all(type(row) is dict for row in rows) else None


def _interaction_plan(text, nodes):
    if type(text) is not str:
        return None
    try:
        plan = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if type(plan) is not list or len(plan) != 2 or not all(type(v) is list for v in plan):
        return None
    templates, order = plan
    if len(order) > 32000 or len(templates) > len(order):
        return None
    widths = {}
    remaining = 1024 * 1024
    rows = []
    for ref in order:
        if type(ref) is not list or len(ref) != 2:
            return None
        slot, index = ref
        if type(index) is not int or not 0 <= index < len(templates):
            return None
        fields = templates[index]
        if type(fields) is not dict or type(fields.get("transition")) is not dict:
            return None
        if index not in widths:
            try:
                widths[index] = len(json.dumps(fields, separators=(",", ":"), allow_nan=False))
            except (ValueError, RecursionError):
                return None
        remaining -= widths[index] + 1
        if remaining < 0:
            return None
        try:
            rows.append([slot, deepcopy(fields)])
        except RecursionError:
            return None
    return _restore_interactions(rows, nodes, standalone=True)


def _restore_interactions(rows, sources, *, standalone=False):
    """Accept only a complete in-order plan before attaching original objects."""
    if type(rows) is not list:
        return None
    restored = []
    for n, node in enumerate(sources):
        groups = node.get("interactions", [])
        if type(groups) is not list:
            return None
        if standalone and not groups and not node.get("transitionNodeID"):
            continue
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
                if (type(result["fromNodeId"]) is not str or type(result["transition"]) is not dict
                        or type(result["toNodeId"]) not in (str, type(None))):
                    return None
                item = {"fromNodeId": result["fromNodeId"], "fromName": str(node.get("name", "")),
                        **result, "rawTrigger": trigger, "rawAction": action}
                if not standalone:
                    item["toName"] = ""
                restored.append(item)
    return restored if len(restored) == len(rows) else None


def _split_interaction_node(node: dict[str, Any]) -> list[dict[str, Any]]:
    # Repeated triggers and source fields can make a single node's receipt
    # exceed the transport limit, even when its input fits.
    interactions = node.get("interactions")
    if type(interactions) is not list or not interactions:
        return []
    if len(interactions) > 1:
        midpoint = len(interactions) // 2
        return [{**node, "interactions": rows} for rows in (interactions[:midpoint], interactions[midpoint:])]
    interaction = interactions[0]
    actions = interaction.get("actions") if type(interaction) is dict else None
    if type(actions) is not list or len(actions) <= 1:
        return []
    midpoint = len(actions) // 2
    return [
        {**node, "interactions": [{**interaction, "actions": rows}]}
        for rows in (actions[:midpoint], actions[midpoint:])
    ]


def _native_interaction_batches(nodes: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    rows = _native_interactions(nodes) if len(nodes) <= 32000 else None
    if rows is not None:
        return rows
    if len(nodes) > 1:
        midpoint = len(nodes) // 2
        left, right = nodes[:midpoint], nodes[midpoint:]
    elif nodes and (parts := _split_interaction_node(nodes[0])):
        left, right = [parts[0]], [parts[1]]
    else:
        return None
    first = _native_interaction_batches(left)
    if first is None:
        return None
    second = _native_interaction_batches(right)
    return None if second is None else first + second


def _summarize_flow_interactions_reference(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    interactions: list[dict[str, Any]] = []
    for node in nodes:
        node_id = normalize_node_id(str(node.get("id", "")))
        if not node_id:
            continue
        node_name = str(node.get("name", ""))
        legacy_target = _normalize_optional_node_id(node.get("transitionNodeID"))
        legacy_transition = {
            "type": None,
            "durationSeconds": _duration_to_seconds(node.get("transitionDuration")),
            "easingType": node.get("transitionEasing"),
        }
        raw_interactions = node.get("interactions")
        if isinstance(raw_interactions, list) and raw_interactions:
            for interaction in raw_interactions:
                if not isinstance(interaction, dict):
                    continue
                trigger = interaction.get("trigger") if isinstance(interaction.get("trigger"), dict) else {}
                actions = interaction.get("actions")
                if isinstance(actions, list) and actions:
                    interactions.extend(
                        _parse_interaction_action(node_id, node_name, trigger, action, legacy_target)
                        for action in actions
                        if isinstance(action, dict)
                    )
                else:
                    interactions.append(
                        {
                            "fromNodeId": node_id,
                            "fromName": node_name,
                            "triggerType": trigger.get("type"),
                            "actionType": None,
                            "navigation": None,
                            "toNodeId": legacy_target,
                            "destinationSource": "transitionNodeID" if legacy_target else None,
                            "transition": legacy_transition,
                            "rawTrigger": trigger,
                            "rawAction": None,
                        }
                    )
        elif legacy_target:
            interactions.append(
                {
                    "fromNodeId": node_id,
                    "fromName": node_name,
                    "triggerType": None,
                    "actionType": "NODE",
                    "navigation": None,
                    "toNodeId": legacy_target,
                    "destinationSource": "transitionNodeID",
                    "transition": legacy_transition,
                    "rawTrigger": None,
                    "rawAction": None,
                }
            )
    return interactions


def _parse_interaction_action(
    node_id: str,
    node_name: str,
    trigger: dict[str, Any],
    action: dict[str, Any],
    legacy_target: str | None,
) -> dict[str, Any]:
    destination_key = ""
    raw_destination = None
    for key in ("destinationId", "destinationID", "destinationNodeID"):
        if action.get(key):
            destination_key = key
            raw_destination = action.get(key)
            break
    destination = _normalize_optional_node_id(raw_destination)
    destination_source = f"action.{destination_key}" if destination_key and destination else None
    if destination is None and legacy_target:
        destination = legacy_target
        destination_source = "transitionNodeID"

    transition = action.get("transition") if isinstance(action.get("transition"), dict) else {}
    easing = transition.get("easing") if isinstance(transition.get("easing"), dict) else {}
    return {
        "fromNodeId": node_id,
        "fromName": node_name,
        "triggerType": trigger.get("type"),
        "actionType": action.get("type"),
        "navigation": action.get("navigation"),
        "toNodeId": destination,
        "destinationSource": destination_source,
        "transition": {
            "type": transition.get("type"),
            "durationSeconds": _duration_to_seconds(transition.get("duration")),
            "easingType": easing.get("type") or transition.get("easing"),
            "direction": transition.get("direction"),
            "matchLayers": transition.get("matchLayers"),
            "easingFunctionCubicBezier": transition.get("easingFunctionCubicBezier"),
        },
        "rawTrigger": trigger,
        "rawAction": action,
    }


def _normalize_optional_node_id(value: Any) -> str | None:
    return normalize_node_id(value) if isinstance(value, str) and value else None


def _duration_to_seconds(value: Any) -> int | float | None:
    duration = round_number(value)
    if duration is None:
        return None
    return round_number(duration / 1000) if duration > 10 else duration
