"""Fail-closed guards for Moru-owned continuation outbound boundaries."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any


CONTINUATION_STORAGE_CLASS = "project_local_never_sync"
OUTBOUND_BOUNDARIES = frozenset(
    {
        "artifact",
        "diagnostic",
        "execution_capsule",
        "export",
        "global_lesson",
        "ipc",
        "publish",
        "sync",
        "telemetry",
    }
)
_CONTINUATION_PATH = re.compile(
    r"(?:^|/)\.moru/runs/[0-9a-f]{32}/continuation\.json(?:$|[?#])"
)


class _ContinuationOutboundError(ValueError):
    """Raised without echoing content rejected at an outbound boundary."""


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _collect_strings(value: Any) -> list[str]:
    strings: list[str] = []
    visited: set[int] = set()

    def walk(candidate: Any) -> None:
        if isinstance(candidate, Path):
            strings.append(candidate.as_posix())
            return
        if isinstance(candidate, str):
            strings.append(candidate)
            return
        if isinstance(candidate, (bytes, bytearray, memoryview)):
            return
        if isinstance(candidate, Mapping):
            identity = id(candidate)
            if identity in visited:
                return
            visited.add(identity)
            for key, item in candidate.items():
                walk(key)
                walk(item)
            return
        if isinstance(candidate, (list, tuple, set, frozenset)):
            identity = id(candidate)
            if identity in visited:
                return
            visited.add(identity)
            for item in candidate:
                walk(item)

    walk(value)
    return strings


def _exact_outbound_policy(boundary: str, strings: list[str], fallback: dict[str, Any]) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "capsule-outbound-policy", {
        "mode": "evaluate_strings", "boundary": boundary, "strings": strings,
    })
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _continuation_outbound_failures(value: Any) -> list[str]:
    """Return stable rule ids when a value identifies continuation content."""

    failures: set[str] = set()
    for candidate in _collect_strings(value):
        if candidate == CONTINUATION_STORAGE_CLASS:
            failures.add("continuation_schema_marker")
        if _CONTINUATION_PATH.search(candidate.replace("\\", "/")):
            failures.add("continuation_packet_path")
    return sorted(failures)


def assert_no_continuation_outbound(value: Any, *, boundary: str) -> None:
    """Reject continuation markers and canonical packet paths before output."""

    strings = _collect_strings(value)
    if boundary not in OUTBOUND_BOUNDARIES:
        fallback: dict[str, Any] = {
            "allowed": False,
            "error_kind": "unknown_boundary",
            "failures": [],
            "message": "unknown continuation outbound boundary",
        }
    else:
        failures = _continuation_outbound_failures(strings)
        if failures:
            rules = ",".join(failures)
            fallback = {
                "allowed": False,
                "error_kind": "denied",
                "failures": failures,
                "message": f"continuation outbound denied at {boundary}: {rules}",
            }
        else:
            fallback = {"allowed": True, "error_kind": "ok", "failures": [], "message": None}
    verdict = _exact_outbound_policy(boundary, strings, fallback)
    if verdict["error_kind"] == "unknown_boundary":
        raise ValueError(verdict["message"])
    if not verdict["allowed"]:
        raise _ContinuationOutboundError(verdict["message"])
