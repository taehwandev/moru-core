from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from figma_api import API_BASE_URL, FigmaApi
import figma_native_probe
from figma_native_probe import extraction_rows
from figma_nodes_batch import chunk_node_ids as _chunk_node_ids
from figma_util import iter_nodes, normalize_node_id


_TRANSITION_KEYS = {"transitionnodeid", "destinationid", "destinationnodeid"}


class FigmaFlowFetcher:
    """Fetch a prototype flow while keeping traversal and API batching together."""

    def __init__(self, api: FigmaApi) -> None:
        self._api = api

    def fetch(
        self,
        file_key: str,
        start_node_id: str,
        max_flow_depth: int,
        warnings: list[str],
    ) -> tuple[
        list[dict[str, Any]],
        dict[str, dict[str, Any]],
        list[dict[str, str]],
        dict[str, dict[str, Any]],
        dict[str, dict[str, Any]],
    ]:
        visited: set[str] = set()
        pending = [start_node_id]
        raw_responses: list[dict[str, Any]] = []
        documents: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, str]] = []
        file_styles: dict[str, dict[str, Any]] = {}
        file_components: dict[str, Any] = {}
        file_component_sets: dict[str, Any] = {}

        for depth in range(max_flow_depth + 1):
            if not pending:
                break
            first_edge = len(edges)
            for batch_index, batch in enumerate(_chunk_node_ids(pending), start=1):
                try:
                    response = self._api.get_json(_nodes_url(file_key, batch))
                except RuntimeError as error:
                    warnings.append(
                        f"Figma nodes fetch failed at depth {depth} batch {batch_index}: {error}"
                    )
                    continue
                raw_responses.append(response)
                admission, nodes, actions = _response_admission(response)
                if admission == "error":
                    warnings.append(
                        f"Figma nodes API returned an error response at depth {depth} "
                        f"batch {batch_index}: status={response.get('status')}"
                    )
                    continue
                if admission == "malformed":
                    warnings.append("Figma nodes API returned a malformed nodes object.")
                    continue
                _merge_response(
                    nodes,
                    actions,
                    visited,
                    documents,
                    edges,
                    file_styles,
                    file_components,
                    file_component_sets,
                    warnings,
                )
            if depth < max_flow_depth:
                # A later batch can visit a destination discovered earlier at this depth.
                pending = _next_frontier([edge["toNodeId"] for edge in edges[first_edge:]], visited)

        component_index = {
            "components": file_components,
            "componentSets": file_component_sets,
        }
        return raw_responses, documents, _dedupe_edges(edges), file_styles, component_index


def _response_admission(response: dict[str, Any]) -> tuple[str, Any, list[str] | None]:
    has_error = bool(response.get("error"))
    status = "" if has_error else str(response.get("status", ""))
    plain_response = type(response) is dict
    if plain_response:
        # Only send the status prefix and shape. Documents and metadata stay in Python.
        nodes = response.get("nodes", {})
        payload = [has_error, status[:1], isinstance(nodes, dict)]
        if type(nodes) is dict and nodes and not has_error and not status.startswith(("4", "5")):
            payload.append([isinstance(item.get("document"), dict) if isinstance(item, dict) else None
                            for item in nodes.values()])
        native = extraction_rows("figma-flow-admission", payload, __file__)
        if native in (["error"], ["malformed"], ["merge"]) and (native != ["merge"] or payload[2]):
            return native[0], nodes, None
        if (len(payload) == 4 and type(native) is list and len(native) == 2 and native[0] == "merge"
                and type(native[1]) is list and len(native[1]) == len(nodes)
                and all(action in ("missing", "no_document", "merge")
                        and (action != "merge" or shape is True)
                        for action, shape in zip(native[1], payload[3]))):
            return "merge", nodes, native[1]
    if has_error or status.startswith(("4", "5")):
        return "error", None, None
    if not plain_response:
        nodes = response.get("nodes", {})
    return ("merge" if isinstance(nodes, dict) else "malformed"), nodes, None


def _next_frontier(targets: list[str], visited: set[str]) -> list[str]:
    if not targets:
        return []
    indices = extraction_rows("figma-flow-frontier", [targets, sorted(visited)], __file__)
    if indices is not None and all(type(i) is int and 0 <= i < len(targets) for i in indices):
        selected = [targets[i] for i in indices]
        if indices == sorted(set(indices)) and len(set(selected)) == len(selected) and visited.isdisjoint(selected):
            return selected
    return list(dict.fromkeys(target for target in targets if target not in visited))


def _merge_response(
    nodes: dict[str, Any],
    actions: list[str] | None,
    visited: set[str],
    documents: dict[str, dict[str, Any]],
    edges: list[dict[str, str]],
    file_styles: dict[str, dict[str, Any]],
    file_components: dict[str, Any],
    file_component_sets: dict[str, Any],
    warnings: list[str],
) -> None:
    for index, (requested_id, node_payload) in enumerate(nodes.items()):
        normalized_requested_id = normalize_node_id(str(requested_id))
        visited.add(normalized_requested_id)
        action = actions[index] if actions is not None else None
        if action == "missing" or (action is None and not isinstance(node_payload, dict)):
            warnings.append(f"Node {normalized_requested_id} was not returned by Figma.")
            continue
        document = node_payload.get("document") if action != "no_document" else None
        if action == "no_document" or (action is None and not isinstance(document, dict)):
            warnings.append(f"Node {normalized_requested_id} has no document payload.")
            continue
        document_id = normalize_node_id(str(document.get("id", normalized_requested_id)))
        visited.add(document_id)
        documents[document_id] = document
        _merge_mapping(file_styles, node_payload.get("styles"), normalize_keys=True)
        _merge_mapping(file_components, node_payload.get("components"))
        _merge_mapping(file_component_sets, node_payload.get("componentSets"))
        edges.extend(_collect_flow_edges(document))


def _merge_mapping(target: dict[str, Any], value: Any, normalize_keys: bool = False) -> None:
    if not isinstance(value, dict):
        return
    if normalize_keys:
        target.update({normalize_node_id(str(key)): item for key, item in value.items()})
    else:
        target.update(value)


def _nodes_url(file_key: str, node_ids: list[str]) -> str:
    query = urllib.parse.urlencode({"ids": ",".join(node_ids)})
    return f"{API_BASE_URL}/files/{file_key}/nodes?{query}"


def _native_flow_edges(root: dict[str, Any]) -> list[dict[str, str]] | None:
    if type(root) is not dict:
        return None
    receipt = figma_native_probe.request("figma-flow-tree", root, __file__)
    if type(receipt) is not dict or set(receipt) != {"edges_json"} or type(receipt["edges_json"]) is not str:
        return None
    try:
        edges = json.loads(receipt["edges_json"])
    except (ValueError, RecursionError):
        return None
    if (
        type(edges) is list
        and all(
            type(edge) is dict
            and set(edge) == {"fromNodeId", "fromName", "toNodeId"}
            and all(type(value) is str for value in edge.values())
            and bool(edge["fromNodeId"])
            and bool(edge["toNodeId"])
            and edge["fromNodeId"] != edge["toNodeId"]
            for edge in edges
        )
    ):
        return edges
    return None


def _collect_flow_edges(root: dict[str, Any]) -> list[dict[str, str]]:
    native = _native_flow_edges(root)
    if native is not None:
        return native
    return _collect_flow_edges_python(root)


def _collect_flow_edges_python(root: dict[str, Any]) -> list[dict[str, str]]:
    edges: list[dict[str, str]] = []
    for node in iter_nodes(root):
        node_id = normalize_node_id(str(node.get("id", "")))
        if not node_id:
            continue
        shallow = {key: value for key, value in node.items() if key != "children"}
        for target_id in _find_transition_ids(shallow):
            if target_id != node_id:
                edges.append(
                    {
                        "fromNodeId": node_id,
                        "fromName": str(node.get("name", "")),
                        "toNodeId": target_id,
                    }
                )
    return edges


def _find_transition_ids(value: Any) -> list[str]:
    found: list[str] = []

    def walk(current: Any) -> None:
        if isinstance(current, dict):
            for key, child in current.items():
                lower_key = str(key).lower()
                if isinstance(child, str) and _is_transition_key(lower_key) and _looks_like_node_id(child):
                    found.append(normalize_node_id(child))
                else:
                    walk(child)
        elif isinstance(current, list):
            for item in current:
                walk(item)

    walk(value)
    return list(dict.fromkeys(found))


def _is_transition_key(key: str) -> bool:
    return key in _TRANSITION_KEYS or ("destination" in key and "id" in key)


def _looks_like_node_id(value: str) -> bool:
    return bool(re.fullmatch(r"I?\d+[:\-]\d+(;I?\d+[:\-]\d+)*", value))


def _dedupe_edges(edges: list[dict[str, str]]) -> list[dict[str, str]]:
    indices = extraction_rows("figma-flow-edges", edges, __file__)
    if indices is not None and all(type(index) is int and 0 <= index < len(edges) for index in indices):
        return [edges[index] for index in indices]
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, str]] = []
    for edge in edges:
        key = (edge["fromNodeId"], edge["toNodeId"])
        if key not in seen:
            seen.add(key)
            result.append(edge)
    return result
