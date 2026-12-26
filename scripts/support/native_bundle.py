"""Offline, host/source-bound native artifact transport.

Owner: explicit portable archive validation and local artifact publication.
Allowed imports: stdlib, support.native_source_inputs, and support.native_probe_transport.
Forbidden: compiler, network, global configuration.
Callers/tests: native-runtime-bundle.py; test_native_bundle.
"""
from __future__ import annotations

import hashlib
import gzip
import io
import json
import os
from pathlib import Path
import platform
import tarfile
import tempfile

from support.native_probe_transport import NativeProbe

_BINARIES = ("moru-checkout-identity", "moru-native-launcher")
_MANIFEST = "manifest.json"
_MAX_BYTES = 32 * 1024 * 1024
# The per-source digest inventory alone exceeds 128 KiB on current builds.
_MAX_MANIFEST = 256 * 1024


def bundle_cli_plan(argv: list[str], default_root: Path, expected: dict[str, str]) -> dict[str, str]:
    """Accept only the exact command and paths selected by argparse."""
    reply = NativeProbe.request("--completion-probe", "native-bundle-cli-plan", {
        "argv": argv, "default_root": str(default_root),
    })
    return reply if type(reply) is dict and reply == expected else expected


def _host() -> dict[str, str]:
    system = {"Darwin": "macos", "Linux": "linux"}.get(platform.system())
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64",
            "amd64": "x86_64"}.get(platform.machine().lower())
    if system is None or arch is None:
        raise ValueError("native bundles support macOS/Linux arm64 and x86_64 only")
    return {"os": system, "arch": arch}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sources(root: Path) -> dict[str, str]:
    from support.native_source_inputs import source_inputs
    package = root / "native/checkout-identity"
    rust = sorted((package / "src").rglob("*.rs"))
    if not rust:
        raise ValueError("native source tree is missing")
    return {str(p.relative_to(root)): _digest(p.read_bytes()) for p in source_inputs(root)}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result


def _json(data: bytes) -> dict:
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid bundle JSON") from error
    if not isinstance(value, dict):
        raise ValueError("bundle JSON must be an object")
    return value


def _observed_artifacts(payloads: dict[str, bytes]) -> dict[str, dict[str, object]]:
    return {name: {"bytes": len(payloads[name]), "sha256": _digest(payloads[name])} for name in _BINARIES}


def _validate_manifest_local(root: Path, manifest: dict, observed: dict[str, dict[str, object]],
                             expected_sources: dict[str, str] | None = None) -> dict[str, str]:
    if set(manifest) != {"schema_version", "platform", "rustc", "source_sha256", "artifacts"}:
        raise ValueError("invalid manifest fields")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ValueError("unsupported bundle schema")
    host = _host()
    if manifest["platform"] != host:
        raise ValueError("bundle platform does not match this host")
    if not isinstance(manifest["rustc"], str) or not 0 < len(manifest["rustc"]) <= 512:
        raise ValueError("invalid compiler metadata")
    sources = _sources(root) if expected_sources is None else expected_sources
    if manifest["source_sha256"] != sources:
        raise ValueError("bundle sources do not match this checkout")
    artifacts = manifest["artifacts"]
    if not isinstance(artifacts, dict) or set(artifacts) != set(_BINARIES):
        raise ValueError("invalid bundle artifacts")
    for name in _BINARIES:
        entry = artifacts[name]
        if not isinstance(entry, dict) or set(entry) != {"bytes", "sha256"}:
            raise ValueError("invalid artifact metadata")
        if (type(entry["bytes"]) is not int or entry["bytes"] <= 0
                or entry["bytes"] != observed[name]["bytes"]
                or entry["sha256"] != observed[name]["sha256"]):
            raise ValueError("bundle artifact hash or size mismatch")
    return host


def _validate_manifest(root: Path, manifest: dict, payloads: dict[str, bytes]) -> None:
    observed = _observed_artifacts(payloads)
    try:
        expected_sources = _sources(root)
    except ValueError:
        _validate_manifest_local(root, manifest, observed)
        return
    native = NativeProbe.request("--completion-probe", "native-bundle-validate-manifest", {
        "manifest": manifest, "host_system": platform.system(), "host_machine": platform.machine(),
        "expected_sources": expected_sources, "observed_artifacts": observed,
    })
    try:
        host = _validate_manifest_local(root, manifest, observed, expected_sources)
    except ValueError as error:
        if isinstance(native, dict) and native == {"ok": False, "error": str(error)} and native["ok"] is False:
            raise ValueError(native["error"]) from None
        raise
    if isinstance(native, dict) and native == {"ok": True, "platform": host} and native["ok"] is True:
        return


def _pack_plan(root: Path, receipt: dict, payloads: dict[str, bytes]) -> tuple[dict, bytes]:
    observed = _observed_artifacts(payloads)
    try:
        expected_sources = _sources(root)
    except ValueError:
        expected_sources = None
    native = None if expected_sources is None else NativeProbe.request(
        "--completion-probe", "native-bundle-pack-plan", {
            "receipt": receipt, "host_system": platform.system(), "host_machine": platform.machine(),
            "expected_sources": expected_sources, "observed_artifacts": observed,
            "limits": {"max_manifest": _MAX_MANIFEST, "max_bytes": _MAX_BYTES},
        },
    )
    try:
        artifacts = {
            name: {"bytes": entry.get("bytes"), "sha256": entry.get("sha256")}
            for name, entry in ((_BINARIES[0], receipt), (_BINARIES[1], receipt.get("launcher")))
        }
        manifest = {"schema_version": 1, "platform": _host(), "rustc": receipt.get("rustc"),
                    "source_sha256": receipt.get("source_sha256"), "artifacts": artifacts}
        _validate_manifest_local(root, manifest, observed, expected_sources)
        manifest_json = json.dumps(manifest, sort_keys=True) + "\n"
        manifest_bytes = manifest_json.encode()
        if len(manifest_bytes) > _MAX_MANIFEST:
            raise ValueError("bundle manifest exceeds size limit")
        if len(manifest_bytes) + sum(len(data) for data in payloads.values()) >= _MAX_BYTES:
            raise ValueError("bundle exceeds expanded size limit")
    except ValueError as error:
        if isinstance(native, dict) and native == {"ok": False, "error": str(error)} and native["ok"] is False:
            raise ValueError(native["error"]) from None
        raise
    if (isinstance(native, dict) and set(native) == {"ok", "manifest", "manifest_json"}
            and native["ok"] is True and native["manifest"] == manifest
            and native["manifest_json"] == manifest_json):
        return native["manifest"], native["manifest_json"].encode()
    return manifest, manifest_bytes


def _install_plan(root: Path, manifest: dict, payloads: dict[str, bytes], state: Path) -> dict:
    observed = _observed_artifacts(payloads)
    binary_paths = {name: str(state / "bin" / name) for name in _BINARIES}
    try:
        expected_sources = _sources(root)
    except ValueError:
        expected_sources = None
    native = None if expected_sources is None else NativeProbe.request(
        "--completion-probe", "native-bundle-install-plan", {
            "manifest": manifest, "host_system": platform.system(), "host_machine": platform.machine(),
            "expected_sources": expected_sources, "observed_artifacts": observed,
            "binary_paths": binary_paths,
        },
    )
    try:
        _validate_manifest_local(root, manifest, observed, expected_sources)
    except ValueError as error:
        if isinstance(native, dict) and native == {"ok": False, "error": str(error)} and native["ok"] is False:
            raise ValueError(native["error"]) from None
        raise
    records = {name: {"binary": binary_paths[name], **manifest["artifacts"][name]} for name in _BINARIES}
    receipt = {**records[_BINARIES[0]], "launcher": records[_BINARIES[1]],
               "rustc": manifest["rustc"], "source_sha256": manifest["source_sha256"]}
    if (isinstance(native, dict) and set(native) == {"ok", "receipt"}
            and native["ok"] is True and native["receipt"] == receipt):
        return native["receipt"]
    return receipt


def _member_total(member: tarfile.TarInfo, duplicate: bool, total: int) -> int:
    """Check the header before reading any member data."""
    error = None
    if (member.name not in (_MANIFEST, *_BINARIES) or duplicate
            or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
            or member.size < 0 or member.size >= _MAX_BYTES):
        error = "unexpected or unsafe bundle member"
    elif member.name == _MANIFEST and member.size > _MAX_MANIFEST:
        error = "bundle manifest exceeds size limit"
    elif total + member.size >= _MAX_BYTES:
        error = "bundle exceeds expanded size limit"
    expected = {"error": error, "total": None if error else total + member.size}
    reply = None
    if len(member.name) <= 128:
        try:
            reply = NativeProbe.request("--completion-probe", "native-bundle-member", {
                "name": member.name, "duplicate": duplicate, "type": member.type.hex(),
                "size": member.size, "total": total,
            })
        except (OSError, ValueError, RuntimeError):
            pass
    if type(reply) is not dict or reply != expected or type(reply["total"]) is not type(expected["total"]):
        reply = expected
    if reply["error"] is not None:
        raise ValueError(reply["error"])
    return reply["total"]


def _read_bundle(archive: Path) -> tuple[dict, dict[str, bytes]]:
    if archive.stat().st_size >= _MAX_BYTES:
        raise ValueError("bundle exceeds archive limit")
    with archive.open("rb") as stream:
        raw = stream.read(_MAX_BYTES)
    if len(raw) >= _MAX_BYTES:
        raise ValueError("bundle exceeds archive limit")
    try:
        if raw.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(_MAX_BYTES)
        if len(raw) >= _MAX_BYTES:
            raise ValueError("bundle exceeds expanded size limit")
    except (OSError, EOFError) as error:
        raise ValueError("invalid compressed bundle") from error
    contents = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as bundle:
            for member in bundle:
                total = _member_total(member, member.name in contents, total)
                stream = bundle.extractfile(member)
                if stream is None:
                    raise ValueError("unreadable bundle member")
                data = stream.read(member.size + 1)
                if len(data) != member.size:
                    raise ValueError("truncated bundle member")
                contents[member.name] = data
    except (tarfile.TarError, EOFError) as error:
        raise ValueError("invalid bundle archive") from error
    if set(contents) != {_MANIFEST, *_BINARIES}:
        raise ValueError("bundle members are incomplete")
    manifest = _json(contents.pop(_MANIFEST))
    return manifest, contents


def pack_bundle(root: Path, archive: Path) -> dict:
    """Package an already verified local build; never compile or download."""
    root = root.resolve()
    state = root / ".moru/native"
    receipt = _json((state / "build.json").read_bytes())
    payloads = {}
    for name, entry in ((_BINARIES[0], receipt), (_BINARIES[1], receipt.get("launcher"))):
        path = state / "bin" / name
        if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError("native build artifact is missing or unsafe")
        if path.stat().st_size >= _MAX_BYTES or not isinstance(entry, dict):
            raise ValueError("invalid build artifact")
        payloads[name] = path.read_bytes()
    manifest, manifest_bytes = _pack_plan(root, receipt, payloads)
    contents = {_MANIFEST: manifest_bytes, **payloads}
    archive = archive.absolute()
    protected = {state / "build.json", *(state / "bin" / n for n in _BINARIES)}
    if archive in protected:
        raise ValueError("archive cannot replace a native build input")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".native-pack-", dir=archive.parent) as directory:
        temporary = Path(directory) / "bundle.tar.gz"
        with tarfile.open(temporary, "w:gz") as bundle:
            for name, data in contents.items():
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(data), 0o755 if name in _BINARIES else 0o644
                bundle.addfile(member, io.BytesIO(data))
        if temporary.stat().st_size >= _MAX_BYTES:
            raise ValueError("bundle exceeds archive limit")
        temporary.replace(archive)
    return manifest


def install_bundle(root: Path, archive: Path) -> dict:
    """Validate everything, then publish binaries and finally their receipt."""
    root = root.resolve()
    manifest, payloads = _read_bundle(archive)
    state = root / ".moru/native"
    receipt = _install_plan(root, manifest, payloads, state)
    paths = [root / ".moru", state, state / "bin", state / "build.json",
             *(state / "bin" / name for name in _BINARIES)]
    if any(path.is_symlink() for path in paths):
        raise ValueError("native installation path must not be a symlink")
    state.mkdir(parents=True, exist_ok=True)
    (state / "bin").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".native-install-", dir=state) as directory:
        stage = Path(directory)
        for name, data in payloads.items():
            path = stage / name
            path.write_bytes(data)
            path.chmod(0o755)
        receipt_path = stage / "build.json"
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
        # Retire the old receipt before any binary replacement. A publication
        # failure cannot leave a stale receipt authorizing a mixed build.
        previous = state / "build.json"
        if previous.exists():
            previous.replace(stage / "previous-build.json")
        for name in _BINARIES:
            (stage / name).replace(state / "bin" / name)
        receipt_path.replace(state / "build.json")
    return receipt
