#!/usr/bin/env python3
"""Build the checkout runtime locally, using installed tools and cached crates.

Owner: offline artifact build/publication inside ignored project state.
Allowed: stdlib, Cargo, rustc. Forbidden: downloads, global install/config writes.
Callers/tests: developers and test_build_native_runtime.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

from support.native_source_inputs import _exact_build_policy, source_inputs

PROJECT = Path(__file__).resolve().parents[1]
PACKAGE = PROJECT / "native" / "checkout-identity"
STATE = PROJECT / ".moru" / "native"
NAME = "moru-checkout-identity"
LAUNCHER_NAME = "moru-native-launcher"
_HEX_LOWER = frozenset("0123456789abcdef")


def _join_posix(base: str, child: str) -> str:
    return f"/{child}" if base == "/" else f"{base.rstrip('/')}/{child}"


def _is_sha256(value: Any) -> bool:
    return type(value) is str and len(value) == 64 and all(ch in _HEX_LOWER for ch in value)


def _preflight_plan_policy_python(payload: dict[str, Any]) -> dict[str, Any]:
    if payload["os_name"] != "posix":
        return {"admitted": False, "error": "this migration stage supports POSIX hosts only", "plan": None}
    if not payload["has_cargo"] or not payload["has_rustc"]:
        return {
            "admitted": False,
            "error": "build needs an installed Rust toolchain; no tools are installed automatically",
            "plan": None,
        }
    target_dir = _join_posix(payload["state_dir"], "cargo-target")
    release_dir = _join_posix(target_dir, "release")
    bin_dir = _join_posix(payload["state_dir"], "bin")
    checkout_src = _join_posix(release_dir, payload["name"])
    launcher_src = _join_posix(release_dir, payload["launcher_name"])
    return {
        "admitted": True,
        "error": None,
        "plan": {
            "target_dir": target_dir,
            "build_log": _join_posix(payload["state_dir"], "build.log"),
            "cargo_argv": [
                "cargo", "build", "--release", "--locked", "--offline",
                "--manifest-path", _join_posix(payload["package_dir"], "Cargo.toml"),
            ],
            "cargo_env_overrides": {"CARGO_TARGET_DIR": target_dir},
            "probe_env_overrides": {
                "CARGO_TARGET_DIR": target_dir,
                "MORU_CHECKOUT_IDENTITY_BACKEND": "rust",
                "MORU_HOOK_SOFT_FAIL": "0",
            },
            "checkout_source": checkout_src,
            "launcher_source": launcher_src,
            "checkout_dest": _join_posix(bin_dir, payload["name"]),
            "launcher_dest": _join_posix(bin_dir, payload["launcher_name"]),
            "checkout_probe_argv": [checkout_src],
            "launcher_probe_argv": [
                launcher_src, _join_posix(payload["project_root"], "scripts/checkout_identity.py"), "checkout-identity",
            ],
            "rustc_version_argv": ["rustc", "--version"],
            "build_json": _join_posix(payload["state_dir"], "build.json"),
        },
    }


def _preflight_plan_policy(payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_build_policy(
        "build-runtime-preflight-plan", payload, _preflight_plan_policy_python(payload), native=native,
    )


def _receipt_project_policy_python(payload: dict[str, Any]) -> dict[str, Any]:
    for key, label in (("checkout_artifact", "checkout"), ("launcher_artifact", "launcher")):
        art = payload[key]
        if type(art) is not dict:
            return {"valid": False, "error": f"{label} artifact must be an object", "receipt": None}
        if type(art.get("binary")) is not str or not art["binary"] or "\0" in art["binary"]:
            return {"valid": False, "error": f"{label} binary path must be non-empty", "receipt": None}
        if type(art.get("bytes")) is not int or art["bytes"] < 0:
            return {"valid": False, "error": f"{label} byte count must be a non-negative integer", "receipt": None}
        if not _is_sha256(art.get("sha256")):
            return {"valid": False, "error": f"{label} sha256 must be 64 lowercase hex characters", "receipt": None}
    rustc = payload["rustc"].strip()
    if not rustc:
        return {"valid": False, "error": "rustc version output must not be empty", "receipt": None}
    sources: dict[str, str] = {}
    for rel, digest in payload["source_sha256"].items():
        if not rel or rel.startswith("/") or "\0" in rel or ".." in rel.split("/"):
            return {"valid": False, "error": f"invalid source path: {rel}", "receipt": None}
        if not _is_sha256(digest):
            return {"valid": False, "error": f"invalid source sha256 for {rel}", "receipt": None}
        sources[rel] = digest
    co, la = payload["checkout_artifact"], payload["launcher_artifact"]
    return {
        "valid": True,
        "error": None,
        "receipt": {
            "binary": co["binary"], "bytes": co["bytes"], "sha256": co["sha256"],
            "rustc": rustc,
            "launcher": {"binary": la["binary"], "bytes": la["bytes"], "sha256": la["sha256"]},
            "source_sha256": sources,
        },
    }


def _receipt_project_policy(payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_build_policy(
        "build-runtime-receipt-project", payload, _receipt_project_policy_python(payload), native=native,
    )


def _probe_sequence(plan: dict[str, Any], *, native: bool = True) -> list[dict[str, Any]]:
    """Both checks must succeed in order before either artifact is published."""
    keys = ("checkout_probe_argv", "launcher_probe_argv")
    payload = {key: plan[key] for key in keys}
    steps = [{"argv": plan[key], "timeout": 5} for key in keys]
    return _exact_build_policy(
        "build-runtime-probe-sequence", payload, {"steps": steps}, native=native,
    )["steps"]


def _publication_plan(plan: dict[str, Any], *, native: bool = True) -> list[list[str]]:
    keys = ("checkout_source", "checkout_dest", "launcher_source", "launcher_dest")
    payload = {key: plan[key] for key in keys}
    pairs = [
        [plan["checkout_source"], plan["checkout_dest"]],
        [plan["launcher_source"], plan["launcher_dest"]],
    ]
    return _exact_build_policy(
        "build-runtime-publication-plan", payload, {"pairs": pairs}, native=native,
    )["pairs"]


def build() -> dict:
    preflight = _preflight_plan_policy({
        "os_name": os.name,
        "has_cargo": bool(shutil.which("cargo")),
        "has_rustc": bool(shutil.which("rustc")),
        "project_root": str(PROJECT),
        "package_dir": str(PACKAGE),
        "state_dir": str(STATE),
        "name": NAME,
        "launcher_name": LAUNCHER_NAME,
    }, native=False)
    if not preflight["admitted"]:
        raise RuntimeError(preflight["error"])
    plan = preflight["plan"]
    state = STATE
    state.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, **plan["cargo_env_overrides"])
    with Path(plan["build_log"]).open("wb") as log:
        subprocess.run(plan["cargo_argv"], cwd=PROJECT, env=env, stdin=subprocess.DEVNULL,
                       stdout=log, stderr=subprocess.STDOUT, check=True, timeout=180)
    probe_env = dict(os.environ, **plan["probe_env_overrides"])
    # Bootstrap must not depend on the runtime being replaced.
    for step in _probe_sequence(plan, native=False):
        subprocess.run(step["argv"], input=b"", capture_output=True,
                       env=probe_env, check=True, timeout=step["timeout"])
    for source_path, dest_path in _publication_plan(plan, native=False):
        _publish(Path(source_path), Path(dest_path))
    version = subprocess.check_output(plan["rustc_version_argv"], text=True).strip()
    inputs = source_inputs(PROJECT)
    projected = _receipt_project_policy({
        "checkout_artifact": _artifact(Path(plan["checkout_dest"])),
        "launcher_artifact": _artifact(Path(plan["launcher_dest"])),
        "rustc": version,
        "source_sha256": {str(p.relative_to(PROJECT)): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in inputs},
    }, native=False)
    if not projected["valid"]:
        raise RuntimeError(projected["error"])
    result = projected["receipt"]
    Path(plan["build_json"]).write_text(json.dumps(result, indent=2) + "\n")
    return result


def _artifact(path: Path) -> dict:
    return {"binary": str(path), "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _publish(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".checkout-", delete=False) as file:
            temporary = Path(file.name)
        shutil.copyfile(source, temporary)
        temporary.chmod(0o755)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    print(json.dumps(build(), indent=2))
