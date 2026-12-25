"""Shared source receipt for native artifacts and their pretool contract."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe

CACHE_DIRECTORIES = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_build_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any], *,
                        native: bool = True) -> dict[str, Any]:
    if not native or not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _source_inputs_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "filter_scripts":
        source_files: set[str] = set()
        directories: set[str] = {"scripts"}
        for entry in payload["entries"]:
            relative, is_dir = entry["relative"], bool(entry["is_dir"])
            if relative == "scripts" and is_dir:
                directories.add("scripts")
                continue
            under = relative[len("scripts/"):]
            if CACHE_DIRECTORIES.intersection(under.split("/")):
                continue
            if is_dir:
                directories.add(relative)
            elif relative.endswith(".py") or relative == "scripts/research-triage/decision_contract.json":
                source_files.add(relative)
        return {"source_files": sorted(source_files), "directories": sorted(directories)}
    if mode == "order_inputs":
        rust_files = sorted(payload["rust_files"])
        if not payload["has_generator"]:
            return {
                "schema": "legacy",
                "inputs": ["native/checkout-identity/Cargo.toml", "native/checkout-identity/Cargo.lock", *rust_files],
            }
        ordered = sorted({
            "native/checkout-identity/Cargo.toml",
            "native/checkout-identity/Cargo.lock",
            "native/checkout-identity/build.rs",
            "scripts/support/native_source_inputs.py",
            *rust_files,
            *payload["extra_package_files"],
            *payload["script_sources"],
        })
        return {"schema": "full", "inputs": ordered}
    raise ValueError(f"unsupported source inputs mode: {mode}")


def _source_inputs_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_build_policy(
        "build-runtime-source-inputs", {"mode": mode, **payload},
        _source_inputs_policy_python(mode, payload), native=native,
    )


def source_inputs(root: Path) -> list[Path]:
    package = root / "native/checkout-identity"
    generator = package / "pretool_contract.py"
    rust_files = [path.relative_to(root).as_posix() for path in (package / "src").rglob("*.rs")]
    has_generator = generator.is_file()
    if not has_generator:
        planned = _source_inputs_policy("order_inputs", {
            "has_generator": False, "rust_files": rust_files,
            "extra_package_files": [], "script_sources": [],
        }, native=False)
        return [root / rel for rel in planned["inputs"]]
    sources, _directories = pretool_contract(root)
    extra = [
        path.relative_to(root).as_posix()
        for path in (*package.glob("*_contract.py"), *package.glob("*-NOTICES.txt"),
                     *package.glob("smoke-gate-records.json"))
    ]
    planned = _source_inputs_policy("order_inputs", {
        "has_generator": True, "rust_files": rust_files,
        "extra_package_files": extra, "script_sources": list(sources),
    }, native=False)
    return [root / rel for rel in planned["inputs"]]


def pretool_contract(root):
    """Bind all runtime Python sources without executing candidate code.

    A full bounded code snapshot also covers lazy imports called at module
    initialization, and avoids treating an incomplete import graph as proof.
    Runtime state under .moru and developer tests are outside this contract.
    """
    scripts = root / "scripts"
    entries = [
        {"relative": path.relative_to(root).as_posix(), "is_dir": path.is_dir()}
        for path in scripts.rglob("*")
    ]
    filtered = _source_inputs_policy("filter_scripts", {"entries": entries}, native=False)
    sources = {}
    for relative in filtered["source_files"]:
        raw = (root / relative).read_bytes()
        sources[relative] = (hashlib.sha256(raw).digest(), len(raw))
    return sources, filtered["directories"]
