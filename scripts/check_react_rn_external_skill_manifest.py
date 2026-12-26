#!/usr/bin/env python3
"""Validate the reviewed React/RN external skill source manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = (
    ROOT
    / "common/skills/react-rn-external-skill-source-coverage/references/source-manifest.json"
)
ALLOWED_DISPOSITIONS = {"distilled", "source_only"}
# A repository is `content_verified` only when every manifest SKILL.md for that
# provider was found byte-identical at the pinned commit. When upstream has
# already moved past the reviewed content, the original commit is not
# recoverable from a snapshot directory, so the honest record is `unpinned`
# rather than a guess at whatever HEAD happens to be today.
UNPINNED_COMMIT = "unknown"
ALLOWED_PROVENANCE = {"content_verified", "unpinned"}
HEX_DIGITS = set("0123456789abcdef")


def _load_manifest(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _source_paths(source_root: Path) -> dict[str, str]:
    return {
        path.relative_to(source_root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in ordered_paths(source_root, "SKILL.md", recursive=True)
    }


def _is_sha(value: str, length: int) -> bool:
    return len(value) == length and all(char in HEX_DIGITS for char in value)


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_react_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any], *,
                        native: bool = True) -> dict[str, Any]:
    if not native or not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _delegation_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "exec_native":
        delegate = (
            bool(payload["argv_is_none"])
            and not payload["remote_check"]
            and bool(payload["direct_entry"])
            and payload["backend"] in {"auto", "rust"}
            and bool(payload["bound_root_is_abs"])
            and payload.get("bound_root_resolved") == payload["script_root"]
            and bool(payload["native_executable"])
        )
        return {"delegate": delegate}
    if mode == "parse_remote_head":
        if int(payload["returncode"]) != 0 or not payload["stdout"].strip():
            return {"head": None}
        head = payload["stdout"].split()[0]
        return {"head": head if _is_sha(head, 40) else None}
    raise ValueError(f"unsupported delegation mode: {mode}")


def _delegation_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_react_policy(
        "react-rn-manifest-delegation-policy", {"mode": mode, **payload},
        _delegation_policy_python(mode, payload), native=native,
    )


def _provenance_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "repositories":
        failures: list[str] = []
        for provider, record in payload["repositories"].items():
            if not isinstance(record, dict):
                failures.append(f"repository {provider} must be an object with url, commit, and provenance")
                continue
            if not str(record.get("url", "")).startswith("https://"):
                failures.append(f"repository {provider} needs an https url")
            commit = str(record.get("commit", ""))
            provenance = str(record.get("provenance", ""))
            if provenance not in ALLOWED_PROVENANCE:
                failures.append(f"repository {provider} provenance must be content_verified or unpinned")
            elif provenance == "unpinned" and commit != UNPINNED_COMMIT:
                failures.append(f"repository {provider} is unpinned and must record commit {UNPINNED_COMMIT}")
            elif provenance == "content_verified" and not _is_sha(commit, 40):
                failures.append(f"repository {provider} must pin a full 40-character commit sha")
            if not str(record.get("verified_at", "")).strip():
                failures.append(f"repository {provider} needs a verified_at date")
        return {"valid": not failures, "failures": failures}
    if mode == "source_diff":
        expected, actual = payload["expected"], payload["actual"]
        missing = sorted(set(expected) - set(actual))
        unexpected = sorted(set(actual) - set(expected))
        changed = sorted(path for path in set(expected) & set(actual) if expected[path] != actual[path])
        failures = [
            *(f"missing source skill: {path}" for path in missing),
            *(f"unexpected source skill: {path}" for path in unexpected),
            *(f"source skill hash changed: {path}" for path in changed),
        ]
        return {"valid": not failures, "missing": missing, "unexpected": unexpected, "changed": changed, "failures": failures}
    raise ValueError(f"unsupported provenance mode: {mode}")


def _provenance_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_react_policy(
        "react-rn-manifest-provenance-policy", {"mode": mode, **payload},
        _provenance_policy_python(mode, payload), native=native,
    )


def _report_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "remote_outcome":
        failures: list[str] = []
        stdout_lines: list[str] = []
        for obs in sorted(payload["observations"], key=lambda row: row["provider"]):
            provider = obs["provider"]
            if not obs["is_object"]:
                failures.append(f"remote check skipped: {provider} has no repository record")
                continue
            commit, url, head = obs.get("commit") or "", obs.get("url") or "", obs.get("remote_head")
            if commit == UNPINNED_COMMIT:
                failures.append(
                    f"remote check cannot prove {provider}: no pinned commit, so a "
                    "drifted upstream is indistinguishable from a locally edited snapshot"
                )
            elif head is None:
                failures.append(f"remote check could not reach {provider} at {url}")
            elif head == commit:
                stdout_lines.append(f"CURRENT: {provider} remote HEAD still matches the pinned commit")
            else:
                stdout_lines.append(f"MOVED: {provider} remote HEAD is {head}; the snapshot stays proven at {commit}")
        return {"failures": failures, "stdout_lines": stdout_lines}
    if mode == "final_report":
        failures = list(payload["failures"])
        if failures:
            return {"status": "fail", "exit_code": 1, "stdout_lines": [f"FAIL: {f}" for f in failures]}
        total, inst = int(payload["total_skills"]), int(payload["installable_skills"])
        return {
            "status": "ok",
            "exit_code": 0,
            "stdout_lines": [
                f"OK: React/RN external skill manifest covers {total} SKILL.md files "
                f"({inst} installable, {total - inst} nested)"
            ],
        }
    raise ValueError(f"unsupported report mode: {mode}")


def _report_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_react_policy(
        "react-rn-manifest-report-policy", {"mode": mode, **payload},
        _report_policy_python(mode, payload), native=native,
    )


def _repository_failures(repositories: dict[str, object]) -> list[str]:
    """Every provider must carry a checkable provenance record."""
    return _provenance_policy("repositories", {"repositories": repositories}, native=False)["failures"]


def _inventory_failures(entries: list, snapshot: dict, repositories: dict) -> list[str]:
    failures: list[str] = []
    paths = []
    provider_counts = dict.fromkeys(repositories, 0)
    installable = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        paths.append(str(entry.get("path", "")))
        if entry.get("installable"):
            installable += 1
            provider = entry.get("provider")
            if isinstance(provider, str) and provider in provider_counts:
                provider_counts[provider] += 1
    if len(entries) != 41 or len(paths) != len(set(paths)):
        failures.append("manifest must contain 41 unique SKILL.md paths")
    if any(a > b for a, b in zip(paths, paths[1:])):
        failures.append("manifest SKILL.md paths must stay sorted")
    if installable != 32:
        failures.append("manifest must identify exactly 32 installable skills")
    if provider_counts != {
        "vercel": 4,
        "expo": 20,
        "callstack": 7,
        "software_mansion": 1,
    }:
        failures.append(
            "installable provider counts must remain Vercel 4, Expo 20, "
            "Callstack 7, Software Mansion 1"
        )
    expected_snapshot = {
        "installable_skills": 32,
        "nested_skills": 9,
        "skill_files": 41,
    }
    if any(snapshot.get(key) != value for key, value in expected_snapshot.items()):
        failures.append("snapshot counts must declare 32 installable, 9 nested, and 41 total")
    return _exact_react_policy("react-rn-manifest-inventory", {
        "total": len(entries), "paths": paths, "installable": installable,
        "provider_counts": provider_counts,
        "snapshot": [v if type(v) in (int, float) else None for v in map(snapshot.get, expected_snapshot)],
    }, {"failures": failures})["failures"]


def _entry_checks(entries):
    rows = [[str(e.get("path", "")), str(e.get("sha256", ""))]
            for e in entries if isinstance(e, dict)]
    expected = []
    for path, digest in rows:
        valid = path.endswith("/SKILL.md") and not Path(path).is_absolute() and ".." not in Path(path).parts
        expected.append([valid, _is_sha(digest, 64)])
    return _exact_react_policy("react-rn-entry-checks", {"rows": rows}, {"checks": expected})["checks"]


def _manifest_failures(payload: dict[str, object], repo_root: Path) -> list[str]:
    entries = payload.get("skills", [])
    snapshot = payload.get("snapshot", {})
    repositories = payload.get("repositories", {})
    if (
        payload.get("schema_version") != 1
        or not isinstance(entries, list)
        or not isinstance(snapshot, dict)
        or not isinstance(repositories, dict)
    ):
        return [
            "manifest must use schema_version 1 with snapshot, repositories, and skills"
        ]
    failures = _repository_failures(repositories)
    failures.extend(_inventory_failures(entries, snapshot, repositories))
    checks = iter(_entry_checks(entries))
    for entry in entries:
        if not isinstance(entry, dict):
            failures.append("every skill entry must be an object")
            continue
        path = str(entry.get("path", ""))
        valid_path, valid_digest = next(checks)
        if not valid_path:
            failures.append(f"invalid skill path: {path or '<empty>'}")
        if entry.get("disposition") not in ALLOWED_DISPOSITIONS:
            failures.append(f"invalid disposition for {path}")
        if entry.get("provider") not in repositories:
            failures.append(f"unknown provider for {path}")
        if not str(entry.get("surface", "")).strip():
            failures.append(f"missing surface for {path}")
        if not valid_digest:
            failures.append(f"invalid sha256 for {path}")
        owners = entry.get("owners", [])
        if not isinstance(owners, list) or not owners:
            failures.append(f"missing owners for {path}")
        else:
            for owner in owners:
                if not (repo_root / str(owner)).is_file():
                    failures.append(f"missing owner for {path}: {owner}")
    return failures


def _remote_head(url: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "ls-remote", url, "HEAD"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _delegation_policy(
        "parse_remote_head", {"returncode": result.returncode, "stdout": result.stdout}, native=False
    )["head"]


def _remote_failures(repositories: dict[str, object]) -> list[str]:
    """Compare each pinned commit with the provider's current remote HEAD."""
    observations: list[dict[str, Any]] = []
    for provider in sorted(repositories):
        record = repositories[provider]
        if not isinstance(record, dict):
            observations.append({
                "provider": provider, "is_object": False, "url": "", "commit": "", "remote_head": None,
            })
            continue
        url, commit = str(record.get("url", "")), str(record.get("commit", ""))
        head = None if commit == UNPINNED_COMMIT else _remote_head(url)
        observations.append({
            "provider": provider, "is_object": True, "url": url, "commit": commit, "remote_head": head,
        })
    outcome = _report_policy("remote_outcome", {"observations": observations}, native=False)
    for line in outcome["stdout_lines"]:
        print(line)
    return outcome["failures"]


def _exec_native_offline(argv: list[str]) -> None:
    """Delegate only to the installed launcher bound to this script's checkout."""
    state = Path.home() / ".moru"
    launcher = state / "bin/moru-hook"
    native = launcher.with_name("moru-hook-native")
    try:
        bound_root = Path((state / "moru-root").read_text().strip())
        resolved = str(bound_root.resolve()) if bound_root.is_absolute() else None
    except (OSError, RuntimeError, ValueError):
        return
    admitted = _delegation_policy("exec_native", {
        "backend": os.environ.get("MORU_LAUNCHER_BACKEND", "auto"),
        "argv_is_none": True,
        "remote_check": False,
        "direct_entry": True,
        "bound_root_is_abs": bound_root.is_absolute(),
        "bound_root_resolved": resolved,
        "script_root": str(ROOT),
        "native_executable": native.is_file() and os.access(native, os.X_OK),
    }, native=False)
    if not admitted["delegate"]:
        return
    try:
        os.execve(
            native,
            [str(native), str(launcher), "check-react-rn-skill-manifest", *argv],
            {**os.environ, "MORU_HOME": str(ROOT), "MORU_HOOK_SOFT_FAIL": "0"},
        )
    except (OSError, RuntimeError, ValueError):
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument(
        "--remote-check",
        action="store_true",
        help=(
            "compare each pinned commit with the provider's current remote HEAD; "
            "requires network access and is never run by the default offline check"
        ),
    )
    args = parser.parse_args(argv)
    if argv is None and not args.remote_check and _DIRECT_ENTRY:
        _exec_native_offline(sys.argv[1:])
    payload = _load_manifest(args.manifest.resolve())
    failures = _manifest_failures(payload, ROOT)
    if args.source_root:
        source_root = args.source_root.resolve()
        actual = _source_paths(source_root)
        expected = {
            str(entry["path"]): str(entry["sha256"])
            for entry in payload["skills"]
            if isinstance(entry, dict)
        }
        failures.extend(_provenance_policy("source_diff", {"expected": expected, "actual": actual}, native=False)["failures"])
    if args.remote_check:
        repositories = payload.get("repositories", {})
        if isinstance(repositories, dict):
            failures.extend(_remote_failures(repositories))
    entries = payload.get("skills", []) if isinstance(payload, dict) and isinstance(payload.get("skills"), list) else []
    installable = sum(bool(entry.get("installable")) for entry in entries if isinstance(entry, dict))
    summary = _report_policy("final_report", {
        "failures": failures, "total_skills": len(entries), "installable_skills": installable,
    }, native=False)
    for line in summary["stdout_lines"]:
        print(line)
    return summary["exit_code"]


# The legacy launcher uses runpy with __main__. Its frame has a caller,
# so a native decline reaching that launcher runs the reference once.
_DIRECT_ENTRY = __name__ == "__main__" and sys._getframe().f_back is None

if __name__ == "__main__":
    raise SystemExit(main())
