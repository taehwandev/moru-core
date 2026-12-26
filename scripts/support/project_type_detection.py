"""Detect project type and return appropriate Claude permission entries."""

from __future__ import annotations

import json
import locale
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from support.native_probe_transport import NativeProbe


class PermissionPreview(NamedTuple):
    markers: dict[str, bool]
    scripts: list[list[str]] | None


_SWIFT_CMDS = ("swift build", "swift test", "swift run", "swift package")
_GRADLE_CMDS = ("./gradlew", "gradle")
_RUST_CMDS = ("cargo build", "cargo test", "cargo check", "cargo run", "cargo clippy")
_GO_CMDS = ("go build", "go test", "go run", "go vet", "go generate", "go mod download", "go get")
_PYTHON_CMDS = (
    "uv run", "uv pip install", "uv sync", "poetry run", "poetry install", "pip install", "pip3 install",
)


def expand_project_permissions(
    markers: dict[str, bool], node_scripts: list[list[str]], *, native: bool = True,
) -> list[str]:
    """Expand observed project markers and Node script groups into permission entries."""
    if (
        native and _valid_markers(markers) and type(node_scripts) is list
        and all(type(g) is list and all(type(n) is str for n in g) for g in node_scripts)
    ):
        res = NativeProbe.request("--completion-probe", "doctor-permission-expand", {
            "markers": markers, "node_scripts": node_scripts,
        })
        if (
            isinstance(res, dict) and set(res) == {"entries", "count"}
            and type(res["entries"]) is list and all(type(e) is str for e in res["entries"])
            and type(res["count"]) is int and res["count"] == len(res["entries"])
        ):
            return res["entries"]
    return _expand_permissions_python(markers, node_scripts)


def _expand_permissions_python(markers: dict[str, bool], node_scripts: list[list[str]]) -> list[str]:
    entries: list[str] = []
    if markers.get("swift"):
        entries += _cmd_list(_SWIFT_CMDS)
    if node_scripts:
        entries += _dedupe([entry for group in node_scripts for entry in _entries_for_scripts(group)])
    if markers.get("gradle"):
        entries += _cmd_list(_GRADLE_CMDS)
    if markers.get("rust"):
        entries += _cmd_list(_RUST_CMDS)
    if markers.get("go"):
        entries += _cmd_list(_GO_CMDS)
    if markers.get("python_packaged") or markers.get("python_scripts"):
        entries.append("Edit(**/*.py)")
        if markers.get("python_packaged"):
            entries += _cmd_list(_PYTHON_CMDS)
    return entries


def detect_project_permissions(
    project_path: Path, *, native_node_scan: bool = False, native_markers: bool = False,
    preview_markers: dict[str, bool] | None = None,
    preview_scripts: list[list[str]] | None = None,
    native_expand: bool = False,
) -> list[str]:
    """Return permission entries for a project based on detected build tools.

    Covers parameter variations via the 'cmd *' wildcard form so one install
    handles any argument combination at runtime.
    """
    markers = _native_permission_markers(project_path) if native_markers else (preview_markers or {})
    use_native = (native_expand or native_markers or native_node_scan) and preview_markers is None
    resolved = _resolve_all_markers(project_path, markers)
    node_groups = _collect_node_groups(project_path, native_scan=native_node_scan, preview=preview_scripts)
    return expand_project_permissions(resolved, node_groups, native=use_native)


def _native_permission_markers(project_path: Path) -> dict[str, bool]:
    markers = NativeProbe.request("--completion-probe", "doctor-permission-markers", {"project": str(project_path)})
    return markers if _valid_markers(markers) else {}


def _valid_markers(markers: object) -> bool:
    keys = {"swift", "gradle", "rust", "go", "python_packaged", "python_scripts"}
    return isinstance(markers, dict) and set(markers) == keys and all(type(v) is bool for v in markers.values())


def _preview_scripts(groups: object) -> list[list[str]] | None:
    """An empty list means no manifests. An empty group still enables install commands."""
    if type(groups) is not list or len(groups) > 4096:
        return None
    names = size = 0
    for group in groups:
        if type(group) is not list or names + len(group) > 4096:
            return None
        names += len(group)
        if any(type(name) is not str for name in group) or len(set(group)) != len(group):
            return None
        try:
            size += sum(len(name.encode("utf-8")) for name in group)
        except UnicodeEncodeError:
            return None
        if size > 256 * 1024:
            return None
    return groups


def preview_project_markers(projects: list[Path]) -> dict[Path, PermissionPreview]:
    """Accept a complete ordered snapshot only for bounded setup previews."""
    if not 2 <= len(projects) <= 32 or len(set(projects)) != len(projects):
        return {}
    payload = {"projects": [str(path) for path in projects]}
    include_scripts = locale.getpreferredencoding(False).lower() == "utf-8"
    if include_scripts:
        payload["node_scripts"] = True
    result = NativeProbe.request("--completion-probe", "doctor-permission-markers", payload)
    if not isinstance(result, dict) or set(result) != {"rows"}:
        return {}
    rows = result["rows"]
    if not isinstance(rows, list) or len(rows) != len(projects):
        return {}
    previews = {}
    for path, row in zip(projects, rows):
        if (not isinstance(row, dict) or set(row) not in ({"project", "markers"}, {"project", "markers", "scripts"})
                or row["project"] != str(path) or not _valid_markers(row["markers"])):
            return {}
        scripts = _preview_scripts(row.get("scripts")) if include_scripts else None
        previews[path] = PermissionPreview(row["markers"], scripts)
    return previews


def _resolve_all_markers(project_path: Path, markers: dict[str, bool]) -> dict[str, bool]:
    if _valid_markers(markers):
        return markers
    packaged = markers["python_packaged"] if "python_packaged" in markers else _has_python_packaging(project_path)
    return {
        "swift": markers["swift"] if "swift" in markers else _has_swift(project_path),
        "gradle": markers["gradle"] if "gradle" in markers else _has_gradle(project_path),
        "rust": markers["rust"] if "rust" in markers else (project_path / "Cargo.toml").exists(),
        "go": markers["go"] if "go" in markers else (project_path / "go.mod").exists(),
        "python_packaged": packaged,
        "python_scripts": (
            markers["python_scripts"] if "python_scripts" in markers
            else (False if packaged else _has_python_sources(project_path))
        ),
    }


def _has_swift(project_path: Path) -> bool:
    return (
        (project_path / "Package.swift").exists()
        or any(project_path.glob("*.xcodeproj"))
        or any(project_path.glob("*.xcworkspace"))
    )


def _collect_node_groups(
    project_path: Path, *, native_scan: bool = False, preview: list[list[str]] | None = None,
) -> list[list[str]]:
    if preview is not None:
        return preview
    if native_scan and locale.getpreferredencoding(False).lower() == "utf-8":
        native = NativeProbe.request("--completion-probe", "doctor-node-manifests", {"project": str(project_path)})
        if native is not None and set(native) == {"scripts"}:
            groups = native["scripts"]
            if isinstance(groups, list) and all(
                isinstance(group, list) and all(isinstance(name, str) for name in group)
                for group in groups
            ):
                return groups
    groups: list[list[str]] = []
    for pkg_json in _find_package_jsons(project_path):
        try:
            data = json.loads(pkg_json.read_text())
        except Exception:
            continue
        groups.append(list(data.get("scripts", {})))
    return groups


def _find_package_jsons(project_path: Path) -> list[Path]:
    """Return package.json files at root or one level deep (monorepo support)."""
    found = []
    root_pkg = project_path / "package.json"
    if root_pkg.exists():
        found.append(root_pkg)
    # Monorepo: apps/*, packages/*, etc. — limit depth to avoid node_modules
    for sub in project_path.iterdir():
        if sub.is_dir() and sub.name not in ("node_modules", ".git", "dist", ".next", "build"):
            sub_pkg = sub / "package.json"
            if sub_pkg.exists():
                found.append(sub_pkg)
    return found


def _entries_for_scripts(scripts: Iterable[str]) -> list[str]:
    entries: list[str] = []
    for name in scripts:
        for runner in ("npm run", "bun run", "yarn", "pnpm run"):
            entries += _cmd_entries(f"{runner} {name}")
    for install_cmd in (
        "npm install", "npm i", "npm ci",
        "bun install", "bun i",
        "yarn install", "yarn",
        "pnpm install", "pnpm i",
    ):
        entries += _cmd_entries(install_cmd)
    return entries


def _has_gradle(project_path: Path) -> bool:
    return (
        (project_path / "build.gradle.kts").exists()
        or (project_path / "build.gradle").exists()
        or (project_path / "settings.gradle.kts").exists()
        or any(project_path.rglob("build.gradle.kts"))
    )


def _has_python_packaging(project_path: Path) -> bool:
    return (
        (project_path / "pyproject.toml").exists()
        or (project_path / "setup.py").exists()
        or (project_path / "requirements.txt").exists()
    )


def _has_python_sources(project_path: Path) -> bool:
    """Detect script-style Python repos that ship no packaging manifest.

    Bounded to the top two levels so this stays cheap on large checkouts.
    """
    if any(project_path.glob("*.py")):
        return True
    for child in project_path.iterdir():
        if child.name.startswith(".") or not child.is_dir():
            continue
        if any(child.glob("*.py")):
            return True
    return False


# ── Helpers ────────────────────────────────────────────────────────────────

def _cmd_entries(base: str) -> list[str]:
    """Return exact and wildcard-arg forms for a base command."""
    return [f"Bash({base})", f"Bash({base} *)"]


def _cmd_list(bases: Iterable[str]) -> list[str]:
    return [entry for base in bases for entry in _cmd_entries(base)]


def _same_json(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def validate_permission_preview_batch(
    projects: list[str], reply: object, *, include_scripts: bool,
) -> dict[str, object]:
    """Fail-closed validation of batched marker preview bounds and row shapes."""
    eligible = 2 <= len(projects) <= 32 and len(set(projects)) == len(projects)
    valid = False
    flags: list[bool] = []
    if eligible and isinstance(reply, dict) and set(reply) == {"rows"}:
        rows = reply["rows"]
        if isinstance(rows, list) and len(rows) == len(projects):
            valid = True
            for expected_path, row in zip(projects, rows):
                if (not isinstance(row, dict)
                        or set(row) not in ({"project", "markers"}, {"project", "markers", "scripts"})
                        or row["project"] != expected_path or not _valid_markers(row["markers"])):
                    valid = False
                    flags = []
                    break
                flags.append(bool(include_scripts and _preview_scripts(row.get("scripts")) is not None))
    fallback = {"eligible": eligible, "valid": valid, "valid_scripts_flags": flags}
    if NativeProbe.available():
        native = NativeProbe.request("--completion-probe", "doctor-validation-policy", {
            "mode": "validate_preview_batch", "projects": list(projects),
            "include_scripts": bool(include_scripts), "reply": reply,
        })
        if isinstance(native, dict) and _same_json(native, fallback):
            return native
    return fallback


def filter_project_scan_dirs(entries: list[dict[str, object]], *, kind: str) -> list[str]:
    """Filter child directory names for Node monorepo or Python source scanning."""
    excluded = ("node_modules", ".git", "dist", ".next", "build")
    if kind == "node_monorepo":
        expected = [str(e["name"]) for e in entries if e.get("is_dir") is True and e.get("name") not in excluded]
    elif kind == "python_sources":
        expected = [str(e["name"]) for e in entries if e.get("is_dir") is True and not str(e["name"]).startswith(".")]
    else:
        raise ValueError(f"unsupported scan dir kind: {kind}")
    if NativeProbe.available():
        native = NativeProbe.request("--completion-probe", "doctor-remediation-policy", {
            "mode": "filter_scan_dirs", "submode": kind, "entries": entries,
        })
        if isinstance(native, dict) and _same_json(native, {"eligible_dirs": expected}):
            return native["eligible_dirs"]
    return expected


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for v in values:
        if v not in seen:
            seen.add(v)
            result.append(v)
    return result
