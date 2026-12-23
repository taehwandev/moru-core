"""A project lead hands a part of a request to a member project's leader in its workspace group (`delegate`), and
reads those delegations back for `inbox-done` and `wait`.

Owner: cross-project delegation files under `<project>/.moru/hq/delegations/` (delreq-*.json written here; Moru Control
writes .processed/.failed/.done). Allowed imports: standard library, agent_sub_run and the bounded native probe transport.
Forbidden imports: lifecycle gates, ledgers, provider runtimes; this never starts an agent.
Callers/tests: agent_sub_run.py (delegate, inbox-done), agent_lead_handoff.py (wait); tests/test_agent_sub_run.py.
Verification: python3 -m pytest tests/test_agent_sub_run.py.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

import agent_sub_run as sub
from support.native_probe_transport import NativeProbe
from support.path_inventory import request_stems


def _matching_rows(rows: list[list[bool | None]]) -> list[int]:
    # Count the authoritative matches independently. A sorted subset must never
    # hide a running project from wait or allow inbox-done to close early.
    matches = [next((flag for flag in row if flag is not None), False) for row in rows]
    count = sum(matches)
    if not count:
        return []
    if count == len(rows):
        return list(range(count))
    reply = NativeProbe.request("--completion-probe", "hq-delegation-status", {"rows": rows})
    indices = reply["indices"] if type(reply) is dict and set(reply) == {"indices"} else None
    if (type(indices) is list and len(indices) == count
            and all(type(index) is int and 0 <= index < len(rows) and matches[index] for index in indices)
            and all(left < right for left, right in zip(indices, indices[1:]))):
        return indices
    return [index for index, match in enumerate(matches) if match]


def delegations(project: Path, item_id: str) -> list[dict[str, Any]]:
    """Cross-project delegations made for this lead inbox request (`delegate --for`), with outcomes once closed."""
    folder = sub._hq(project) / "delegations"
    found: list[dict[str, Any]] = []
    if not folder.is_dir() or folder.is_symlink():
        return found
    records = []
    matches = []
    stems = request_stems(folder, "delreq-")
    for stem in stems:
        if (folder / f"{stem}.failed.json").exists():
            continue
        done = sub._read(folder / f"{stem}.done.json")
        # The first nonempty record fixes ownership. A matching completion may
        # still need the processed record for an omitted service or child ID.
        needs_ids = (done and done.get("parentInboxId") == item_id
                     and (not done.get("serviceId") or not done.get("childInboxId")))
        processed = sub._read(folder / f"{stem}.processed.json") if not done or needs_ids else None
        request = sub._read(folder / f"{stem}.json") if not done and not processed else None
        records.append((stem, done, processed, request))
        matches.append([
            record.get("parentInboxId") == item_id if record else None
            for record in (done, processed, request)
        ])
    for index in _matching_rows(matches):
        stem, done, processed, request = records[index]
        if done:
            found.append({
                "delId": stem,
                "serviceId": done.get("serviceId") or (processed or {}).get("targetServiceId"),
                "childInboxId": done.get("childInboxId") or (processed or {}).get("childInboxId"),
                "state": done.get("state") or "done",
                "summary": str(done.get("summary") or ""),
                "doneAt": done.get("doneAt"),
            })
        elif processed:
            found.append({
                "delId": stem,
                "serviceId": processed.get("targetServiceId"),
                "childInboxId": processed.get("childInboxId"),
                "state": "running",
            })
        else:
            found.append({
                "delId": stem,
                "to": (request or {}).get("to"),
                "state": "pending",
            })
    return found


def _sub_run_outcome(project: Path, req_id: Any, deadline: float, poll: float) -> dict[str, Any]:
    """The run Moru Control started for a delegation that carried `run`, within the same wait."""
    if not sub._id_or_none(req_id):
        return {"runId": None, "note": "This Moru Control does not start delegated sub runs; a leader has the request."}
    folder = sub._hq(project) / "sub-requests"
    while True:
        done = sub._read(folder / f"{req_id}.processed.json")
        if done and sub._id_or_none(done.get("runId")):
            return {"reqId": req_id, "runId": done["runId"]}
        failed = sub._read(folder / f"{req_id}.failed.json")
        if failed:
            raise RuntimeError(f"Moru Control refused the sub run: {str(failed.get('error') or 'unknown')[:300]}")
        if time.monotonic() >= deadline:
            return {"reqId": req_id, "runId": None, "note": "Check `status --req-id` for the queue state and reason."}
        time.sleep(poll)


def delegate_project(project: Path, item_id: str, to: str, brief: str, *,
                     wait_seconds: float = 10.0, poll: float = 0.2,
                     run: dict[str, Any] | None = None) -> dict[str, Any]:
    """Delegate a part of a lead inbox request to a member project via Moru Control. With `run` (a checked sub
    request), Moru Control starts that sub run in the member repository at once and wakes no leader."""
    if not sub._id_or_none(item_id) or not (sub._hq(project) / "lead-inbox" / f"{item_id}.json").is_file():
        raise ValueError("no such lead inbox item")
    target = (to or "").strip()
    if not target or len(target) > 128 or "\x00" in target:
        raise ValueError("--to must be a non-empty member service id or role")
    if not brief.strip() or len(brief) > sub.MAX_PROMPT_CHARS or "\x00" in brief:
        raise ValueError("brief must be non-empty and at most 20000 characters")
    del_id = f"delreq-{uuid.uuid4()}"
    payload = {
        "schema": 1,
        "delId": del_id,
        "parentInboxId": item_id,
        "parentRepo": str(project),
        "to": target,
        "brief": brief,
        "requestedAt": sub._now(),
    }
    if run is not None:
        # Moru Control sets the identity and target fields itself.
        payload["run"] = {key: value for key, value in run.items()
                          if key not in ("schema", "reqId", "requestingProject", "requestedAt", "inboxId", "targetRepo")}
    folder = sub._safe_dir(sub._hq(project) / "delegations")
    sub._write_atomic(folder / f"{del_id}.json", payload)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        done = sub._read(folder / f"{del_id}.processed.json")
        if done and sub._id_or_none(done.get("childInboxId")):
            result = {
                "delId": del_id,
                "serviceId": done.get("targetServiceId"),
                "childInboxId": done["childInboxId"],
                "state": "accepted",
            }
            if run is None:
                return result
            return {**result, **_sub_run_outcome(project, done.get("subReqId"), deadline, poll)}
        failed = sub._read(folder / f"{del_id}.failed.json")
        if failed:
            raise RuntimeError(f"Moru Control refused the delegation: {str(failed.get('error') or 'unknown')[:300]}")
        time.sleep(poll)
    return {
        "delId": del_id,
        "to": target,
        "state": "pending",
        "note": "Moru Control has not picked it up yet; wait with `wait --for` or confirm the HQ dispatcher is running.",
    }
