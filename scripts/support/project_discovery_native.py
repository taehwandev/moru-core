"""Optional one-process native discovery; existing Python policy owns fallback.

Owner: discovery result adapter. Allowed: stdlib and project result types (lazy).
Forbidden: traversal/selection policy, caches, installs, state writes or effects.
Callers/tests: agent_project_discovery; test_native_project_discovery.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_discovery_policy(payload: dict, fallback: dict) -> dict:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "agent-entry-discovery-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _valid_candidate_dict(raw) -> bool:
    return (
        isinstance(raw, dict)
        and set(raw) == {"path", "confidence", "reasons", "instruction_files", "markers", "sources", "aliases"}
        and type(raw["path"]) is str
        and type(raw["confidence"]) is int
        and all(isinstance(raw[k], list) and all(type(x) is str for x in raw[k])
                for k in ("reasons", "instruction_files", "markers", "sources", "aliases"))
    )


def native_discovery(request, cwd, *, search_roots, registry_snapshot, max_depth,
                     include_default_search_roots, entry_runtime=None):
    backend = os.environ.get("MORU_LAUNCHER_BACKEND")
    declined = os.environ.get("MORU_DISCOVERY_NATIVE_DECLINED")
    entry = Path.home() / ".moru/bin/moru-hook"
    binary = entry.with_name("moru-hook-native")
    binary_exists = binary.is_file()
    eligible = backend != "python" and declined != "1" and binary_exists
    tail: list[str] = []
    if eligible:
        tail = ["project-discover", "--native-probe", "--registry-stdin",
                "--request", request, "--cwd", str(cwd),
                "--max-depth", str(max_depth), "--format", "json"]
        for root in search_roots:
            tail += ["--search-root", str(root)]
        if include_default_search_roots:
            tail += ["--include-default-search-roots"]
        if entry_runtime is not None:
            tail += ["--entry-runtime", entry_runtime]
    plan = _exact_discovery_policy({
        "mode": "plan_native_discovery_args", "launcher_backend": backend,
        "native_declined": declined, "binary_exists": binary_exists,
        "request": request, "cwd": str(cwd), "max_depth": int(max_depth),
        "search_roots": [str(r) for r in search_roots],
        "include_default_search_roots": bool(include_default_search_roots),
        "entry_runtime": entry_runtime,
    }, {"eligible": eligible, "argv_tail": tail})
    if not plan["eligible"]:
        return None
    args = [str(binary), str(entry), *plan["argv_tail"]]
    try:
        done = subprocess.run(args, input=json.dumps(registry_snapshot).encode(),
                              env={**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[2])},
                              capture_output=True, timeout=10)
        if done.returncode not in (0, 2, 3) or done.stderr:
            return None
        value = json.loads(done.stdout)
        if not isinstance(value, dict):
            return None
        raw_snapshot = dict(value)
        projection = None
        valid_ref = True
        if entry_runtime is not None:
            projection = value.pop("entry", None)
            if (not isinstance(projection, dict)
                    or set(projection) != {"moru", "runtime_launch"}
                    or not isinstance(projection["moru"], dict)
                    or (not isinstance(projection["runtime_launch"], dict)
                        if value.get("status") == "selected"
                        else projection["runtime_launch"] is not None)):
                valid_ref = False
        if (valid_ref and (
            set(value) != {"status", "candidates", "selected_project"}
            or {"selected": 0, "ambiguous": 2, "not_found": 3}.get(value["status"]) != done.returncode
            or not isinstance(value["candidates"], list)
            or not all(_valid_candidate_dict(raw) for raw in value["candidates"])
            or (not _valid_candidate_dict(value["selected_project"])
                if value["status"] == "selected"
                else value["selected_project"] is not None)
        )):
            valid_ref = False
        verdict = _exact_discovery_policy({
            "mode": "validate_native_discovery_reply", "returncode": done.returncode,
            "has_stderr": bool(done.stderr), "entry_runtime_requested": entry_runtime is not None,
            "payload": raw_snapshot,
        }, {"valid": valid_ref})
        if not verdict["valid"]:
            return None
        from agent_project_types import DiscoveryResult, ProjectCandidate
        def candidate(raw):
            return ProjectCandidate(path=Path(raw["path"]), confidence=raw["confidence"],
                reasons=raw["reasons"], instruction_files=raw["instruction_files"],
                markers=raw["markers"], sources=raw["sources"], aliases=raw["aliases"])
        result = DiscoveryResult(status=value["status"],
            candidates=[candidate(raw) for raw in value["candidates"]],
            selected=candidate(value["selected_project"]) if value["selected_project"] else None)
        return (result, projection) if entry_runtime is not None else result
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        return None
