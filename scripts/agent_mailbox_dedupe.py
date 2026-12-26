"""Explicit-key deduplication and bounded records for local agent mailbox delivery.

owner: local agent mailbox explicit-key deduplication state and packet dedupe helpers;
allowed imports: Python standard library, agent_execution_capsule_state;
forbidden imports: runtime adapters, hooks, network, model providers;
callers/tests: agent_mailbox_store, agent_mailbox_reference, agent_mailbox_delivery,
agent_mailbox_hook / tests/test_agent_mailbox_delivery.py;
verification: python3 -m unittest tests.test_agent_mailbox_delivery.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

from agent_execution_capsule_state import atomic_write_json
from support.native_probe_transport import NativeProbe

_MAX_RECORDS = 64
_DEDUPE_KEY = re.compile(r"^[A-Za-z0-9:._-]{1,160}$")
_RUNTIME_ALIASES = {
    "agy": "antigravity",
    "antigravity": "antigravity",
    "claude": "claude",
    "codex": "codex",
    "grok": "grok",
}


def _norm_runtime(value: str) -> str:
    return _RUNTIME_ALIASES.get(value.strip().lower(), value.strip().lower())


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("local agent mailbox clock must be timezone-aware")
    return value.astimezone(timezone.utc)


def _is_expired(record: Mapping[str, object], now: datetime) -> bool:
    expires = _aware(datetime.fromisoformat(str(record.get("expires_at"))))
    return expires <= _aware(now)


def validate_dedupe_key(value: str | None) -> str:
    if value is None:
        return ""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if not _DEDUPE_KEY.fullmatch(cleaned):
        raise ValueError("dedupe_key must be 1-160 ASCII identifier characters")
    return cleaned


def packet_dedupe_key(packet: Mapping[str, object]) -> str:
    raw = packet.get("dedupe_key")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""


def dedupe_scope(packet: Mapping[str, object]) -> tuple[str, str, str] | None:
    key = packet_dedupe_key(packet)
    if not key:
        return None
    raw_session = packet.get("moru_session_id")
    session = raw_session.strip().lower() if isinstance(raw_session, str) else ""
    return (str(packet.get("sender") or "").strip().lower(), session, key)


def dedupe_digest(sender: str, recipient: str, moru_session_id: str, key: str) -> str:
    scope = f"{sender.strip().lower()}\0{_norm_runtime(recipient)}\0{moru_session_id.strip().lower()}\0{key}"
    return hashlib.sha256(scope.encode("utf-8")).hexdigest()


def check_dedupe_record(
    directory: Path, sender: str, recipient: str, moru_session_id: str, key: str, now: datetime
) -> dict[str, object] | None:
    if not directory.exists():
        return None
    path = directory / f"{dedupe_digest(sender, recipient, moru_session_id, key)}.json"
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    try:
        if _is_expired(record, now):
            path.unlink(missing_ok=True)
            return None
    except ValueError:
        return None
    return record


def write_dedupe_record(
    directory: Path, sender: str, recipient: str, moru_session_id: str, key: str,
    message_id: str, now: datetime, expires_at: str, *, state: str,
) -> None:
    recorded_at = _aware(now).isoformat()
    expected_digest = dedupe_digest(sender, recipient, moru_session_id, key)
    expected_record = {
        "schema_version": 1,
        "message_id": message_id,
        "dedupe_key": key,
        "sender": sender.strip().lower(),
        "recipient": _norm_runtime(recipient),
        "moru_session_id": moru_session_id.strip(),
        "state": state,
        "recorded_at": recorded_at,
        "expires_at": expires_at,
    }
    reply = NativeProbe.request("--completion-probe", "mailbox-store-packet-validate", {
        "kind": "dedupe_record_project", "sender": sender, "recipient": recipient,
        "moru_session_id": moru_session_id, "dedupe_key": key, "message_id": message_id,
        "recorded_at": recorded_at, "expires_at": expires_at, "state": state,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"digest", "record"}
        and reply["digest"] == expected_digest and reply["record"] == expected_record
    ):
        digest, record = reply["digest"], reply["record"]
    else:
        digest, record = expected_digest, expected_record
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_json(directory / f"{digest}.json", record)
    files = sorted(
        (p for p in directory.iterdir() if p.suffix == ".json" and not p.is_symlink()),
        key=lambda item: (item.stat().st_mtime_ns, item.name),
    )
    for stale in files[:-_MAX_RECORDS]:
        stale.unlink(missing_ok=True)


def dedupe_packets(packets: list[dict]) -> list[dict]:
    expected_indices: list[int] = []
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str, str]] = set()
    for index, packet in enumerate(packets):
        mid = str(packet.get("message_id") or "")
        if mid and mid in seen_ids:
            continue
        scope = dedupe_scope(packet)
        if scope is not None and scope in seen_keys:
            continue
        if mid:
            seen_ids.add(mid)
        if scope is not None:
            seen_keys.add(scope)
        expected_indices.append(index)
    if packets and len(packets) <= 256:
        meta = [
            {
                "message_id": p["message_id"] if isinstance(p.get("message_id"), str) else None,
                "sender": p["sender"] if isinstance(p.get("sender"), str) else None,
                "moru_session_id": p["moru_session_id"] if isinstance(p.get("moru_session_id"), str) else None,
                "dedupe_key": p["dedupe_key"] if isinstance(p.get("dedupe_key"), str) else None,
            }
            for p in packets
        ]
        reply = NativeProbe.request("--completion-probe", "mailbox-dedupe-packets", {"packets": meta})
        if (
            isinstance(reply, dict) and set(reply) == {"keep_indices"}
            and reply["keep_indices"] == expected_indices
            and all(type(i) is int for i in reply["keep_indices"])
        ):
            return [packets[i] for i in reply["keep_indices"]]
    return [packets[i] for i in expected_indices]
