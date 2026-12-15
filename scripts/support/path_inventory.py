"""Ordered path inventories for existing directory readers.

Owner: enumeration only. Allowed imports: pathlib, fnmatch and native transport.
Forbidden imports: state readers, writers and policy. Callers/tests: review,
route and state inventories, test_path_inventory. Verification: ordered names,
scope exclusions and whole-request fallback on a declined or invalid batch.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from support.native_probe_transport import NativeProbe


def _eligible(root: Path, recursive: bool) -> bool:
    if not root.is_absolute() or ".." in root.parts or not NativeProbe.available():
        return False
    if recursive:
        return True
    # Directory size is only a cost hint. Keep tiny flat queues in process.
    try:
        return root.stat().st_size > 4096
    except OSError:
        return False


def _checked(root, result, patterns, recursive, exclude) -> list[Path] | None:
    if type(result) is not dict or set(result) != {"paths", "count"}:
        return None
    names = result["paths"]
    if (type(names) is not list or type(result["count"]) is not int
            or result["count"] != len(names) or len(names) > 32768):
        return None
    paths = []
    previous = ()
    for name in names:
        if type(name) is not str or "\0" in name or not _utf8(name):
            return None
        parts = tuple(name.split("/"))
        if (not recursive and len(parts) != 1) or parts <= previous or len(parts) > 65:
            return None
        if any(part in ("", ".", "..") or part in exclude for part in parts):
            return None
        if not any(fnmatchcase(parts[-1], pattern) for pattern in patterns):
            return None
        paths.append(root.joinpath(*parts))
        previous = parts
    return paths


def _utf8(name: str) -> bool:
    try:
        name.encode()
        return True
    except UnicodeError:
        return False


def _flat_projection(root: Path, pattern: str, projection: str):
    if not _eligible(root, False):
        return None
    return NativeProbe.request("--workflow-query-probe", "path-inventory", {
        "root": str(root), "patterns": [pattern], "recursive": False,
        "exclude": [], "projection": projection,
    })


def regular_files(root: Path) -> list[Path]:
    """Read only the direct file siblings of a reviewed file."""
    result = _flat_projection(root, "*", "regular_files")
    paths = _checked(root, result, ("*",), False, frozenset())
    return paths if paths is not None else [item for item in root.iterdir() if item.is_file()]


def json_file_count(root: Path) -> int:
    result = _flat_projection(root, "*.json", "json_file_count")
    if (type(result) is dict and set(result) == {"count"}
            and type(result["count"]) is int and 0 <= result["count"] <= 32768):
        return result["count"]
    return sum(1 for item in root.glob("*.json") if item.is_file()) if root.exists() else 0


def request_stems(root: Path, prefix: str) -> list[str]:
    """Group HQ request markers by the portion before the first dot."""
    pattern = prefix + "*.json"
    if prefix in ("subreq-", "delreq-"):
        result = _flat_projection(root, pattern, "request_stems")
        if type(result) is dict and set(result) == {"count", "stems"}:
            stems = result["stems"]
            if (type(stems) is list and type(result["count"]) is int
                    and result["count"] == len(stems) <= 32768
                    and all(type(s) is str and s.startswith(prefix) and _utf8(s)
                            and not any(c in s for c in ".\0/") for s in stems)
                    and all(a < b for a, b in zip(stems, stems[1:]))):
                return stems
    return sorted({path.name.split(".", 1)[0] for path in root.glob(pattern)})


def ordered_paths(root: Path, *patterns: str, recursive: bool = False,
                  exclude: frozenset[str] = frozenset()) -> list[Path]:
    """No patterns means iterdir (including its errors). Explicit patterns use glob."""
    requested = patterns or ("*",)
    if _eligible(root, recursive):
        reply = NativeProbe.request("--workflow-query-probe", "path-inventory", {
            "root": str(root), "patterns": list(requested), "recursive": recursive,
            "exclude": sorted(exclude),
        })
        paths = _checked(root, reply, requested, recursive, exclude)
        if paths is not None:
            return paths
    if not patterns and not recursive:
        return sorted(path for path in root.iterdir() if path.name not in exclude)
    glob = root.rglob if recursive else root.glob
    if len(requested) == 1 and not exclude:
        return sorted(glob(requested[0]))
    if len(requested) == 1:
        return sorted(path for path in glob(requested[0])
                      if not exclude.intersection(path.relative_to(root).parts))
    return sorted(path for path in glob("*") if any(fnmatchcase(path.name, p) for p in requested)
                  and not exclude.intersection(path.relative_to(root).parts))
