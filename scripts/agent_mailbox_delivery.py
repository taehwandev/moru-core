"""Deliver pending mailbox messages to one runtime session without losing them.

`receive` consumes a message the moment it is read, which suits an agent that
asks for it. A hook that pushes messages into a prompt cannot do that: if its
output never reaches the conversation, the message would be gone. Delivery is
therefore split. A session first *claims* a message (a lease naming it), the
hook prints it, and the claim is marked *delivered*. Only a later turn boundary
of that same session -- its Stop hook, or its next prompt -- acknowledges it,
which writes the store's ordinary receipt and removes the packet.

A claim that was never marked delivered is offered to the same session again;
a lease that outlives its window is offered to any session, so a session that
ended mid-turn does not hold a message forever. Message ids let a reader tell a
redelivery from a new message. Acknowledging is idempotent.
"""

from __future__ import annotations

import json
import os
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
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths

LEASE_SECONDS = 30 * 60
CLAIMED = "claimed"
DELIVERED = "delivered"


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


def _lease_match_policy(
    packet: dict, current_moru_session: str | None, lease: dict, current_session_id: str, lease_live: bool,
) -> dict[str, bool]:
    pkt_sess = packet_moru_session_id(packet)
    cur_moru = (current_moru_session or "").strip()
    matches_moru = (not pkt_sess) or (bool(cur_moru) and pkt_sess.lower() == cur_moru.lower())
    lease_sid = lease.get("session_id") if isinstance(lease.get("session_id"), str) else None
    leased_other = bool(lease) and lease.get("session_id") != current_session_id and lease_live
    held = leased_other or not matches_moru
    reply = NativeProbe.request("--completion-probe", "mailbox-delivery-policy", {
        "kind": "lease_match", "packet_moru_session": pkt_sess or None,
        "current_moru_session": cur_moru, "lease_session_id": lease_sid,
        "current_session_id": current_session_id, "lease_live": bool(lease_live),
    })
    if (
        isinstance(reply, dict)
        and set(reply) == {"matches_moru_session", "leased_elsewhere", "held_elsewhere"}
        and reply["matches_moru_session"] is matches_moru
        and reply["leased_elsewhere"] is leased_other
        and reply["held_elsewhere"] is held
    ):
        return reply
    return {"matches_moru_session": matches_moru, "leased_elsewhere": leased_other, "held_elsewhere": held}


def _ack_decision(in_pending: bool, lease: dict, current_session_id: str) -> str:
    lease_sid = lease.get("session_id") if isinstance(lease.get("session_id"), str) else None
    lease_state = lease.get("state") if isinstance(lease.get("state"), str) else None
    expected = (
        "prune_stale_lease" if not in_pending
        else "acknowledge" if (lease.get("session_id") == current_session_id and lease.get("state") == DELIVERED)
        else "skip"
    )
    reply = NativeProbe.request("--completion-probe", "mailbox-delivery-policy", {
        "kind": "ack_decision", "in_pending": in_pending,
        "lease_session_id": lease_sid, "current_session_id": current_session_id,
        "lease_state": lease_state,
    })
    if isinstance(reply, dict) and set(reply) == {"action"} and reply["action"] == expected:
        return reply["action"]
    return expected


def _hq_result_include(
    packet: dict, key: str, moru_session_id: str, lease_live_delivered: bool, dedupe_acked: bool,
) -> bool:
    pkt_sess = packet_moru_session_id(packet)
    expected = (
        packet.get("sender") == "hq" and key.startswith("hq:run:")
        and bool(pkt_sess) and matches_moru_session(packet, moru_session_id)
        and not lease_live_delivered and not dedupe_acked
    )
    reply = NativeProbe.request("--completion-probe", "mailbox-delivery-policy", {
        "kind": "hq_result_filter", "sender": str(packet.get("sender") or ""),
        "dedupe_key": key, "packet_moru_session": pkt_sess,
        "target_moru_session": moru_session_id,
        "lease_live_delivered": lease_live_delivered, "dedupe_acked": dedupe_acked,
    })
    if isinstance(reply, dict) and set(reply) == {"include"} and reply["include"] is expected:
        return reply["include"]
    return expected


def leased_elsewhere(lease_dir: Path, packet: dict, session_id: str, now: datetime) -> bool:
    """Whether another session holds a live lease on this packet."""

    lease = _read_lease(lease_dir / f"{packet['message_id']}.json")
    return _lease_match_policy(packet, None, lease, session_id, _live(lease, now))["leased_elsewhere"]


def _active_delivered_keys(
    pending: list[tuple[Path, Path, dict[str, object]]], lease_dir: Path, now: datetime
) -> set[tuple[str, str, str]]:
    keys: set[tuple[str, str, str]] = set()
    for _path, _receipt, packet in pending:
        scope = dedupe_scope(packet)
        if scope is None:
            continue
        lease = _read_lease(lease_dir / f"{packet['message_id']}.json")
        if lease and _live(lease, now) and lease.get("state") == DELIVERED:
            keys.add(scope)
    return keys


def _lease_transition_decision(action: str, lease: dict, current_session_id: str) -> tuple[bool, str | None]:
    lease_sid = lease.get("session_id") if isinstance(lease.get("session_id"), str) else None
    lease_state = lease.get("state") if isinstance(lease.get("state"), str) else None
    if action == "mark_delivered":
        expected_update = lease.get("session_id") == current_session_id
        expected_next = DELIVERED if expected_update else None
    else:
        expected_update = lease.get("session_id") == current_session_id and lease.get("state") == DELIVERED
        expected_next = CLAIMED if expected_update else None
    reply = NativeProbe.request("--completion-probe", "mailbox-delivery-claim-policy", {
        "kind": "lease_transition", "action": action, "lease_session_id": lease_sid,
        "lease_state": lease_state, "current_session_id": current_session_id,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"update", "next_state"}
        and reply["update"] is expected_update and reply["next_state"] == expected_next
    ):
        return reply["update"], reply["next_state"]
    return expected_update, expected_next


def _select_claim_plan(
    pending: list[tuple[Path, Path, dict[str, object]]], store, lease_dir: Path,
    runtime: str, session_id: str, moru_session: str, *, limit: int, already_claimed: int,
    targeted_only: bool, now: datetime, seen_ids: set[str], seen_keys: set[tuple[str, str, str]],
    delivered_keys: set[tuple[str, str, str]],
) -> tuple[list[int], list[int]]:
    candidates: list[dict[str, object]] = []
    expected_claims: list[int] = []
    expected_commits: list[int] = []
    batch_ids: set[str] = set()
    batch_scopes: set[tuple[str, str, str]] = set()
    remaining = max(0, limit - already_claimed)
    for index, (_path, _receipt, packet) in enumerate(pending):
        pkt_moru = packet_moru_session_id(packet)
        mid = str(packet["message_id"])
        lease = _read_lease(lease_dir / f"{mid}.json")
        lease_live = bool(lease) and _live(lease, now)
        lease_sid = lease.get("session_id") if isinstance(lease.get("session_id"), str) else None
        lease_state = lease.get("state") if isinstance(lease.get("state"), str) else None
        scope = dedupe_scope(packet)
        dkey = packet_dedupe_key(packet)
        eligible_basic = (
            not (targeted_only and not pkt_moru)
            and matches_moru_session(packet, moru_session)
            and mid not in seen_ids and mid not in batch_ids
            and not (lease_live and (lease.get("session_id") != session_id or lease.get("state") == DELIVERED))
        )
        dedupe_acked = False
        if remaining > 0 and eligible_basic and scope is not None:
            try:
                record = check_dedupe_record(store.dedupe_dir(runtime), scope[0], runtime, pkt_moru, scope[2], now)
            except OSError:
                record = None
            dedupe_acked = bool(record is not None and record.get("state") == "acked")
        candidates.append({
            "index": index, "message_id": mid, "moru_session_id": pkt_moru or None,
            "sender": str(packet.get("sender") or ""), "dedupe_key": dkey or None,
            "lease_session_id": lease_sid, "lease_state": lease_state, "lease_live": lease_live,
            "dedupe_acked": dedupe_acked, "in_seen_ids": mid in seen_ids,
            "in_seen_or_delivered_keys": bool(scope is not None and (scope in delivered_keys or scope in seen_keys)),
        })
        if remaining <= 0 or not eligible_basic:
            continue
        if scope is not None:
            if dedupe_acked:
                expected_commits.append(index)
                continue
            if scope in delivered_keys or scope in seen_keys or scope in batch_scopes:
                continue
        batch_ids.add(mid)
        if scope is not None:
            batch_scopes.add(scope)
        expected_claims.append(index)
        remaining -= 1
    if candidates and len(candidates) <= 256:
        reply = NativeProbe.request("--completion-probe", "mailbox-delivery-claim-policy", {
            "kind": "claim_select", "targeted_only": targeted_only,
            "current_moru_session": moru_session, "current_session_id": session_id,
            "limit": limit, "already_claimed": already_claimed, "candidates": candidates,
        })
        if (
            isinstance(reply, dict) and set(reply) == {"claim_indices", "commit_acked_indices"}
            and reply["claim_indices"] == expected_claims and reply["commit_acked_indices"] == expected_commits
            and all(type(i) is int for i in reply["claim_indices"])
            and all(type(i) is int for i in reply["commit_acked_indices"])
        ):
            return reply["claim_indices"], reply["commit_acked_indices"]
    return expected_claims, expected_commits


def _claim_from_store(
    store, runtime: str, session_id: str, moru_session: str, *, limit: int,
    targeted_only: bool, now: datetime, claimed: list[dict[str, object]],
    seen_ids: set[str], seen_keys: set[tuple[str, str, str]],
) -> None:
    with state_lock(store.lock_path):
        lease_dir = store.lease_dir(runtime)
        pending = store.pending(runtime)
        if not pending:
            return
        delivered_keys = _active_delivered_keys(pending, lease_dir, now)
        claim_indices, commit_acked_indices = _select_claim_plan(
            pending, store, lease_dir, runtime, session_id, moru_session, limit=limit,
            already_claimed=len(claimed), targeted_only=targeted_only, now=now,
            seen_ids=seen_ids, seen_keys=seen_keys, delivered_keys=delivered_keys,
        )
        for index in commit_acked_indices:
            path, receipt, packet = pending[index]
            store.commit(path, receipt, packet)
            (lease_dir / f"{packet['message_id']}.json").unlink(missing_ok=True)
        for index in claim_indices:
            _path, _receipt, packet = pending[index]
            mid = str(packet["message_id"])
            lease_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(lease_dir / f"{mid}.json", {
                "session_id": session_id, "state": CLAIMED, "leased_at": now.isoformat(),
                "expires_at": (now + timedelta(seconds=LEASE_SECONDS)).isoformat(),
            })
            seen_ids.add(mid)
            scope = dedupe_scope(packet)
            if scope is not None:
                seen_keys.add(scope)
            claimed.append(packet)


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


def _pending_result_keys(rows: list[tuple[str, bool, bool]]) -> list[str]:
    expected = sorted({key for key, delivered, acked in rows if not delivered and not acked})
    if not 2 <= len(rows) <= 4096:
        return expected
    # Dense ranks preserve Python ordering without disclosing keys to the probe.
    keys = sorted({row[0] for row in rows})
    ranks = {key: index for index, key in enumerate(keys)}
    payload = {"rows": [[ranks[key], delivered, acked] for key, delivered, acked in rows]}
    try:
        reply = NativeProbe.request("--completion-probe", "mailbox-pending-results", payload)
    except (OSError, ValueError, RuntimeError):
        return expected
    if (type(reply) is dict and reply == {"pending": [ranks[key] for key in expected]}
            and all(type(index) is int for index in reply["pending"])):
        return [keys[index] for index in reply["pending"]]
    return expected


def pending_hq_results(project: Path, runtime: str, moru_session_id: str) -> list[str]:
    """Return result keys still awaiting delivery to this terminal."""
    runtime = _runtime(runtime)
    now = datetime.now(timezone.utc)
    rows = []
    first_packet = None
    for store in _stores(project, lambda: now):
        if not store.root.exists():
            continue
        with state_lock(store.lock_path):
            for _, _, packet in store.pending(runtime):
                key = packet_dedupe_key(packet)
                candidate = (
                    packet.get("sender") == "hq"
                    and key.startswith("hq:run:")
                    and bool(packet_moru_session_id(packet))
                    and matches_moru_session(packet, moru_session_id)
                )
                if not candidate:
                    continue
                if not rows:
                    first_packet = packet
                lease = _read_lease(store.lease_dir(runtime) / f"{packet['message_id']}.json")
                live_delivered = bool(_live(lease, now) and lease.get("state") == DELIVERED)
                record = (
                    check_dedupe_record(store.dedupe_dir(runtime), "hq", runtime, moru_session_id, key, now)
                    if not live_delivered
                    else None
                )
                dedupe_acked = bool(record and record.get("state") == "acked")
                rows.append((key, live_delivered, dedupe_acked))
    if len(rows) == 1 and first_packet is not None:
        key, delivered, acked = rows[0]
        return [key] if _hq_result_include(first_packet, key, moru_session_id, delivered, acked) else []
    return _pending_result_keys(rows)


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
                store, self.runtime, self.session_id, current_moru_session,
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
                    if not lease:
                        continue
                    update, next_state = _lease_transition_decision("mark_delivered", lease, self.session_id)
                    if update and next_state is not None:
                        atomic_write_json(lease_path, {**lease, "state": next_state})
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
                    update, next_state = _lease_transition_decision("retry_rejected", lease, self.session_id)
                    if update and next_state is not None:
                        atomic_write_json(path, {**lease, "state": next_state})

    def acknowledge(self) -> list[str]:
        """Commit every message this session was shown; safe to repeat."""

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
                    action = _ack_decision(message_id in pending, lease, self.session_id)
                    if action == "prune_stale_lease":
                        # Committed or expired already: the lease is all that is left.
                        lease_path.unlink(missing_ok=True)
                        continue
                    if action != "acknowledge":
                        continue
                    path, receipt, packet = pending[message_id]
                    store.commit(path, receipt, packet)
                    _record_acked_dedupe(store, self.runtime, packet, _aware(self._clock()))
                    lease_path.unlink(missing_ok=True)
                    acknowledged.append(message_id)
        return acknowledged
