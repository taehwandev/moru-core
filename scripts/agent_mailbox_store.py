"""Atomic, project/run-bound storage for local cross-runtime handoffs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from contextlib import contextmanager
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_execution_capsule_state import atomic_write_json, is_sha256
from agent_mailbox_dedupe import (
    check_dedupe_record,
    validate_dedupe_key,
    write_dedupe_record,
)
from agent_state_lock import state_lock
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


_MAX_BODY_BYTES = 32 * 1024
_MAX_ACKS = 64
_MAX_PENDING = 32
_MAX_REJECTED = 16
_MAX_SCAN_FILES = 128
_MAX_SCAN_RUNS = 64
_MAX_TTL_SECONDS = 7 * 24 * 60 * 60
_RUN_ID = re.compile(r"^[0-9a-f]{32}$")
_MESSAGE_ID = re.compile(r"^[0-9a-f]{32}$")
_MORU_SESSION_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_KINDS = frozenset({"opinion", "review", "task", "result"})
_PACKET_FIELDS = {
    "schema_version", "message_id", "project_fingerprint", "source_run_id",
    "evidence_fingerprint", "sender", "recipient", "kind", "body",
    "created_at", "expires_at",
}
_OPTIONAL_PACKET_FIELDS = {"moru_session_id", "dedupe_key"}
_RUNTIME_ALIASES = {
    "agy": "antigravity",
    "antigravity": "antigravity",
    "claude": "claude",
    "codex": "codex",
    "grok": "grok",
}


class MailboxStore:
    """Own bounded pending messages and body-free acknowledgement receipts."""

    def __init__(
        self,
        project: Path,
        *,
        evidence_path: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.project = project.expanduser().resolve()
        self.evidence_path = evidence_path.expanduser().resolve() if evidence_path else None
        self.root = project_state_dir_target(self.project) / "agent-mailbox"
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def enqueue(
        self, *, sender: str, recipient: str, kind: str, body: str, ttl_seconds: int,
        moru_session_id: str | None = None, dedupe_key: str | None = None,
    ) -> dict[str, object]:
        return _enqueue_run_packet(
            self, sender=sender, recipient=recipient, kind=kind, body=body,
            ttl_seconds=ttl_seconds, moru_session_id=moru_session_id, dedupe_key=dedupe_key,
        )

    def consume(self, recipient: str, *, limit: int = 8,
                skip: Callable[[dict[str, object]], bool] | None = None) -> list[dict[str, object]]:
        recipient = _runtime(recipient)
        if limit < 1 or limit > 8:
            raise ValueError("mailbox receive limit must be between 1 and 8")
        if not self.root.exists():
            return []
        _require_local_path(self.project, self.root)
        consumed: list[dict[str, object]] = []
        with _preserve_delivery(consumed), state_lock(self.lock_path):
            # Validate every selected packet before acknowledging any, so an
            # unreadable packet can never discard messages already deleted.
            ready = [entry for entry in self.pending(recipient)
                     if skip is None or not skip(entry[2])][:limit]
            for path, receipt, packet in ready:
                self.commit(path, receipt, packet, committed=consumed)
        return consumed

    @property
    def lock_path(self) -> Path:
        return self.root / ".mailbox"

    def lease_dir(self, recipient: str) -> Path:
        directory = self.root / "leases" / _runtime(recipient)
        _require_local_path(self.project, directory)
        return directory

    def dedupe_dir(self, recipient: str) -> Path:
        directory = self.root / "dedupe" / _runtime(recipient)
        _require_local_path(self.project, directory)
        return directory

    def pending(self, recipient: str) -> list[tuple[Path, Path, dict[str, object]]]:
        """Deliverable packets, oldest first; the caller holds `lock_path`."""
        return _deliverable(self.project, self.root, recipient, self._clock())

    def commit(self, path: Path, receipt: Path, packet: dict[str, object], *,
               committed: list[dict[str, object]] | None = None) -> None:
        """Record delivery and remove the packet; the caller holds `lock_path`."""
        _commit(path, receipt, packet, self._clock(), committed)

    def status(self, recipient: str) -> dict[str, int | str]:
        recipient = _runtime(recipient)
        if not self.root.exists():
            return {"runtime": recipient, "pending": 0, "expired": 0, "acked": 0, "rejected": 0}
        _require_local_path(self.project, self.root)
        pending = expired = rejected = 0
        for path, run_id in _pending_paths(self.project, self.root, recipient):
            try:
                packet = _read_packet(path, self.project, run_id, recipient)
            except ValueError:
                rejected += 1
                continue
            expired += int(_expired(packet, self._clock()))
            pending += int(not _expired(packet, self._clock()))
        return {
            "runtime": recipient,
            "pending": pending,
            "expired": expired,
            "acked": len(_ack_paths(self.project, self.root, recipient)),
            "rejected": rejected,
        }


def _build_packet_with_native(
    *, schema_version: int, sender: str, recipient: str, kind: str, body: str, ttl_seconds: int,
    moru_session_id: str | None, dedupe_key: str | None, message_id: str,
    created_at: str, expires_at: str, binding: dict[str, str], expected: dict[str, object],
) -> dict[str, object]:
    if type(ttl_seconds) is int and len(body.encode("utf-8")) <= _MAX_BODY_BYTES:
        reply = NativeProbe.request("--completion-probe", "mailbox-packet-build", {
            "schema_version": schema_version, "sender": sender, "recipient": recipient,
            "kind": kind, "body": body, "ttl_seconds": ttl_seconds,
            "moru_session_id": moru_session_id, "dedupe_key": dedupe_key,
            "message_id": message_id, "created_at": created_at, "expires_at": expires_at,
            "binding": binding,
        })
        if (
            isinstance(reply, dict) and set(reply) == {"ok", "error", "packet"}
            and reply["ok"] is True and reply["error"] == "" and reply["packet"] == expected
        ):
            return reply["packet"]
    return expected


def _enqueue_run_packet(
    store: MailboxStore, *, sender: str, recipient: str, kind: str, body: str,
    ttl_seconds: int, moru_session_id: str | None, dedupe_key: str | None,
) -> dict[str, object]:
    raw_sender, raw_recipient = sender, recipient
    sender, recipient = _sender(sender), _runtime(recipient)
    target_session = _moru_session_id(moru_session_id)
    key = validate_dedupe_key(dedupe_key)
    _validate_content(kind, body, ttl_seconds)
    run_id, evidence_fingerprint = _source_binding(store.project, store.evidence_path)
    now = _aware(store._clock())
    message_id = uuid.uuid4().hex
    created_at, expires_at = now.isoformat(), (now + timedelta(seconds=ttl_seconds)).isoformat()
    proj_fp = _project_fingerprint(store.project)
    expected: dict[str, object] = {
        "schema_version": 1, "message_id": message_id,
        "project_fingerprint": proj_fp,
        "source_run_id": run_id, "evidence_fingerprint": evidence_fingerprint,
        "sender": sender, "recipient": recipient, "kind": kind, "body": body.strip(),
        "created_at": created_at, "expires_at": expires_at,
    }
    if target_session:
        expected["moru_session_id"] = target_session
    if key:
        expected["dedupe_key"] = key
    packet = _build_packet_with_native(
        schema_version=1, sender=raw_sender, recipient=raw_recipient, kind=kind, body=body,
        ttl_seconds=ttl_seconds, moru_session_id=moru_session_id, dedupe_key=dedupe_key,
        message_id=message_id, created_at=created_at, expires_at=expires_at,
        binding={"project_fingerprint": proj_fp, "source_run_id": run_id, "evidence_fingerprint": evidence_fingerprint},
        expected=expected,
    )
    _require_local_path(store.project, store.root)
    inbox = store.root / "runs" / run_id / "inbox" / recipient
    inbox.mkdir(parents=True, exist_ok=True)
    _require_local_path(store.project, inbox)
    with state_lock(store.root / ".mailbox"):
        if key:
            existing = check_dedupe_record(store.dedupe_dir(recipient), sender, recipient, target_session, key, now)
            if existing is not None:
                return {**packet, "message_id": str(existing["message_id"]), "deduplicated": True}
        if len(_json_files(inbox)) >= _MAX_PENDING:
            raise RuntimeError(f"local agent mailbox pending limit is {_MAX_PENDING}")
        atomic_write_json(inbox / f"{packet['message_id']}.json", packet)
        if key:
            write_dedupe_record(
                store.dedupe_dir(recipient), sender, recipient, target_session, key,
                str(packet["message_id"]), now, str(packet["expires_at"]), state="queued",
            )
    return packet


def _deliverable(
    project: Path, root: Path, recipient: str, now: datetime
) -> list[tuple[Path, Path, dict[str, object]]]:
    """Valid, unexpired, unreceipted packets; quarantine and prune the rest."""
    if not root.exists():
        return []
    ready: list[tuple[Path, Path, dict[str, object]]] = []
    for path, run_id in _pending_paths(project, root, recipient):
        try:
            packet = _read_packet(path, project, run_id, recipient)
        except ValueError:
            quarantine_packet(project, path, root / "runs" / run_id / "rejected" / recipient)
            continue
        if _expired(packet, now):
            path.unlink()
            continue
        receipt = _receipt_path(root, run_id, recipient, str(packet["message_id"]))
        _require_local_path(project, receipt.parent)
        if receipt.exists():
            path.unlink()
            continue
        ready.append((path, receipt, packet))
    return ready


def _commit(path: Path, receipt: Path, packet: dict[str, object], now: datetime,
            committed: list[dict[str, object]] | None) -> None:
    """The receipt commits delivery, so the packet joins `committed` before any
    cleanup that could still fail."""
    atomic_write_json(receipt, _acknowledgement(packet, now))
    if committed is not None:
        committed.append(packet)
    path.unlink(missing_ok=True)
    for stale_receipt in _json_files(receipt.parent)[:-_MAX_ACKS]:
        stale_receipt.unlink()


@contextmanager
def _preserve_delivery(packets: list[dict[str, object]]):
    """Return committed deliveries on a later storage failure; never hide it."""
    try:
        yield
    except (OSError, ValueError, RuntimeError) as error:
        if not packets:
            raise
        print(f"Warning: mailbox partial delivery ({type(error).__name__}); "
              "already acknowledged messages returned; remaining messages need retry.", file=sys.stderr)


def _source_binding(project: Path, evidence_path: Path | None) -> tuple[str, str]:
    if evidence_path is None or not evidence_path.is_file():
        raise ValueError("preflight evidence does not exist")
    try:
        relative = evidence_path.relative_to(project_state_dir_target(project) / "runs")
    except ValueError as error:
        raise ValueError("preflight evidence must stay under this project's state runs root") from error
    if len(relative.parts) != 2 or not _RUN_ID.fullmatch(relative.parts[0]):
        raise ValueError("preflight evidence must belong to one opaque Moru run")
    fingerprint = hashlib.sha256(relative.as_posix().encode("utf-8")).hexdigest()
    return relative.parts[0], fingerprint


def _validate_content(kind: str, body: str, ttl_seconds: int) -> None:
    if kind not in _KINDS:
        raise ValueError("mailbox kind must be opinion, review, task, or result")
    if not body.strip():
        raise ValueError("mailbox body must be provided on stdin")
    if len(body.encode("utf-8")) > _MAX_BODY_BYTES:
        raise ValueError(f"mailbox body exceeds the {_MAX_BODY_BYTES}-byte limit")
    if ttl_seconds < 1 or ttl_seconds > _MAX_TTL_SECONDS:
        raise ValueError(f"mailbox TTL must be between 1 and {_MAX_TTL_SECONDS} seconds")


def _pending_paths(project: Path, root: Path, recipient: str) -> list[tuple[Path, str]]:
    selected: list[tuple[Path, str]] = []
    for run_dir in _run_directories(project, root):
        inbox = run_dir / "inbox" / recipient
        if not inbox.exists():
            continue
        _require_local_path(project, inbox)
        selected.extend((path, run_dir.name) for path in _json_files(inbox))
        if len(selected) > _MAX_SCAN_FILES:
            raise RuntimeError(f"local agent mailbox scan limit is {_MAX_SCAN_FILES}")
    return sorted(selected, key=lambda item: item[0].name)


def _ack_paths(project: Path, root: Path, recipient: str) -> list[Path]:
    paths: list[Path] = []
    for run_dir in _run_directories(project, root):
        acked = run_dir / "acked" / recipient
        if acked.exists():
            _require_local_path(project, acked)
            paths.extend(_json_files(acked))
            if len(paths) > _MAX_SCAN_FILES:
                raise RuntimeError(f"local agent mailbox acknowledgement scan limit is {_MAX_SCAN_FILES}")
    return paths


def _run_directories(project: Path, root: Path) -> list[Path]:
    runs = root / "runs"
    if not runs.exists():
        return []
    _require_local_path(project, runs)
    selected = ordered_paths(runs)
    if len(selected) > _MAX_SCAN_RUNS:
        raise RuntimeError(f"local agent mailbox run scan limit is {_MAX_SCAN_RUNS}")
    for run_dir in selected:
        _require_local_path(project, run_dir)
        if not run_dir.is_dir() or not _RUN_ID.fullmatch(run_dir.name):
            raise ValueError("local agent mailbox contains an invalid Moru run directory")
    return selected


def _read_packet(path: Path, project: Path, run_id: str, recipient: str) -> dict[str, object]:
    _require_local_path(project, path)
    if path.stat().st_size > _MAX_BODY_BYTES + 4096:
        raise ValueError("local agent mailbox packet exceeds its size limit")
    try:
        packet = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("local agent mailbox packet is malformed") from error
    _validate_packet(packet, project, run_id, recipient, path.stem)
    return packet


def _native_store_validate(payload: dict[str, object]) -> dict[str, object] | None:
    reply = NativeProbe.request("--completion-probe", "mailbox-store-packet-validate", payload)
    return reply if isinstance(reply, dict) else None


def _project_acknowledgement(
    schema_version: int, packet_meta: dict[str, object], consumed_at: str, expected: dict[str, object],
) -> dict[str, object]:
    reply = _native_store_validate({"kind": "acknowledgement_project", "schema_version": schema_version,
                                    "packet": packet_meta, "consumed_at": consumed_at})
    return reply["receipt"] if (reply is not None and set(reply) == {"receipt"} and reply["receipt"] == expected) else expected


def _validate_packet(packet: object, project: Path, run_id: str, recipient: str, message_id: str) -> None:
    expected_pfp, local_error, lifetime = _project_fingerprint(project), "", 1.0
    try:
        if (not isinstance(packet, dict)
                or not (_PACKET_FIELDS <= set(packet) <= (_PACKET_FIELDS | _OPTIONAL_PACKET_FIELDS))
                or packet.get("schema_version") != 1):
            raise ValueError("local agent mailbox packet uses an unsupported schema")
        if packet.get("project_fingerprint") != expected_pfp:
            raise ValueError("local agent mailbox packet belongs to a different project")
        if packet.get("source_run_id") != run_id:
            raise ValueError("local agent mailbox packet belongs to a different Moru run")
        if packet.get("message_id") != message_id or not _MESSAGE_ID.fullmatch(message_id):
            raise ValueError("local agent mailbox packet has an invalid message id")
        if packet.get("recipient") != recipient or _sender(str(packet.get("sender") or "")) == "":
            raise ValueError("local agent mailbox packet has an invalid runtime binding")
        if "moru_session_id" in packet and (not isinstance(packet.get("moru_session_id"), str)
                                            or not _moru_session_id(packet["moru_session_id"])):
            raise ValueError("local agent mailbox packet has an invalid moru_session_id")
        if "dedupe_key" in packet and (not isinstance(packet.get("dedupe_key"), str)
                                       or not validate_dedupe_key(packet["dedupe_key"])):
            raise ValueError("local agent mailbox packet has an invalid dedupe_key")
        if not is_sha256(packet.get("evidence_fingerprint")):
            raise ValueError("local agent mailbox packet has an invalid evidence binding")
        _validate_content(str(packet.get("kind") or ""), str(packet.get("body") or ""), 1)
        lifetime = (_parse_time(packet.get("expires_at")) - _parse_time(packet.get("created_at"))).total_seconds()
        if lifetime <= 0 or lifetime > _MAX_TTL_SECONDS:
            raise ValueError("local agent mailbox packet has an invalid TTL")
    except ValueError as error:
        local_error = str(error)
    expected = {"ok": not local_error, "error": local_error}
    body_ok = not isinstance(packet, dict) or len(str(packet.get("body") or "").encode("utf-8")) <= _MAX_BODY_BYTES + 4096
    reply = _native_store_validate({
        "kind": "validate_v1_packet", "packet": packet, "expected_project_fingerprint": expected_pfp,
        "expected_run_id": run_id, "expected_recipient": recipient,
        "expected_message_id": message_id, "lifetime_seconds": float(lifetime),
    }) if body_ok and local_error != "local agent mailbox packet has an invalid timestamp" else None
    verdict = reply if (reply == expected) else expected
    if not verdict["ok"]:
        raise ValueError(str(verdict["error"]))


def _require_local_path(project: Path, path: Path) -> None:
    try:
        relative = path.relative_to(project)
    except ValueError as error:
        raise OSError("local agent mailbox escaped the selected project") from error
    current = project
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise OSError("local agent mailbox must not use symbolic links")
    if path.exists():
        try:
            path.resolve().relative_to(project)
        except ValueError as error:
            raise OSError("local agent mailbox escaped the selected project") from error


def _json_files(directory: Path) -> list[Path]:
    paths = [path for path in ordered_paths(directory) if path.suffix == ".json"]
    if len(paths) > _MAX_SCAN_FILES:
        raise RuntimeError(f"local agent mailbox file scan limit is {_MAX_SCAN_FILES}")
    if any(path.is_symlink() for path in paths):
        raise OSError("local agent mailbox must not use symbolic links")
    return paths


def quarantine_packet(base: Path, path: Path, rejected: Path) -> None:
    """Move an unreadable packet aside so it neither blocks nor gets delivered.

    Only the newest few rejected packets are kept for diagnosis.
    """
    _require_local_path(base, rejected)
    rejected.mkdir(parents=True, exist_ok=True)
    os.replace(path, rejected / path.name)
    kept = sorted(_json_files(rejected), key=lambda item: (item.stat().st_mtime_ns, item.name))
    for stale in kept[:-_MAX_REJECTED]:
        stale.unlink()


def _receipt_path(root: Path, run_id: str, recipient: str, message_id: str) -> Path:
    return root / "runs" / run_id / "acked" / recipient / f"{message_id}.json"


def _acknowledgement(packet: Mapping[str, object], now: datetime) -> dict[str, object]:
    consumed_at = _aware(now).isoformat()
    meta = {k: packet[k] for k in ("message_id", "project_fingerprint", "source_run_id", "recipient")}
    return _project_acknowledgement(1, meta, consumed_at, {"schema_version": 1, **meta, "consumed_at": consumed_at})


def _expired(packet: Mapping[str, object], now: datetime) -> bool:
    return _parse_time(packet.get("expires_at")) <= _aware(now)


def _parse_time(value: object) -> datetime:
    try:
        return _aware(datetime.fromisoformat(str(value)))
    except ValueError as error:
        raise ValueError("local agent mailbox packet has an invalid timestamp") from error


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("local agent mailbox clock must be timezone-aware")
    return value.astimezone(timezone.utc)


def _runtime(value: str) -> str:
    selected = _RUNTIME_ALIASES.get(value.strip().lower())
    if not selected:
        raise ValueError("runtime must be agy, antigravity, claude, codex, or grok")
    return selected


def _sender(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned == "hq":
        return "hq"
    return _runtime(value)


def _moru_session_id(value: str | None) -> str:
    if value is None:
        return ""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if not _MORU_SESSION_ID.fullmatch(cleaned):
        raise ValueError("moru_session_id must be 1-128 ASCII identifier characters")
    return cleaned


def _project_fingerprint(project: Path) -> str:
    return hashlib.sha256(str(project).encode("utf-8")).hexdigest()
