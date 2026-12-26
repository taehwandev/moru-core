"""Repository-shared reference messages, independent of execution evidence."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_execution_capsule_state import atomic_write_json
from agent_mailbox_dedupe import (
    check_dedupe_record,
    validate_dedupe_key,
    write_dedupe_record,
)
from agent_mailbox_store import (
    _MAX_ACKS, _MAX_BODY_BYTES, _MAX_PENDING, _MAX_TTL_SECONDS, _MESSAGE_ID,
    _OPTIONAL_PACKET_FIELDS, _aware, _build_packet_with_native, _expired, _json_files,
    _moru_session_id, _native_store_validate, _parse_time, _project_acknowledgement,
    _require_local_path, _runtime, _sender, _validate_content, quarantine_packet, _preserve_delivery,
)
from agent_project_memory import repository_key
from agent_state_lock import state_lock
from support.global_state import global_state_dir, user_store_write_error


class ReferenceMailboxStore:
    """Own bounded local reference exchange; packets never attest execution."""

    def __init__(self, project: Path, *, clock=None) -> None:
        if not project.is_dir():
            raise ValueError("mailbox project directory does not exist")
        self.repository_id = repository_key(project)
        state_home = global_state_dir().expanduser().absolute()
        self.state_home = state_home.parent.resolve() / state_home.name
        self.root = self.state_home / "agent-mailbox" / self.repository_id
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _check_path(self, path: Path) -> None:
        if self.state_home.is_symlink():
            raise OSError("local agent mailbox must not use symbolic links")
        _require_local_path(self.state_home, path)

    def _writable(self) -> None:
        error = user_store_write_error()
        if error:
            raise RuntimeError(error)
        self._check_path(self.root)

    def enqueue(self, *, sender: str, recipient: str, kind: str, body: str,
                ttl_seconds: int, moru_session_id: str | None = None,
                dedupe_key: str | None = None) -> dict[str, object]:
        return _enqueue_reference(
            self, sender=sender, recipient=recipient, kind=kind, body=body,
            ttl_seconds=ttl_seconds, moru_session_id=moru_session_id, dedupe_key=dedupe_key,
        )

    def consume(self, recipient: str, *, limit: int = 8, skip=None) -> list[dict[str, object]]:
        recipient = _runtime(recipient)
        if limit < 1 or limit > 8:
            raise ValueError("mailbox receive limit must be between 1 and 8")
        self._check_path(self.root)
        if not self.root.exists():
            return []
        self._writable()
        consumed = []
        with _preserve_delivery(consumed), state_lock(self.lock_path):
            # Validate the whole selection before acknowledging any packet, so
            # an unreadable packet can never discard already-deleted messages.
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
        self._check_path(directory)
        return directory

    def dedupe_dir(self, recipient: str) -> Path:
        directory = self.root / "dedupe" / _runtime(recipient)
        self._check_path(directory)
        return directory

    def pending(self, recipient: str) -> list[tuple[Path, Path, dict[str, object]]]:
        """Deliverable packets, oldest first; the caller holds `lock_path`."""
        return _deliverable(self, recipient)

    def commit(self, path: Path, receipt: Path, packet: dict[str, object], *, committed=None) -> None:
        """Record delivery and remove the packet; the caller holds `lock_path`."""
        _commit(self, path, receipt, packet, committed)

    def status(self, recipient: str) -> dict[str, int | str]:
        recipient = _runtime(recipient)
        self._check_path(self.root)
        packets, rejected = [], 0
        for path in self._paths("inbox", recipient):
            try:
                packets.append(self._read(path, recipient))
            except ValueError:
                rejected += 1
        expired = sum(_expired(packet, self._clock()) for packet in packets)
        return {"runtime": recipient, "pending": len(packets) - expired,
                "expired": expired, "acked": len(self._paths("acked", recipient)),
                "rejected": rejected}

    def _readable(self, path: Path, recipient: str) -> dict[str, object] | None:
        """Return a valid packet, or quarantine an unreadable one and return None."""
        try:
            return self._read(path, recipient)
        except ValueError:
            quarantine_packet(self.state_home, path, self.root / "rejected" / recipient)
            return None

    def _paths(self, category: str, recipient: str) -> list[Path]:
        directory = self.root / category / recipient
        self._check_path(directory)
        return _json_files(directory) if directory.exists() else []

    def _read(self, path: Path, recipient: str) -> dict[str, object]:
        self._check_path(path)
        return _read_reference_packet(path, self.repository_id, recipient)


def _enqueue_reference(
    store: ReferenceMailboxStore, *, sender: str, recipient: str, kind: str, body: str,
    ttl_seconds: int, moru_session_id: str | None, dedupe_key: str | None,
) -> dict[str, object]:
    sender, recipient = _sender(sender), _runtime(recipient)
    target_session = _moru_session_id(moru_session_id)
    key = validate_dedupe_key(dedupe_key)
    _validate_content(kind, body, ttl_seconds)
    store._writable()
    now = _aware(store._clock())
    packet = _reference_packet(
        store.repository_id, sender, recipient, kind, body, now, ttl_seconds, target_session, key
    )
    inbox = store.root / "inbox" / recipient
    store._check_path(inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    with state_lock(store.root / ".mailbox"):
        if key:
            existing = check_dedupe_record(store.dedupe_dir(recipient), sender, recipient, target_session, key, now)
            if existing is not None:
                return {**packet, "message_id": str(existing["message_id"]), "deduplicated": True}
        for path in _json_files(inbox):
            pending = store._readable(path, recipient)
            if pending is not None and _expired(pending, now):
                path.unlink()
        if len(_json_files(inbox)) >= _MAX_PENDING:
            raise RuntimeError(f"local agent mailbox pending limit is {_MAX_PENDING}")
        atomic_write_json(inbox / f"{packet['message_id']}.json", packet)
        if key:
            write_dedupe_record(
                store.dedupe_dir(recipient), sender, recipient, target_session, key,
                str(packet["message_id"]), now, str(packet["expires_at"]), state="queued",
            )
    return packet


def _reference_packet(
    repository_id: str, sender: str, recipient: str, kind: str, body: str,
    now: datetime, ttl_seconds: int, target_session: str, dedupe_key: str = "",
) -> dict[str, object]:
    message_id = uuid.uuid4().hex
    created_at, expires_at = now.isoformat(), (now + timedelta(seconds=ttl_seconds)).isoformat()
    expected: dict[str, object] = {
        "schema_version": 2, "message_id": message_id,
        "repository_id": repository_id,
        "sender": sender, "recipient": recipient, "kind": kind,
        "body": body.strip(), "created_at": created_at,
        "expires_at": expires_at,
    }
    if target_session:
        expected["moru_session_id"] = target_session
    if dedupe_key:
        expected["dedupe_key"] = dedupe_key
    return _build_packet_with_native(
        schema_version=2, sender=sender, recipient=recipient, kind=kind, body=body,
        ttl_seconds=ttl_seconds, moru_session_id=target_session or None,
        dedupe_key=dedupe_key or None, message_id=message_id,
        created_at=created_at, expires_at=expires_at,
        binding={"repository_id": repository_id}, expected=expected,
    )


def _deliverable(store: ReferenceMailboxStore, recipient: str) -> list[tuple[Path, Path, dict[str, object]]]:
    """Valid, unexpired, unreceipted packets; quarantine and prune the rest."""
    store._check_path(store.root)
    if not store.root.exists():
        return []
    store._writable()
    ready = []
    for path in store._paths("inbox", recipient):
        packet = store._readable(path, recipient)
        if packet is None:
            continue
        receipt = store.root / "acked" / recipient / path.name
        store._check_path(receipt)
        if _expired(packet, store._clock()) or receipt.exists():
            path.unlink()
            continue
        ready.append((path, receipt, packet))
    return ready


def _commit(store: ReferenceMailboxStore, path: Path, receipt: Path,
            packet: dict[str, object], committed: list | None) -> None:
    """The receipt commits delivery, so the packet joins `committed` before any
    cleanup that could still fail."""
    recipient = str(packet["recipient"])
    consumed_at = _aware(store._clock()).isoformat()
    expected = {
        "schema_version": 2, "message_id": packet["message_id"],
        "repository_id": store.repository_id, "recipient": recipient,
        "consumed_at": consumed_at,
    }
    meta = {"message_id": packet["message_id"], "repository_id": store.repository_id, "recipient": recipient}
    atomic_write_json(receipt, _project_acknowledgement(2, meta, consumed_at, expected))
    if committed is not None:
        committed.append(packet)
    path.unlink(missing_ok=True)
    for stale in store._paths("acked", recipient)[:-_MAX_ACKS]:
        stale.unlink()


def _read_reference_packet(path: Path, repository_id: str, recipient: str) -> dict[str, object]:
    """Read one packet; any unreadable or foreign packet raises ValueError."""
    if path.stat().st_size > _MAX_BODY_BYTES + 4096:
        raise ValueError("local agent mailbox packet exceeds its size limit")
    try:
        packet = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("local agent mailbox packet is malformed") from error
    fields = {"schema_version", "message_id", "repository_id", "sender", "recipient",
              "kind", "body", "created_at", "expires_at"}
    local_error, lifetime = "", 1.0
    try:
        if (
            not isinstance(packet, dict)
            or not (fields <= set(packet) <= (fields | _OPTIONAL_PACKET_FIELDS))
            or packet["schema_version"] != 2
        ):
            raise ValueError("local agent mailbox packet uses an unsupported schema")
        if packet["repository_id"] != repository_id or packet["recipient"] != recipient:
            raise ValueError("local agent mailbox packet has an invalid repository/runtime binding")
        if packet["message_id"] != path.stem or not _MESSAGE_ID.fullmatch(path.stem):
            raise ValueError("local agent mailbox packet has an invalid message id")
        _sender(str(packet["sender"]))
        if "moru_session_id" in packet:
            raw_session = packet.get("moru_session_id")
            if not isinstance(raw_session, str) or not _moru_session_id(raw_session):
                raise ValueError("local agent mailbox packet has an invalid moru_session_id")
        if "dedupe_key" in packet:
            raw_key = packet.get("dedupe_key")
            if not isinstance(raw_key, str) or not validate_dedupe_key(raw_key):
                raise ValueError("local agent mailbox packet has an invalid dedupe_key")
        if not isinstance(packet["body"], str):
            raise ValueError("mailbox body must be text")
        _validate_content(str(packet["kind"]), packet["body"], 1)
        lifetime = (_parse_time(packet["expires_at"]) - _parse_time(packet["created_at"])).total_seconds()
        if lifetime <= 0 or lifetime > _MAX_TTL_SECONDS:
            raise ValueError("local agent mailbox packet has an invalid TTL")
    except ValueError as error:
        local_error = str(error)
    expected = {"ok": not local_error, "error": local_error}
    if local_error != "local agent mailbox packet has an invalid timestamp":
        reply = _native_store_validate({
            "kind": "validate_v2_packet", "packet": packet,
            "expected_repository_id": repository_id, "expected_recipient": recipient,
            "expected_message_id": path.stem, "lifetime_seconds": float(lifetime),
        })
        verdict = reply if (reply is not None and set(reply) == {"ok", "error"} and reply == expected) else expected
    else:
        verdict = expected
    if not verdict["ok"]:
        raise ValueError(str(verdict["error"]))
    return packet
