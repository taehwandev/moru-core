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


def detect_project_permissions(
    project_path: Path, *, native_node_scan: bool = False, native_markers: bool = False,
    preview_markers: dict[str, bool] | None = None,
    preview_scripts: list[list[str]] | None = None,
) -> list[str]:
    """Return permission entries for a project based on detected build tools.

    Covers parameter variations via the 'cmd *' wildcard form so one install
    handles any argument combination at runtime.
    """
    markers = _native_permission_markers(project_path) if native_markers else (preview_markers or {})
    entries: list[str] = []
    entries += _swift_permissions(project_path, present=markers.get("swift"))
    entries += _node_permissions(project_path, native_scan=native_node_scan, preview=preview_scripts)
    entries += _gradle_permissions(project_path, present=markers.get("gradle"))
    entries += _rust_permissions(project_path, present=markers.get("rust"))
    entries += _go_permissions(project_path, present=markers.get("go"))
    entries += _python_permissions(
        project_path, packaged=markers.get("python_packaged"), scripts=markers.get("python_scripts"),
    )
    return entries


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


# ── Swift / Xcode ──────────────────────────────────────────────────────────

def _swift_permissions(project_path: Path, *, present: bool | None = None) -> list[str]:
    is_swift = present if present is not None else (
        (project_path / "Package.swift").exists()
        or any(project_path.glob("*.xcodeproj"))
        or any(project_path.glob("*.xcworkspace"))
    )
    if not is_swift:
        return []
    entries: list[str] = []
    for base in ("swift build", "swift test", "swift run", "swift package"):
        entries += _cmd_entries(base)
    return entries


# ── Node.js / Bun / npm ────────────────────────────────────────────────────

def _node_permissions(project_path: Path, *, native_scan: bool = False,
                      preview: list[list[str]] | None = None) -> list[str]:
    if preview is not None:
        return _dedupe([entry for group in preview for entry in _entries_for_scripts(group)])
    if native_scan and locale.getpreferredencoding(False).lower() == "utf-8":
        native = NativeProbe.request("--completion-probe", "doctor-node-manifests", {"project": str(project_path)})
        if native is not None and set(native) == {"scripts"}:
            groups = native["scripts"]
            if isinstance(groups, list) and all(
                isinstance(group, list) and all(isinstance(name, str) for name in group)
                for group in groups
            ):
                return _dedupe([entry for group in groups for entry in _entries_for_scripts(group)])
    entries: list[str] = []
    for pkg_json in _find_package_jsons(project_path):
        entries += _entries_for_package_json(pkg_json)
    return _dedupe(entries)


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


def _entries_for_package_json(pkg_json: Path) -> list[str]:
    try:
        data = json.loads(pkg_json.read_text())
    except Exception:
        return []

    return _entries_for_scripts(data.get("scripts", {}))


def _entries_for_scripts(scripts: Iterable[str]) -> list[str]:
    entries: list[str] = []
    for name in scripts:
        for runner in ("npm run", "bun run", "yarn", "pnpm run"):
            entries += _cmd_entries(f"{runner} {name}")

    # Install commands (always needed in a Node project)
    for install_cmd in (
        "npm install", "npm i", "npm ci",
        "bun install", "bun i",
        "yarn install", "yarn",
        "pnpm install", "pnpm i"
    ):
        entries += _cmd_entries(install_cmd)

    return entries


# ── Gradle (Kotlin/Java) ───────────────────────────────────────────────────

def _gradle_permissions(project_path: Path, *, present: bool | None = None) -> list[str]:
    has_gradle = present if present is not None else (
        (project_path / "build.gradle.kts").exists()
        or (project_path / "build.gradle").exists()
        or (project_path / "settings.gradle.kts").exists()
        or any(project_path.rglob("build.gradle.kts"))  # monorepo / nested modules
    )
    if not has_gradle:
        return []
    entries: list[str] = []
    for base in ("./gradlew", "gradle"):
        entries += _cmd_entries(base)
    return entries


# ── Rust / Cargo ───────────────────────────────────────────────────────────

def _rust_permissions(project_path: Path, *, present: bool | None = None) -> list[str]:
    has_cargo = present if present is not None else (project_path / "Cargo.toml").exists()
    if not has_cargo:
        return []
    entries: list[str] = []
    for base in ("cargo build", "cargo test", "cargo check", "cargo run", "cargo clippy"):
        entries += _cmd_entries(base)
    return entries


# ── Go ─────────────────────────────────────────────────────────────────────

def _go_permissions(project_path: Path, *, present: bool | None = None) -> list[str]:
    has_go = present if present is not None else (project_path / "go.mod").exists()
    if not has_go:
        return []
    entries: list[str] = []
    for base in (
        "go build", "go test", "go run", "go vet", "go generate",
        "go mod download", "go get"
    ):
        entries += _cmd_entries(base)
    return entries


# ── Python ─────────────────────────────────────────────────────────────────

def _python_permissions(
    project_path: Path, *, packaged: bool | None = None, scripts: bool | None = None,
) -> list[str]:
    packaged = packaged if packaged is not None else (
        (project_path / "pyproject.toml").exists()
        or (project_path / "setup.py").exists()
        or (project_path / "requirements.txt").exists()
    )
    if not (packaged or (scripts if scripts is not None else _has_python_sources(project_path))):
        return []
    # Edit only. Claude Code matches file permissions against Edit(path) rules
    # and not Write(path) ones, so a Write rule approved nothing and printed a
    # startup warning in every Python project that carried it.
    entries: list[str] = [
        "Edit(**/*.py)",
    ]
    if not packaged:
        return entries
    for base in (
        "uv run", "uv pip install", "uv sync",
        "poetry run", "poetry install",
        "pip install", "pip3 install"
    ):
        entries += _cmd_entries(base)
    return entries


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
    return [
        f"Bash({base})",
        f"Bash({base} *)",
    ]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for v in values:
        if v not in seen:
            seen.add(v)
            result.append(v)
    return result
