from __future__ import annotations

import concurrent.futures
import re
import urllib.parse
from pathlib import Path
from typing import Any

from figma_api import API_BASE_URL, FigmaApi
from figma_cli_arguments import _exact_figma_policy
from figma_native_probe import extraction_rows, prepared_indices
from figma_util import normalize_node_id, slugify, write_json


_DOWNLOAD_WORKERS = 8
_RENDER_WORKERS = 4
_IMAGES_API_BATCH_SIZE = 100
_SAFE_NODE_ID = re.compile(r"^I?\d+:\d+(;I?\d+:\d+)*$")


class FigmaRenderer:
    """Resolve render URLs and download frames/assets through a bounded client."""

    def __init__(self, api: FigmaApi) -> None:
        self._api = api

    def render_nodes(
        self,
        file_key: str,
        node_ids: list[str],
        documents: dict[str, dict[str, Any]],
        output_dir: Path,
        raw_dir: Path,
        image_format: str,
        scale: float,
        warnings: list[str],
    ) -> dict[str, str]:
        names = {node_id: str(doc.get("name", node_id)) for node_id, doc in documents.items()}
        return _render_image_ids(
            self._api,
            file_key,
            node_ids,
            names,
            output_dir,
            raw_dir,
            image_format,
            scale,
            warnings,
            "image-response.json",
        )

    def render_assets(
        self,
        file_key: str,
        asset_candidates: list[dict[str, Any]],
        output_dir: Path,
        raw_dir: Path,
        warnings: list[str],
        scale: float = 3.0,
        max_assets: int | None = None,
    ) -> dict[str, str]:
        unique, representatives, members, names, formats = _dedupe_candidates(asset_candidates)
        if max_assets is not None and len(unique) > max_assets:
            warnings.append(
                f"Asset cap reached: rendered {max_assets} of {len(unique)} unique assets "
                f"(--max-assets={max_assets}); {len(unique) - max_assets} skipped."
            )
        native = extraction_rows("figma-render-cap", [len(unique), max_assets], __file__)
        if (native is not None and len(native) == 1 and type(native[0]) is int
                and 0 <= native[0] <= len(unique)):
            unique = unique[:native[0]]
        elif max_assets is not None and len(unique) > max_assets:
            unique = unique[:max_assets]

        discard: list[str] = []
        result: dict[str, str] = {}
        for image_format in ("svg", "png"):
            ids = [node_id for node_id, _ in unique if formats[node_id] == image_format]
            result.update(
                _render_image_ids(
                    self._api,
                    file_key,
                    ids,
                    names,
                    output_dir,
                    raw_dir,
                    image_format,
                    scale if image_format == "png" else 1.0,
                    discard,
                    f"asset-image-response-{image_format}.json",
                )
            )

        fallback_names: dict[tuple[str, str], str] = {}
        fallback_ids: dict[str, list[str]] = {"svg": [], "png": []}
        ancestors = [
            (normalize_node_id(str(ancestor.get("id", ""))), formats[node_id], ancestor)
            for node_id, candidate in unique if node_id not in result
            for ancestor in candidate.get("renderFallbackIds", []) or []
        ]
        admitted = _render_id_flags([row[0] for row in ancestors])
        for index in _fallback_indices(ancestors, admitted):
            ancestor_id, image_format, ancestor = ancestors[index]
            key = (ancestor_id, image_format)
            fallback_names[key] = str(ancestor.get("name", ancestor_id))
            fallback_ids[image_format].append(ancestor_id)

        fallback_result: dict[tuple[str, str], str] = {}
        for image_format in ("svg", "png"):
            ids = fallback_ids[image_format]
            if not ids:
                continue
            rendered = _render_image_ids(
                self._api,
                file_key,
                ids,
                {node_id: fallback_names[(node_id, image_format)] for node_id in ids},
                output_dir,
                raw_dir,
                image_format,
                scale if image_format == "png" else 1.0,
                discard,
                f"asset-fallback-response-{image_format}.json",
            )
            fallback_result.update({(node_id, image_format): path for node_id, path in rendered.items()})

        missing = _resolve_assets(unique, formats, fallback_result, result, representatives, members)
        for index in missing:
            node_id, _ = unique[index]
            warnings.append(
                "Asset not renderable standalone (leaf vector/glyph, Figma limitation): "
                f"{names.get(node_id, node_id)} ({node_id})"
            )
        return result

def _render_image_ids(
    api: FigmaApi,
    file_key: str,
    node_ids: list[str],
    name_by_id: dict[str, str],
    output_dir: Path,
    raw_dir: Path,
    image_format: str,
    scale: float,
    warnings: list[str],
    response_filename: str,
) -> dict[str, str]:
    normalized_ids = [normalize_node_id(str(node_id)) for node_id in node_ids]
    if not _valid_render_request(normalized_ids):
        raise RuntimeError("Figma render request contained an invalid node id.")
    if not normalized_ids:
        return {}
    batches = [
        normalized_ids[index : index + _IMAGES_API_BATCH_SIZE]
        for index in range(0, len(normalized_ids), _IMAGES_API_BATCH_SIZE)
    ]

    def resolve(batch: list[str]) -> tuple[dict[str, str | None], str | None]:
        query = {"ids": ",".join(batch), "format": image_format}
        if image_format in {"png", "jpg"}:
            query["scale"] = str(scale)
        try:
            response = api.get_json(
                f"{API_BASE_URL}/images/{file_key}?{urllib.parse.urlencode(query)}"
            )
        except RuntimeError as error:
            return {}, f"Render API failed: {error}"
        images = response.get("images", {})
        if not isinstance(images, dict):
            return {}, "Render API returned a malformed images object."
        return _project_image_response(images), None

    image_urls: dict[str, str | None] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(_RENDER_WORKERS, len(batches))) as pool:
        for images, error in pool.map(resolve, batches):
            if error:
                warnings.append(error)
            image_urls.update(images)
    write_json(
        raw_dir / response_filename,
        {node_id: {"rendered": bool(url)} for node_id, url in image_urls.items()},
    )
    for node_id, url in image_urls.items():
        if not url:
            warnings.append(f"Figma did not render image for node {node_id}.")

    def download(item: tuple[str, str]) -> tuple[str, str | None, str | None]:
        node_id, url = item
        try:
            path = _output_path(output_dir, name_by_id.get(node_id, node_id), node_id, image_format)
            api.download(url, path, image_format)
            return node_id, str(path), None
        except RuntimeError as error:
            return node_id, None, f"Image download failed for node {node_id}: {error}"

    downloadable = [(node_id, url) for node_id, url in image_urls.items() if url]
    result: dict[str, str] = {}
    if downloadable:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(_DOWNLOAD_WORKERS, len(downloadable))) as pool:
            for node_id, path, error in pool.map(download, downloadable):
                if path:
                    result[node_id] = path
                elif error:
                    warnings.append(error)
    return result


def _project_image_response(images: dict[str, Any]) -> dict[str, str | None]:
    keys = [normalize_node_id(str(node_id)) for node_id in images]
    slots: dict[str, int] = {}
    groups = [slots.setdefault(key, len(slots)) for key in keys]
    winners = extraction_rows("figma-render-response", groups, __file__)
    values = list(images.values())
    if (winners is not None and len(winners) == len(slots)
            and all(type(index) is int and 0 <= index < len(keys)
                    and groups[index] == slot for slot, index in enumerate(winners))):
        return {keys[index]: values[index] if isinstance(values[index], str) else None
                for index in winners}
    return {key: value if isinstance(value, str) else None for key, value in zip(keys, values)}


def _dedupe_candidates(
    candidates: list[dict[str, Any]],
) -> tuple[
    list[tuple[str, dict[str, Any]]],
    dict[str, str],
    dict[str, list[str]],
    dict[str, str],
    dict[str, str],
]:
    rows = []
    ids = [normalize_node_id(str(candidate.get("id", ""))) for candidate in candidates]
    for candidate, node_id, valid in zip(candidates, ids, _render_id_flags(ids)):
        rows.append([node_id, str(candidate.get("dedupKey") or node_id),
                     str(candidate.get("name", node_id)),
                     "png" if candidate.get("imageRefs") else "svg"]
                    if valid else None)
    native = extraction_rows("figma-render-group", rows, __file__)
    if native is not None and all(
        type(group) is list and len(group) == 2 and type(group[0]) is int
        and 0 <= group[0] < len(rows) and rows[group[0]] is not None
        and type(group[1]) is list and all(type(node) is str for node in group[1])
        for group in native
    ):
        unique, representatives, members, names, formats = [], {}, {}, {}, {}
        for index, group in native:
            node_id, key, name, image_format = rows[index]
            unique.append((node_id, candidates[index]))
            representatives[key], members[key] = node_id, group
            names[node_id], formats[node_id] = name, image_format
        return unique, representatives, members, names, formats
    unique: list[tuple[str, dict[str, Any]]] = []
    seen_nodes: set[str] = set()
    representatives: dict[str, str] = {}
    members: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    formats: dict[str, str] = {}
    for candidate, row in zip(candidates, rows):
        if row is None or row[0] in seen_nodes:
            continue
        node_id, key, name, image_format = row
        seen_nodes.add(node_id)
        members.setdefault(key, []).append(node_id)
        if key in representatives:
            continue
        representatives[key] = node_id
        unique.append((node_id, candidate))
        names[node_id], formats[node_id] = name, image_format
    return unique, representatives, members, names, formats


def _resolve_assets(
    unique: list[tuple[str, dict[str, Any]]],
    formats: dict[str, str],
    fallback_result: dict[tuple[str, str], str],
    result: dict[str, str],
    representatives: dict[str, str],
    members: dict[str, list[str]],
) -> list[int]:
    rows = [[node_id, formats[node_id],
             [normalize_node_id(str(ancestor.get("id", "")))
              for ancestor in candidate.get("renderFallbackIds", []) or []]]
            for node_id, candidate in unique if node_id not in result]
    paths = [[node_id, image_format, path]
             for (node_id, image_format), path in fallback_result.items()]
    groups = [[representatives[key], nodes] for key, nodes in members.items()]
    ids = [node for node, _ in unique]
    reply = extraction_rows("figma-render-fallbacks", [rows, paths, result, groups, ids], __file__)
    expected = {}
    for node_id, image_format, ancestors in rows:
        for ancestor in ancestors:
            key = (ancestor, image_format)
            if key in fallback_result:
                expected[node_id] = fallback_result[key]
                break
    if reply and len(reply) == 1 and type(reply[0]) is dict:
        updates, missing = reply[0].get("updates"), reply[0].get("missing")
        if (_valid_updates(updates) and type(missing) is list
                and all(type(i) is int for i in missing)):
            resolved = {**result, **dict(updates)}
            sources = {**result, **expected}
            if (all(resolved.get(node) == sources.get(rep) for rep, group in groups for node in group)
                    and set(resolved) <= {node for _, group in groups for node in group}
                    and missing == [i for i, node in enumerate(ids) if node not in resolved]):
                result.update(updates)
                return missing
    if _valid_updates(reply) and dict(reply) == expected:
        result.update(reply)
    else:
        result.update(expected)
    _propagate_dedup_results(representatives, members, result)
    return prepared_indices("figma-render-warnings", [node not in result for node in ids], __file__)


def _valid_updates(updates):
    return type(updates) is list and all(
        type(pair) is list and len(pair) == 2 and all(type(value) is str for value in pair)
        for pair in updates
    )


def _propagate_dedup_results(
    representatives: dict[str, str],
    members: dict[str, list[str]],
    result: dict[str, str],
) -> None:
    groups = [[representatives[key], node_ids] for key, node_ids in members.items()]
    if _apply_native_updates("figma-render-propagate", [groups, result], result):
        return
    for key, node_ids in members.items():
        representative_path = result.get(representatives[key])
        if representative_path:
            result.update({node_id: representative_path for node_id in node_ids})


def _apply_native_updates(operation, payload, result):
    updates = extraction_rows(operation, payload, __file__)
    if not _valid_updates(updates):
        return False
    result.update(updates)
    return True


def _valid_node_id(node_id: str) -> bool:
    return _valid_render_request([node_id])


def _valid_render_request(ids: list[str]) -> bool:
    return all(_render_id_flags(ids))


def _fallback_indices(ancestors: list[tuple[str, str, dict[str, Any]]], admitted: list[bool]) -> list[int]:
    first = {}
    for index, ((node_id, kind, _), valid) in enumerate(zip(ancestors, admitted)):
        if valid:
            first.setdefault((node_id, kind), index)
    expected = list(first.values())
    if not 2 <= len(ancestors) <= 16384 or not expected:
        return expected
    slots: dict[str, int] = {}
    rows = [[slots.setdefault(node_id, len(slots)), kind == "png", valid]
            for (node_id, kind, _), valid in zip(ancestors, admitted)]
    try:
        return _exact_figma_policy("figma-fallback-assets", {"rows": rows}, {"indices": expected})["indices"]
    except (OSError, RuntimeError, ValueError):
        return expected


def _render_id_flags(ids: list[str]) -> list[bool]:
    if ids and all(node_id.isascii() for node_id in ids):
        native = extraction_rows("figma-render-node-id", ids, __file__)
        if type(native) is list and len(native) == len(ids) and all(type(item) is bool for item in native):
            return native
    return [bool(_SAFE_NODE_ID.fullmatch(node_id)) for node_id in ids]


def _output_path(output_dir: Path, name: str, node_id: str, image_format: str) -> Path:
    safe_id = node_id.replace(":", "-").replace(";", "_")
    candidate = output_dir / f"{slugify(name)}__{safe_id}.{image_format}"
    root = output_dir.resolve()
    try:
        candidate.resolve().relative_to(root)
    except ValueError as error:
        raise RuntimeError("Generated asset path escaped the output directory.") from error
    return candidate
