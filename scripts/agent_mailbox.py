"""Validate and exchange local cross-runtime handoffs without invoking a model."""

from __future__ import annotations

import json
import os
from pathlib import Path

from agent_execution_capsule_state import capsule_path_for_evidence, read_json_object as read_execution_capsule
from agent_mailbox_store import MailboxStore, _preserve_delivery
from agent_mailbox_reference import ReferenceMailboxStore
from agent_runtime_session import runtime_session


def validate_execution_capsule(capsule, project, rules, evidence_path, route):
    """Keep the validation seam; ordinary reference exchanges need no policy stack."""
    from agent_execution_capsule import validate_execution_capsule as validate

    return validate(capsule, project, rules, evidence_path, route)


def _held_elsewhere(store, runtime: str):
    """Skip messages another session was handed by the delivery hook or targeted elsewhere."""
    from datetime import datetime, timezone

    from agent_mailbox_delivery import leased_elsewhere, matches_moru_session

    session_id = str(runtime_session().get("session_id") or "")
    moru_session_id = os.environ.get("MORU_SESSION_ID", "").strip()
    lease_dir = store.lease_dir(runtime)
    now = datetime.now(timezone.utc)
    return lambda packet: (
        leased_elsewhere(lease_dir, packet, session_id, now)
        or not matches_moru_session(packet, moru_session_id)
    )


_STATUS_FIELDS = ("pending", "expired", "acked", "rejected")


def _status_totals(local: list[int], reference: list[int]) -> list[int]:
    expected = [a + b for a, b in zip(local, reference)]
    # No merge probe for the common empty or single-store inbox.
    if not any(local) or not any(reference) or any(n >= 2**64 for n in expected):
        return expected
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return expected
    reply = NativeProbe.request("--completion-probe", "mailbox-status-totals", {
        "local": local, "reference": reference,
    })
    if (type(reply) is dict and reply == {"totals": expected}
            and all(type(n) is int for n in reply["totals"])):
        return reply["totals"]
    return expected


class AgentMailbox:
    """Exchange references, or explicitly bind a handoff to execution evidence."""

    def __init__(self, project: Path, rules: Path) -> None:
        self.project = project.expanduser().resolve()
        self.rules = rules.expanduser().resolve()

    def send(
        self,
        *,
        recipient: str,
        kind: str,
        body: str,
        ttl_seconds: int = 24 * 60 * 60,
        evidence_path: Path | None = None,
        sender: str = "",
        moru_session_id: str | None = None,
        dedupe_key: str | None = None,
    ) -> dict[str, object]:
        if evidence_path is not None:
            evidence = evidence_path.expanduser().resolve()
            self._validate_source(evidence)
            store = MailboxStore(self.project, evidence_path=evidence)
        else:
            store = ReferenceMailboxStore(self.project)
        selected_sender = sender or str(runtime_session().get("runtime") or "")
        if not selected_sender:
            raise RuntimeError("mailbox sender runtime is unavailable")
        return store.enqueue(
            sender=selected_sender,
            recipient=recipient,
            kind=kind,
            body=body,
            ttl_seconds=ttl_seconds,
            moru_session_id=moru_session_id,
            dedupe_key=dedupe_key,
        )

    def receive(self, runtime: str, *, limit: int = 8) -> list[dict[str, object]]:
        run_store = MailboxStore(self.project)
        packets = run_store.consume(runtime, limit=limit, skip=_held_elsewhere(run_store, runtime))
        with _preserve_delivery(packets):
            if len(packets) < limit:
                reference = ReferenceMailboxStore(self.project)
                packets.extend(reference.consume(
                    runtime, limit=limit - len(packets), skip=_held_elsewhere(reference, runtime)
                ))
        return packets

    def status(self, runtime: str) -> dict[str, int | str]:
        result = MailboxStore(self.project).status(runtime)
        reference = ReferenceMailboxStore(self.project).status(runtime)
        totals = _status_totals([result[key] for key in _STATUS_FIELDS],
                                [reference[key] for key in _STATUS_FIELDS])
        result.update(zip(_STATUS_FIELDS, totals))
        return result

    def _validate_source(self, evidence: Path) -> None:
        if not self.project.is_dir():
            raise ValueError(f"project directory does not exist: {self.project}")
        if not all((self.rules / marker).exists() for marker in ("AGENTS.md", "index.md", "scripts/workflow.py")):
            raise ValueError(f"rules root is not a usable Moru Core root: {self.rules}")
        if not evidence.is_file():
            raise ValueError("preflight evidence does not exist")
        try:
            preflight = json.loads(evidence.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("preflight evidence is missing or malformed") from error
        route = preflight.get("route") if isinstance(preflight, dict) else None
        if not isinstance(route, dict):
            raise ValueError("preflight evidence does not contain a route manifest")
        capsule_path = capsule_path_for_evidence(evidence)
        failures = validate_execution_capsule(
            read_execution_capsule(capsule_path),
            project=self.project,
            rules=self.rules,
            evidence_path=evidence,
            route=route,
        )
        if failures:
            detail = "; ".join(str(reason) for reason in failures[:3])
            raise RuntimeError(
                f"execution capsule is not ready; run parent handoff before sending ({detail})"
            )
