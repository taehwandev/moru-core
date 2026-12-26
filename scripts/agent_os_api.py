"""Provider-neutral API and runtime-adapter contracts for Moru Core."""

from __future__ import annotations

import re
from typing import Any, Mapping

from support.native_probe_transport import NativeProbe


CONTRACT_VERSION = 1
RUNTIME_ADAPTER_VERSION = 1
SAFE_RUNTIME = re.compile(r"^[a-z][a-z0-9_.-]{0,31}$")
SUPPORTED_RUNTIMES = ("codex", "claude", "antigravity")


def api_contract_manifest() -> dict[str, int]:
    """Return the schema versions shared by status, task, capsule, and events."""

    return {
        "contract_version": CONTRACT_VERSION,
        "status_api_version": 2,
        "task_schema_version": 1,
        "capsule_schema_version": 3,
        "evidence_schema_version": 1,
        "event_schema_version": 1,
    }


def runtime_adapter_contract(
    runtime: str,
    *,
    capabilities: Mapping[str, bool],
    enforcement: str,
    _use_native: bool = True,
) -> dict[str, Any]:
    """Describe a runtime without embedding provider-specific execution details."""

    expected = {
        "contract_version": RUNTIME_ADAPTER_VERSION,
        "runtime": runtime,
        "capabilities": {str(key): bool(value) for key, value in capabilities.items()},
        "enforcement": enforcement,
    }
    if _use_native and isinstance(runtime, str) and isinstance(enforcement, str) and isinstance(capabilities, Mapping):
        raw_caps = {str(k): v for k, v in capabilities.items() if isinstance(v, (bool, int, float, str, type(None)))}
        if len(raw_caps) == len(capabilities):
            reply = NativeProbe.request("--completion-probe", "os-status-cli-policy", {
                "kind": "build_adapter_contract", "runtime": runtime,
                "capabilities": raw_caps, "enforcement": enforcement,
            })
            if isinstance(reply, dict) and set(reply) == {"contract"} and reply["contract"] == expected:
                return reply["contract"]
    return expected


def runtime_adapter_catalog() -> list[dict[str, Any]]:
    """Return the shared adapter contract surface for all supported runtimes.

    This is contract parity, not a claim that every provider has identical hook
    installation or OS-level sandbox behavior.
    """

    expected = [
        runtime_adapter_contract(
            runtime,
            capabilities={"read_only": True, "workspace_write": True, "isolated_write": True},
            enforcement="bridge-contract",
            _use_native=False,
        ) | {"integration_status": "bridge-contract"}
        for runtime in SUPPORTED_RUNTIMES
    ]
    reply = NativeProbe.request("--completion-probe", "os-status-adapter-catalog",
                                {"runtimes": list(SUPPORTED_RUNTIMES)})
    if type(reply) is not dict or reply != {"catalog": expected}:
        return expected
    # Equality alone accepts integer capability flags and boolean versions.
    catalog = []
    for row, reference in zip(reply["catalog"], expected):
        if type(row["contract_version"]) is not int or any(
            type(flag) is not bool for flag in row["capabilities"].values()
        ):
            return expected
        # Preserve Python insertion order even for sorted JSON replies.
        ordered = {key: row[key] for key in reference}
        ordered["capabilities"] = {key: row["capabilities"][key] for key in reference["capabilities"]}
        catalog.append(ordered)
    return catalog


def validate_runtime_adapter_catalog(catalog: list[Mapping[str, Any]]) -> list[str]:
    if type(catalog) is list and NativeProbe.available():
        rows = _adapter_catalog_rows(catalog)
        if rows is not None:
            failures = _native_failures("runtime-adapter-catalog-validate", {
                "catalog": rows, "supported_runtimes": list(SUPPORTED_RUNTIMES),
            })
            if failures is not None:
                return failures
    failures: list[str] = []
    names = {str(contract.get("runtime")) for contract in catalog}
    for runtime in SUPPORTED_RUNTIMES:
        if runtime not in names:
            failures.append(f"runtime adapter missing: {runtime}")
    for contract in catalog:
        failures.extend(_validate_runtime_adapter_contract_reference(contract))
        if contract.get("integration_status") not in {"bridge-contract", "connected"}:
            failures.append(f"runtime adapter status is unsupported: {contract.get('runtime')}")
    return failures


def validate_runtime_adapter_contract(contract: Mapping[str, Any]) -> list[str]:
    fields = _adapter_contract_fields(contract)
    if fields is not None:
        failures = _native_failures("runtime-adapter-validate", {"contract": fields})
        if failures is not None:
            return failures
    return _validate_runtime_adapter_contract_reference(contract)


def _adapter_contract_fields(contract: Mapping[str, Any]) -> dict | None:
    if type(contract) is not dict:
        return None
    capabilities = contract.get("capabilities")
    if isinstance(capabilities, Mapping) and type(capabilities) is not dict:
        return None
    fields = {key: contract.get(key) for key in ("contract_version", "runtime", "enforcement")}
    fields["capabilities"] = list(capabilities.values()) if type(capabilities) is dict else None
    return fields


def _adapter_catalog_rows(catalog: list[Mapping[str, Any]]) -> list[dict] | None:
    rows = []
    for contract in catalog:
        fields = _adapter_contract_fields(contract)
        if fields is None:
            return None
        fields["integration_status"] = contract.get("integration_status")
        if any(fields[key] is not None and type(fields[key]) is not str
               for key in ("runtime", "integration_status")):
            return None
        rows.append(fields)
    return rows


def _native_failures(operation: str, payload: dict) -> list[str] | None:
    result = NativeProbe.request("--completion-probe", operation, payload)
    if isinstance(result, dict) and set(result) == {"failures"}:
        failures = result["failures"]
        if isinstance(failures, list) and all(isinstance(item, str) for item in failures):
            return failures
    return None


def _validate_runtime_adapter_contract_reference(contract: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if contract.get("contract_version") != RUNTIME_ADAPTER_VERSION:
        failures.append("runtime adapter contract version is unsupported")
    runtime = contract.get("runtime")
    if not isinstance(runtime, str) or not SAFE_RUNTIME.fullmatch(runtime):
        failures.append("runtime adapter name is malformed")
    capabilities = contract.get("capabilities")
    if not isinstance(capabilities, Mapping) or not capabilities:
        failures.append("runtime adapter capabilities are missing")
    elif any(not isinstance(value, bool) for value in capabilities.values()):
        failures.append("runtime adapter capabilities must be boolean")
    if not isinstance(contract.get("enforcement"), str) or not contract["enforcement"]:
        failures.append("runtime adapter enforcement is missing")
    return failures


def validate_api_contract_manifest(manifest: Mapping[str, Any]) -> list[str]:
    expected = api_contract_manifest()
    ref_failures = [
        f"{key} contract version mismatch"
        for key, value in expected.items()
        if manifest.get(key) != value
    ]
    if isinstance(manifest, dict):
        projected = {
            k: manifest[k]
            for k in expected
            if k in manifest and (type(manifest[k]) is int or manifest[k] is None or isinstance(manifest[k], str))
        }
        if len(projected) == sum(1 for k in expected if k in manifest):
            native = _native_failures("os-status-snapshot-validate", {"kind": "api_manifest", "manifest": projected})
            if native == ref_failures:
                return native
    return ref_failures


def validate_status_snapshot(snapshot: Mapping[str, Any]) -> list[str]:
    """Validate the stable, content-free fields consumed by external clients."""

    failures: list[str] = []
    for key in ("api_version", "snapshot_id", "captured_at", "consistency", "api_contract", "task_counts", "events"):
        if key not in snapshot:
            failures.append(f"status snapshot field missing: {key}")
    if snapshot.get("api_version") != 2:
        failures.append("status snapshot api_version is unsupported")
    if snapshot.get("consistency") != "project-state-lock":
        failures.append("status snapshot consistency contract is unsupported")
    api_contract = snapshot.get("api_contract")
    if isinstance(api_contract, Mapping):
        failures.extend(validate_api_contract_manifest(api_contract))
    else:
        failures.append("status snapshot api_contract is missing")
    adapters = snapshot.get("runtime_adapters")
    adapter_failures: list[str] = []
    if not isinstance(adapters, list):
        failures.append("status snapshot runtime_adapters is missing")
    else:
        adapter_failures = validate_runtime_adapter_catalog(adapters)
        failures.extend(adapter_failures)
    if isinstance(snapshot, Mapping):
        req_keys = ("api_version", "snapshot_id", "captured_at", "consistency", "api_contract", "task_counts", "events")
        proj_contract = (
            {k: api_contract[k] for k in api_contract_manifest()
             if k in api_contract and (type(api_contract[k]) is int or api_contract[k] is None or isinstance(api_contract[k], str))}
            if isinstance(api_contract, Mapping) else None
        )
        api_ver = snapshot.get("api_version")
        cons = snapshot.get("consistency")
        if (type(api_ver) in (int, str, type(None)) and type(cons) in (str, int, type(None))):
            native = _native_failures("os-status-snapshot-validate", {
                "kind": "snapshot",
                "present_keys": [k for k in req_keys if k in snapshot],
                "api_version": api_ver,
                "consistency": cons,
                "api_contract": proj_contract,
                "has_runtime_adapters": isinstance(adapters, list),
                "adapter_failures": adapter_failures,
            })
            if native == failures:
                return native
    return failures
