#!/usr/bin/env python3
"""Check Android external skill source manifest coverage."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "platforms/android/skills/android-external-skill-source-coverage/references/current-guidance.md"
SOURCES = {
    "android": Path("/private/tmp/notmid-moru-source-android-skills"),
    "compose": Path("/private/tmp/notmid-moru-source-compose-performance-skills"),
    "chrisbanes": Path("/private/tmp/notmid-moru-source-chrisbanes-skills"),
}
NATIVE_ATTEMPT = "_MORU_ANDROID_MANIFEST_NATIVE_ATTEMPT"
_RELEVANT_BASENAMES = frozenset({
    "SKILL.md", "README.md", "INDEX.md", "CONTRIBUTING.md", "AGENTS.md", "CLAUDE.md", "skills.schema.json",
})


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_android_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any], *,
                          native: bool = True) -> dict[str, Any]:
    if not native or not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _delegation_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "try_native":
        delegate = (
            not payload["is_package"]
            and payload.get("backend") != "python"
            and payload.get("pointer_resolved") is not None
            and payload.get("pointer_resolved") == payload["script_root"]
            and bool(payload["native_exists"])
        )
        return {"delegate": delegate}
    if mode == "child_status":
        code = int(payload["returncode"])
        accepted = code in (0, 1)
        return {"accepted": accepted, "exit_code": code if accepted else None}
    if mode == "entry_guard":
        if payload.get("native_attempt") == "1":
            return {"action": "defer_fallback", "exit_code": 125, "stderr": None}
        if not payload["manifest_exists"]:
            return {"action": "missing_manifest", "exit_code": 1, "stderr": f"missing manifest: {payload['manifest_path']}\n"}
        return {"action": "run", "exit_code": 0, "stderr": None}
    raise ValueError(f"unsupported delegation mode: {mode}")


def _delegation_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_android_policy(
        "android-manifest-delegation-policy", {"mode": mode, **payload},
        _delegation_policy_python(mode, payload), native=native,
    )


def _filter_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "filter_relevant":
        relevant: set[str] = set()
        excluded = 0
        for rel in payload["paths"]:
            basename = rel.rsplit("/", 1)[-1]
            if basename in _RELEVANT_BASENAMES or "/references/" in rel or rel.startswith("docs/"):
                relevant.add(rel)
            else:
                excluded += 1
        return {"relevant": sorted(relevant), "excluded_count": excluded}
    if mode == "extract_doc_candidates":
        candidates = {
            m.group(1)
            for m in re.finditer(r"`([^`]+)`", payload["text"])
            if not m.group(1).startswith("/")
            and "\0" not in m.group(1)
            and (m.group(1).endswith(".md") or m.group(1).endswith(".json"))
        }
        return {"candidates": sorted(candidates)}
    raise ValueError(f"unsupported filter mode: {mode}")


def _filter_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_android_policy(
        "android-manifest-filter-policy", {"mode": mode, **payload},
        _filter_policy_python(mode, payload), native=native,
    )


def _drift_report_policy_python(payload: dict[str, Any]) -> dict[str, Any]:
    failed = False
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    sources: list[dict[str, Any]] = []
    for src in payload["sources"]:
        name, root = src["name"], src["source_root"]
        if not src["exists"]:
            failed = True
            stderr_lines.append(f"[{name}] missing source snapshot: {root}")
            sources.append({
                "name": name, "status": "missing_snapshot", "commit": None,
                "actual_count": 0, "listed_count": 0, "missing": [], "stale": [],
            })
            continue
        actual, listed = set(src["actual"]), set(src["listed"])
        missing, stale = sorted(actual - listed), sorted(listed - actual)
        commit = src["commit"]
        stdout_lines.append(
            f"[{name}] commit={commit} actual={len(actual)} listed={len(listed)} "
            f"missing={len(missing)} stale={len(stale)}"
        )
        if missing:
            failed = True
            stdout_lines.append("missing:")
            stdout_lines.extend(f"- {item}" for item in missing)
        if stale:
            failed = True
            stdout_lines.append("stale:")
            stdout_lines.extend(f"- {item}" for item in stale)
        sources.append({
            "name": name, "status": "ok" if not missing and not stale else "drift",
            "commit": commit, "actual_count": len(actual), "listed_count": len(listed),
            "missing": missing, "stale": stale,
        })
    return {
        "failed": failed,
        "exit_code": 1 if failed else 0,
        "stdout_lines": stdout_lines,
        "stderr_lines": stderr_lines,
        "sources": sources,
    }


def _drift_report_policy(payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_android_policy(
        "android-manifest-drift-report", payload, _drift_report_policy_python(payload), native=native,
    )


def try_native() -> int | None:
    """Reuse the installed alias only for the checkout that owns this script."""
    state = Path.home() / ".moru"
    launcher = state / "bin/moru-hook"
    native = launcher.with_name("moru-hook-native")
    try:
        raw_pointer = (state / "moru-root").read_text(encoding="utf-8").strip()
        pointer_resolved = str(Path(raw_pointer).resolve()) if raw_pointer else None
    except (OSError, ValueError, RuntimeError):
        return None
    admitted = _delegation_policy("try_native", {
        "backend": os.environ.get("MORU_LAUNCHER_BACKEND"),
        "pointer_resolved": pointer_resolved,
        "script_root": str(ROOT),
        "native_exists": native.is_file(),
        "is_package": __package__ is not None,
    }, native=False)
    if not admitted["delegate"]:
        return None
    try:
        result = subprocess.run(
            [native, launcher, "check-android-skill-manifest", *sys.argv[1:]],
            env={**os.environ, "MORU_HOME": str(ROOT), "MORU_HOOK_SOFT_FAIL": "0", NATIVE_ATTEMPT: "1"},
            capture_output=True,
            check=False,
        )
    except (OSError, ValueError, RuntimeError):
        return None
    checked = _delegation_policy("child_status", {"returncode": result.returncode}, native=False)
    if not checked["accepted"]:
        return None
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return checked["exit_code"]


def _compact_inventory(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    sources = []
    matched = False
    for source in snapshots:
        if not source["exists"]:
            sources.append(source)
            continue
        positions = {path: index for index, path in enumerate(source["actual"])}
        listed = [positions.get(path, path) for path in source["listed"]]
        matched = matched or any(type(item) is int for item in listed)
        sources.append({**source, "listed": listed})
    return sources if matched else None


def _manifest_output(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    payload = {"sources": snapshots}
    report = _drift_report_policy(payload, native=False)
    lines = [[stream, line] for stream in ("stderr", "stdout")
             for line in report[f"{stream}_lines"]]
    fallback = {"lines": lines, "exit_code": report["exit_code"]}
    if not NativeProbe.available():
        return fallback
    compact = _compact_inventory(snapshots)
    try:
        if compact is not None:
            return _exact_android_policy("android-manifest-inventory", {"sources": compact}, fallback)
        return _exact_android_policy("android-manifest-output", payload, fallback)
    except (OSError, RuntimeError, ValueError):
        return fallback


def main() -> int:
    guard = _delegation_policy("entry_guard", {
        "native_attempt": os.environ.get(NATIVE_ATTEMPT),
        "manifest_exists": MANIFEST.exists(),
        "manifest_path": str(MANIFEST),
    }, native=False)
    if guard["action"] != "run":
        if guard["stderr"]:
            sys.stderr.write(guard["stderr"])
        return guard["exit_code"]
    text = MANIFEST.read_text(encoding="utf-8")
    snapshots: list[dict[str, Any]] = []
    for name, source_root in SOURCES.items():
        if not source_root.exists():
            snapshots.append({
                "name": name, "source_root": str(source_root), "exists": False,
                "commit": "unknown", "actual": [], "listed": [],
            })
            continue
        snapshots.append({
            "name": name,
            "source_root": str(source_root),
            "exists": True,
            "commit": git_head(source_root),
            "actual": sorted(actual_files(source_root)),
            "listed": sorted(listed_files(text, source_root)),
        })
    output = _manifest_output(snapshots)
    for stream, line in output["lines"]:
        print(line, file=sys.stderr if stream == "stderr" else sys.stdout)
    return output["exit_code"]


def actual_files(source_root: Path) -> set[str]:
    file_rels = [
        str(path.relative_to(source_root))
        for path in ordered_paths(source_root, "*", recursive=True)
        if path.is_file()
    ]
    return set(_filter_policy("filter_relevant", {"paths": file_rels}, native=False)["relevant"])


def is_manifest_relevant(source_root: Path, path: Path) -> bool:
    if not path.is_file():
        return False
    relative = str(path.relative_to(source_root))
    return bool(_filter_policy("filter_relevant", {"paths": [relative]}, native=False)["relevant"])


def listed_files(text: str, source_root: Path) -> set[str]:
    candidates = _filter_policy("extract_doc_candidates", {"text": text}, native=False)["candidates"]
    return {candidate for candidate in candidates if (source_root / candidate).is_file()}


def git_head(source_root: Path) -> str:
    result = run_git(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


if __name__ == "__main__":
    native_code = try_native() if __package__ is None else None
    raise SystemExit(main() if native_code is None else native_code)
