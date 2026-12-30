"""Deliver pending mailbox messages to one runtime session without losing them.

`receive` consumes a message the moment it is read, which suits an agent that
asks for it. A hook that pushes messages into a prompt cannot do that: if its
output never reaches the conversation, the message would be gone. Delivery is
therefore split. A session first *claims* a message (a lease naming it), the
hook prints it, and the claim is marked *delivered*. Only a later turn boundary
of that same session -- its Stop hook, or its next prompt -- acknowledges it,
which writes the store's ordinary receipt and removes the packet.

A claim belongs to its receiver until it exits, abandons the attempt or times
out. A lease that outlives its window is offered to any session, so a session that
ended mid-turn does not hold a message forever. Message ids let a reader tell a
redelivery from a new message. Acknowledging is idempotent.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
import uuid
import weakref
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_execution_capsule_state import atomic_write_json
from agent_mailbox_dedupe import (
    check_dedupe_record,
    dedupe_scope,
    packet_dedupe_key,
    write_dedupe_record,
)
from agent_mailbox_reference import ReferenceMailboxStore
from agent_mailbox_store import MailboxStore, _aware, _runtime
from agent_state_lock import state_lock
from support.path_inventory import ordered_paths

LEASE_SECONDS = 30 * 60
CLAIMED = "claimed"
DELIVERED = "delivered"
_HQ_RUN_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
_HQ_DONE_KEY = re.compile(rf"^hq:run:({_HQ_RUN_ID}):done$")
_MAX_HQ_JSON_BYTES = 256 * 1024

# In-process adapters can abandon a callback without exiting. Deferred output
# receipts keep the receiver alive until the outer hook flushes or fails.
_receivers = weakref.WeakValueDictionary()


def _stores(project: Path, clock: Callable[[], datetime]) -> list:
    return [MailboxStore(project, clock=clock), ReferenceMailboxStore(project, clock=clock)]


def _read_lease(path: Path) -> dict:
    try:
        lease = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return lease if isinstance(lease, dict) else {}


def _live(lease: dict, now: datetime) -> bool:
    try:
        return _aware(datetime.fromisoformat(str(lease.get("expires_at")))) > now
    except (TypeError, ValueError):
        return False


def packet_moru_session_id(packet: dict) -> str:
    raw = packet.get("moru_session_id")
    return raw.strip() if isinstance(raw, str) else ""


def matches_moru_session(packet: dict, current_moru_session_id: str | None) -> bool:
    """Untargeted packets match every session; targeted packets require a matching MORU_SESSION_ID."""
    target = packet_moru_session_id(packet)
    if not target:
        return True
    current = (current_moru_session_id or "").strip()
    return bool(current) and target.lower() == current.lower()


def _ticks() -> int:
    # Python 3.9 on macOS gives time.monotonic() a per-process origin.
    if hasattr(time, "CLOCK_MONOTONIC"):
        return time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    return time.monotonic_ns()


def _held(lease: dict, session_id: str, now: datetime) -> bool:
    if not _live(lease, now):
        return False
    foreign = lease.get("session_id") != session_id
    if lease.get("state") != CLAIMED:
        return foreign or lease.get("state") == DELIVERED
    if "owner" not in lease:
        # Older writers and retry_rejected reserve the retry for this session.
        return foreign
    owner = lease["owner"]
    if not isinstance(owner, dict):
        return False
    pid, token, start = owner.get("pid"), owner.get("token"), owner.get("start_token")
    since = owner.get("monotonic_ns")
    if (type(pid) is not int or not 0 < pid < 2**31 or not isinstance(token, str) or not token
            or type(since) is not int or not 0 <= _ticks() - since < LEASE_SECONDS * 10**9):
        return False
    if pid == os.getpid():
        return foreign or token in _receivers
    # Only positive evidence of the same live process suppresses a retry.
    from agent_run_owner import _process_start_token

    return bool(start and start == _process_start_token(pid))


def _can_mark(lease: dict, claimant: str | None) -> bool:
    owner = lease.get("owner")
    if lease.get("state") != CLAIMED or not isinstance(owner, dict) or owner.get("pid") != os.getpid():
        return False
    token = owner.get("token")
    # A detached in-process claim can be finished by a fresh handle, but
    # a late receipt must never finish a newer receiver's attempt.
    return bool(token and isinstance(token, str)
                and (token == claimant or claimant is None and token not in _receivers))


def leased_elsewhere(lease_dir: Path, packet: dict, session_id: str, now: datetime) -> bool:
    """Protect a live output attempt, even from this session's manual receive."""

    lease = _read_lease(lease_dir / f"{packet['message_id']}.json")
    return (lease.get("state") == CLAIMED or lease.get("session_id") != session_id) and _held(lease, session_id, now)


def _active_keys(
    pending: list[tuple[Path, Path, dict[str, object]]], lease_dir: Path, now: datetime, session_id: str
) -> set[tuple[str, str, str]]:
    keys: set[tuple[str, str, str]] = set()
    for _path, _receipt, packet in pending:
        scope = dedupe_scope(packet)
        if scope is None:
            continue
        lease = _read_lease(lease_dir / f"{packet['message_id']}.json")
        if lease and _held(lease, session_id, now):
            keys.add(scope)
    return keys


def _read_hq_json(project: Path, run_id: str, filename: str) -> dict | None:
    """Read `<project>/.moru/hq/runs/<run_id>/<filename>` without following any symlink."""
    folder = project
    for part in (".moru", "hq", "runs", run_id):
        folder = folder / part
        try:
            if not stat.S_ISDIR(os.lstat(folder).st_mode):
                return None
        except OSError:
            return None
    try:
        fd = os.open(folder / filename, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_HQ_JSON_BYTES:
            return None
        data = json.loads(os.read(fd, _MAX_HQ_JSON_BYTES + 1).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    return data if isinstance(data, dict) else None


def _already_officially_read_hq_done(project: Path, packet: dict[str, object], current_moru_session: str) -> bool:
    """True only when a targeted Control `done` result was already officially read by this exact session."""
    if str(packet.get("sender") or "").strip().lower() != "hq":
        return False
    if str(packet.get("kind") or "").strip().lower() != "task":
        return False
    target = packet_moru_session_id(packet)
    current = (current_moru_session or "").strip()
    if not target or not current or target.lower() != current.lower():
        return False
    match = _HQ_DONE_KEY.fullmatch(packet_dedupe_key(packet))
    if not match:
        return False
    run_id = match[1]
    receipt = _read_hq_json(project, run_id, "result-read.json")
    if not receipt:
        return False
    if (type(receipt.get("schema")) is not int or receipt.get("schema") != 1
            or receipt.get("runId") != run_id or receipt.get("state") != "done"):
        return False
    read_session = receipt.get("sessionId")
    if not isinstance(read_session, str) or read_session.strip().lower() != target.lower():
        return False
    read_at = receipt.get("readAt")
    if not isinstance(read_at, str) or not read_at.strip():
        return False
    try:
        datetime.fromisoformat(read_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    status = _read_hq_json(project, run_id, "status.json")
    if not status:
        return False
    if status.get("runId") != run_id or status.get("state") != "done":
        return False
    if status.get("decisionNeeded") or status.get("usagePause") or status.get("limitReached"):
        return False
    closeout = status.get("closeout")
    if closeout not in (None, "", "finished"):
        return False
    core_finish = status.get("coreFinish")
    if core_finish is not None:
        if (not isinstance(core_finish, dict) or core_finish.get("verified") is not True
                or core_finish.get("finishStatus") not in (None, "", "completed")):
            return False
    parent_session = status.get("parentSessionId")
    parent_matches = isinstance(parent_session, str) and parent_session.strip().lower() == target.lower()
    continued_by = status.get("continuedBy")
    if continued_by in (None, ""):
        return parent_matches or (parent_session in (None, "") and status.get("origin") == "lead_sub")

    # Control adds continuedBy after the read. Require a finished original
    # and a reciprocal link within the same requesting session.
    if (not parent_matches or type(status.get("schema")) is not int or status.get("schema") != 1
            or closeout != "finished" or core_finish is None or core_finish.get("finishStatus") != "completed"
            or not isinstance(continued_by, str) or continued_by == run_id
            or not re.fullmatch(_HQ_RUN_ID, continued_by)):
        return False
    successor = _read_hq_json(project, continued_by, "status.json")
    if not successor:
        return False
    successor_parent = successor.get("parentSessionId")
    successor_state = successor.get("state")
    return (type(successor.get("schema")) is int and successor.get("schema") == 1
            and successor.get("runId") == continued_by and successor.get("previousRunId") == run_id
            and successor.get("replacesRunId") in (None, "") and successor.get("continuedBy") != run_id
            and isinstance(successor_state, str) and bool(successor_state.strip())
            and isinstance(successor_parent, str) and successor_parent.strip().lower() == target.lower())


def _claim_from_store(
    store, receiver: SessionDelivery, moru_session: str, *, limit: int,
    targeted_only: bool, now: datetime, claimed: list[dict[str, object]],
    seen_ids: set[str], seen_keys: set[tuple[str, str, str]],
) -> None:
    runtime, session_id = receiver.runtime, receiver.session_id
    with state_lock(store.lock_path):
        lease_dir = store.lease_dir(runtime)
        pending = store.pending(runtime)
        active_keys = _active_keys(pending, lease_dir, now, session_id)
        for path, receipt, packet in pending:
            if targeted_only and not packet_moru_session_id(packet):
                continue
            if not matches_moru_session(packet, moru_session):
                continue
            mid = str(packet["message_id"])
            if mid in seen_ids:
                continue
            lease_path = lease_dir / f"{mid}.json"
            lease = _read_lease(lease_path)
            if lease and _held(lease, session_id, now):
                continue
            if _already_officially_read_hq_done(receiver.project, packet, moru_session):
                store.commit(path, receipt, packet)
                _record_acked_dedupe(store, runtime, packet, now)
                lease_path.unlink(missing_ok=True)
                continue
            scope = dedupe_scope(packet)
            if scope is not None:
                try:
                    record = check_dedupe_record(
                        store.dedupe_dir(runtime), scope[0], runtime,
                        packet_moru_session_id(packet), scope[2], now,
                    )
                except OSError:
                    record = None
                if record is not None and record.get("state") == "acked":
                    store.commit(path, receipt, packet)
                    lease_path.unlink(missing_ok=True)
                    continue
                if scope in active_keys or scope in seen_keys:
                    continue
            lease_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(lease_path, {
                "session_id": session_id, "state": CLAIMED, "leased_at": now.isoformat(),
                "owner": receiver._owner(),
                "expires_at": (now + timedelta(seconds=LEASE_SECONDS)).isoformat(),
            })
            seen_ids.add(mid)
            if scope is not None:
                seen_keys.add(scope)
            claimed.append(packet)
            if len(claimed) >= limit:
                break


def _record_acked_dedupe(store, runtime: str, packet: dict[str, object], now: datetime) -> None:
    dkey = packet_dedupe_key(packet)
    if not dkey:
        return
    try:
        write_dedupe_record(
            store.dedupe_dir(runtime), str(packet.get("sender") or ""), runtime,
            packet_moru_session_id(packet), dkey, str(packet["message_id"]),
            now, str(packet["expires_at"]), state="acked",
        )
    except OSError:
        # The mailbox receipt is already committed. Dedupe is best effort.
        pass


def pending_hq_results(project: Path, runtime: str, moru_session_id: str) -> list[str]:
    """Return result keys still awaiting delivery to this terminal."""
    runtime = _runtime(runtime)
    now = datetime.now(timezone.utc)
    keys = set()
    for store in _stores(project, lambda: now):
        if not store.root.exists():
            continue
        with state_lock(store.lock_path):
            for _, _, packet in store.pending(runtime):
                key = packet_dedupe_key(packet)
                if (packet.get("sender") != "hq" or not key.startswith("hq:run:")
                        or not packet_moru_session_id(packet)
                        or not matches_moru_session(packet, moru_session_id)):
                    continue
                if _already_officially_read_hq_done(project, packet, moru_session_id):
                    continue
                lease = _read_lease(store.lease_dir(runtime) / f"{packet['message_id']}.json")
                if _live(lease, now) and lease.get("state") == DELIVERED:
                    continue
                record = check_dedupe_record(store.dedupe_dir(runtime), "hq", runtime,
                                             moru_session_id, key, now)
                if not record or record.get("state") != "acked":
                    keys.add(key)
    return sorted(keys)


class SessionDelivery:
    """Claim, mark and acknowledge mailbox messages for one runtime session."""

    def __init__(
        self,
        project: Path,
        runtime: str,
        session_id: str,
        *,
        clock: Callable[[], datetime] | None = None,
        moru_session_id: str | None = None,
    ) -> None:
        if not session_id:
            raise ValueError("mailbox delivery needs a runtime session id")
        self.project = project.expanduser().resolve()
        self.runtime = _runtime(runtime)
        self.session_id = session_id
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._moru_session_id = moru_session_id
        self._token = None

    def _owner(self) -> dict:
        from agent_run_owner import process_owner

        if self._token is None:
            self._token = uuid.uuid4().hex
            _receivers[self._token] = self
        return {"pid": os.getpid(), **process_owner(current_process=True),
                "token": self._token, "monotonic_ns": _ticks()}

    def claim(self, *, limit: int = 8, targeted_only: bool = False) -> list[dict[str, object]]:
        """Lease up to `limit` messages this session may show now."""

        current_moru_session = (
            self._moru_session_id
            if self._moru_session_id is not None
            else os.environ.get("MORU_SESSION_ID", "")
        )
        if targeted_only and not current_moru_session.strip():
            return []
        claimed: list[dict[str, object]] = []
        seen_ids: set[str] = set()
        seen_keys: set[tuple[str, str, str]] = set()
        now = _aware(self._clock())
        for store in _stores(self.project, self._clock):
            if len(claimed) >= limit or not store.root.exists():
                continue
            _claim_from_store(
                store, self, current_moru_session,
                limit=limit, targeted_only=targeted_only, now=now,
                claimed=claimed, seen_ids=seen_ids, seen_keys=seen_keys,
            )
        return claimed

    def mark_delivered(self, message_ids: list[str]) -> None:
        """Record that these claims reached the conversation."""

        wanted = set(message_ids)
        for store in _stores(self.project, self._clock):
            if not wanted or not store.root.exists():
                continue
            with state_lock(store.lock_path):
                lease_dir = store.lease_dir(self.runtime)
                for message_id in sorted(wanted):
                    lease_path = lease_dir / f"{message_id}.json"
                    lease = _read_lease(lease_path)
                    if lease.get("session_id") == self.session_id and _can_mark(lease, self._token):
                        lease.pop("owner")
                        atomic_write_json(lease_path, {**lease, "state": DELIVERED})
                        wanted.discard(message_id)

    def retry_rejected(self) -> None:
        """A provider rejection left this session's context unread. Keep other leases intact."""
        for store in _stores(self.project, self._clock):
            directory = store.lease_dir(self.runtime)
            if not directory.exists():
                continue
            with state_lock(store.lock_path):
                for path in ordered_paths(directory, "*.json"):
                    lease = _read_lease(path)
                    if lease.get("session_id") == self.session_id and lease.get("state") == DELIVERED:
                        atomic_write_json(path, {**lease, "state": CLAIMED})

    def acknowledge(self) -> list[str]:
        """Commit every message this session was shown; safe to repeat."""

        # An unmarked attempt by this handle ended without successful output.
        if self._token is not None:
            _receivers.pop(self._token, None)
            self._token = None
        acknowledged: list[str] = []
        for store in _stores(self.project, self._clock):
            if not store.root.exists():
                continue
            with state_lock(store.lock_path):
                lease_dir = store.lease_dir(self.runtime)
                if not lease_dir.exists():
                    continue
                pending = {str(packet["message_id"]): (path, receipt, packet)
                           for path, receipt, packet in store.pending(self.runtime)}
                for lease_path in ordered_paths(lease_dir, "*.json"):
                    lease = _read_lease(lease_path)
                    message_id = lease_path.stem
                    if message_id not in pending:
                        # Committed or expired already: the lease is all that is left.
                        lease_path.unlink(missing_ok=True)
                        continue
                    if lease.get("session_id") != self.session_id or lease.get("state") != DELIVERED:
                        continue
                    path, receipt, packet = pending[message_id]
                    store.commit(path, receipt, packet)
                    _record_acked_dedupe(store, self.runtime, packet, _aware(self._clock()))
                    lease_path.unlink(missing_ok=True)
                    acknowledged.append(message_id)
        return acknowledged
