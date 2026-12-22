from __future__ import annotations

import json
from typing import Any

from figma_native_probe import request as _probe
from figma_util import _color_dict_to_hex

__all__ = ["parse_variables"]


def _ordered_variables(projected, parsed):
    for source, row in zip(projected["variableCollections"].values(), parsed["collections"]):
        if any(row.get(key) != source.get(key, "") for key in ("id", "name", "defaultModeId")):
            return False
    for source, row in zip(projected["variables"].values(), parsed["variables"]):
        modes = source.get("valuesByMode", {})
        values = row.get("valuesByMode")
        if (any(row.get(key) != source.get(key, "") for key in ("id", "name", "resolvedType"))
                or row.get("collectionId") != source.get("variableCollectionId", "")
                or type(modes) is not dict or type(values) is not dict or list(modes) != list(values)):
            return False
        for mode, value in modes.items():
            if type(value) is dict and value.get("type") == "VARIABLE_ALIAS":
                alias = values[mode]
                if (type(alias) is not dict or alias.get("aliasId") != value.get("id", "")
                        or alias.get("alias") != value.get("id", "")):
                    return False
    return True


def parse_variables(variables: dict[str, Any]) -> dict[str, Any]:
    if type(variables) is dict and variables:
        # Only the values of these two maps participate in extraction. Preserve
        # insertion order, including rows whose embedded ids are duplicated.
        payload = variables
        expected_counts = None
        meta = variables.get("meta")
        if type(meta) is dict:
            projected = {}
            for group, fields in (
                ("variables", ("id", "name", "resolvedType", "variableCollectionId", "valuesByMode")),
                ("variableCollections", ("id", "name", "modes", "defaultModeId")),
            ):
                rows = meta.get(group, {})
                if type(rows) is not dict or any(type(row) is not dict for row in rows.values()):
                    break
                projected[group] = {
                    key: {field: row[field] for field in fields if field in row}
                    for key, row in rows.items()
                }
            else:
                payload = {"meta": projected}
                expected_counts = (len(projected["variableCollections"]), len(projected["variables"]))
        receipt = _probe("figma-variables", payload, __file__)
        if type(receipt) is dict and set(receipt) == {"variables_json"} and type(receipt["variables_json"]) is str:
            try:
                parsed = json.loads(receipt["variables_json"])
            except (ValueError, RecursionError):
                pass
            else:
                if (type(parsed) is dict and list(parsed) == ["collections", "variables"]
                        and all(type(rows) is list and all(type(row) is dict for row in rows)
                                for rows in parsed.values())
                        and (expected_counts is None or (tuple(map(len, parsed.values())) == expected_counts
                             and _ordered_variables(projected, parsed)))):
                    return parsed
    return _parse_variables_reference(variables)


def _parse_variables_reference(variables: dict[str, Any]) -> dict[str, Any]:
    meta = variables.get("meta", {})
    collections: list[dict[str, Any]] = []
    raw_collections = meta.get("variableCollections", {})
    for collection in raw_collections.values() if isinstance(raw_collections, dict) else []:
        modes = [
            {"modeId": mode.get("modeId", ""), "name": mode.get("name", "")}
            for mode in collection.get("modes", [])
            if isinstance(mode, dict)
        ]
        collections.append(
            {
                "id": collection.get("id", ""),
                "name": collection.get("name", ""),
                "modes": modes,
                "defaultModeId": collection.get("defaultModeId", ""),
            }
        )

    parsed_variables: list[dict[str, Any]] = []
    raw_variables = meta.get("variables", {})
    default_modes = {
        str(collection["id"]): str(collection.get("defaultModeId", ""))
        for collection in collections
        if collection.get("id")
    }
    for variable in raw_variables.values() if isinstance(raw_variables, dict) else []:
        entry: dict[str, Any] = {
            "id": variable.get("id", ""),
            "name": variable.get("name", ""),
            "resolvedType": variable.get("resolvedType", ""),
            "collectionId": variable.get("variableCollectionId", ""),
            "valuesByMode": {},
        }
        for mode_id, raw_value in variable.get("valuesByMode", {}).items():
            if isinstance(raw_value, dict) and raw_value.get("type") == "VARIABLE_ALIAS":
                alias_id = raw_value.get("id", "")
                entry["valuesByMode"][mode_id] = {"alias": alias_id, "aliasId": alias_id}
            elif isinstance(raw_value, dict) and variable.get("resolvedType") == "COLOR":
                entry["valuesByMode"][mode_id] = {"hex": _color_dict_to_hex(raw_value), "raw": raw_value}
            else:
                entry["valuesByMode"][mode_id] = raw_value
        parsed_variables.append(entry)

    variables_by_id = {str(variable.get("id", "")): variable for variable in parsed_variables if variable.get("id")}
    collections_by_id = {str(collection.get("id", "")): str(collection.get("name", "")) for collection in collections}
    for variable in parsed_variables:
        for mode_id, value in variable.get("valuesByMode", {}).items():
            if not isinstance(value, dict) or not value.get("aliasId"):
                continue
            alias_id = str(value["aliasId"])
            value["aliasName"] = _variable_display_name(alias_id, variables_by_id, collections_by_id)
            resolved = _resolve_variable_value(alias_id, str(mode_id), variables_by_id, default_modes, set())
            if isinstance(resolved, dict):
                if resolved.get("hex"):
                    value["resolvedHex"] = resolved["hex"]
                elif resolved.get("aliasName"):
                    value["resolvedAliasName"] = resolved["aliasName"]
    return {"collections": collections, "variables": parsed_variables}


def _variable_display_name(
    variable_id: str,
    variables_by_id: dict[str, dict[str, Any]],
    collections_by_id: dict[str, str],
) -> str:
    variable = variables_by_id.get(variable_id)
    if not variable:
        return variable_id
    collection_name = collections_by_id.get(str(variable.get("collectionId", "")), "")
    variable_name = str(variable.get("name", ""))
    return "/".join(part for part in (collection_name, variable_name) if part) or variable_id


def _resolve_variable_value(
    variable_id: str,
    mode_id: str,
    variables_by_id: dict[str, dict[str, Any]],
    default_modes: dict[str, str],
    seen: set[str],
) -> Any:
    if variable_id in seen:
        return None
    seen.add(variable_id)
    variable = variables_by_id.get(variable_id)
    if not variable:
        return None
    values = variable.get("valuesByMode", {})
    if not isinstance(values, dict) or not values:
        return None
    value = values.get(mode_id)
    if value is None:
        default_mode = default_modes.get(str(variable.get("collectionId", "")), "")
        value = values.get(default_mode) if default_mode else None
    if value is None:
        value = next(iter(values.values()))
    if isinstance(value, dict) and value.get("aliasId"):
        return _resolve_variable_value(str(value["aliasId"]), mode_id, variables_by_id, default_modes, seen)
    return value
