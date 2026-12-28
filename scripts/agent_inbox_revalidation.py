"""Owner: explicit goal revalidation; allowed imports: stdlib, HQ readers and receipt writer;
forbidden imports: dispatch and checkout mutators; callers/tests: agent_inbox_completion, test_agent_inbox_completion;
verification: synthetic inbox CLI with local Git. A link never authorizes closure.

Schema 1 uses one .<id>.revalidation.json under lead-inbox. Both commands take
--id ITEM --link ORIGINAL:SUCCESSOR:SHA:SCOPE[:FAILED...] with sorted unique failed
request IDs. The worker prompt and finish request must match, starting with
"Revalidate ITEM ORIGINAL SHA SCOPE [FAILED ...]" (single spaces, no trailing space).
SCOPE is lowercase SHA256 of LF-joined lowercase SHA256 hex strings (no final LF)
of the raw inbox, original processed request and each failed request in that order.
Control must rebuild the entire record from trusted HQ files and Git before use.
hashes keys are inbox, goals, the two request IDs, both run IDs (status files),
each failed request ID, finish and, for retired checkouts, retirement (official pin).
runId is the successor. mainSha pins the exact local main snapshot. Recheck all
independent holds separately. This evidence grants no execution or delivery rights.

Control contract: only after independent HqReceiptState.revalidation returns
linkVerified=true for this project and item, pass its linkSha256 as
--revalidation-sha256 to inbox-eligibility and again to inbox-auto-done after
eligibility. Use the same running leader context. A dispatcher without that
authority must hold, never inject the owner session or retry without the option.
The digest pins bytes and cannot authenticate Control. Keep receipts blocked
until a closed-item verifier independently reconstructs the evidence and matches
the item and revalidation.{linkSha256,originalRunId,successorRunId} to the link
(successorRunId maps to runId). The open-only verifier rejects closed items.
"""
import hashlib
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

import agent_inbox_completion as inbox
from agent_inbox_completion import _require
import agent_lead_delegate as delegate
import agent_sub_run as sub
from moru_project_leader import leader_project, recovery_allowed


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate field")
    return result


def _read(path, hashes, key):
    _require(path.resolve(strict=True) == path and path.is_file(), "unsafe evidence")
    with path.open("rb") as stream:
        raw = stream.read(sub.MAX_JSON_BYTES + 1)
    _require(len(raw) <= sub.MAX_JSON_BYTES, "oversized evidence")
    row = json.loads(raw.decode(), object_pairs_hook=_unique)
    _require(isinstance(row, dict), "invalid evidence")
    hashes[key] = _digest(raw)
    return row


def _request(hq, item, target, req, suffix, hashes):
    _require(re.fullmatch(r"subreq-[A-Za-z0-9-]{1,64}", req), "invalid request id")
    row = _read(hq / "sub-requests" / f"{req}.{suffix}.json", hashes, req)
    _require(row.get("reqId") == req and row.get("inboxId") == item
             and row.get("requestingProject") == str(hq.parent.parent)
             and row.get("targetRepo") == str(target) and isinstance(row.get("prompt"), str)
             and row["prompt"].strip() and not row.get("replacesRunId"), "request mismatch")
    sub._validate_request_effects(row["isolation"], row["requestedEffect"], row["approvedEffect"])
    return row


def _authority(row, maximum):
    rank = sub._EFFECT_RANK
    _require(0 <= rank.get(row.get("requestedEffect"), -1) == rank.get(row.get("approvedEffect"), -1)
             <= rank[maximum] and not any(row.get(k) for k in (
                 "approvedMainIntegration", "ownerOverride", "allowRawAgents", "approvedPath", "approvedDiscard")),
             "expanded authority")


def _pair(project, item, original, successor, failed, sha, scope, hashes):
    hq = sub._hq(project)
    old, new = [_read(hq / "runs" / run / "status.json", hashes, run) for run in (original, successor)]
    target = Path(old["targetRepo"])
    _require(target.is_absolute() and recovery_allowed(target, project)
             and sub._git(target, "rev-parse", "--show-toplevel").decode().strip() == str(target), "invalid target")
    prior, worker = [_request(hq, item, target, s["hqTaskId"], "processed", hashes) for s in (old, new)]
    for run, row, status in ((original, prior, old), (successor, worker, new)):
        inbox._identity(project, item, str(target), run, status, row)
        _require(status.get("targetRepo") == str(target) and not row.get("previousRunId")
                 and status.get("approvedEffect") == row.get("approvedEffect") in sub.EFFECTS
                 and row.get("coreRunId") == status.get("coreRunId")
                 and not row.get("approvedMainIntegration"), "invalid goal identity")
    _require(old.get("state") == "done" and old.get("closeout") in sub.UNFINISHED_CLOSEOUTS
             and (old.get("coreFinish") or {}).get("verified") is not True
             and old.get("verifiedTip") in (None, sha) and re.fullmatch(r"[a-f0-9-]{8,64}", old["coreRunId"])
             and old["coreRunId"] != new["coreRunId"] and new.get("verifiedTip") == sha,
             "invalid original or verified tip")
    _authority(worker, prior["approvedEffect"])
    for req in failed:
        failure = _request(hq, item, target, req, "failed", hashes)
        _require(not failure.get("runId") and failure.get("previousRunId") == original
                 and failure.get("error") and failure.get("failedAt"), "invalid failed followup")
        _authority(failure, prior["approvedEffect"])
    inputs = [hashes[key] for key in ("inbox", prior["reqId"], *failed)]
    _require(_digest("\n".join(inputs).encode()) == scope, "goal scope mismatch")
    marker = " ".join(["Revalidate", item, original, sha, scope, *failed])
    _require(worker["prompt"].splitlines()[0] == marker, "unrelated successor")
    main = sub._git(target, "rev-parse", "--verify", "refs/heads/main").decode().strip()
    _require(len(sha) == len(main) and sub._git(target, "--no-replace-objects", "cat-file", "-t", sha)
             == b"commit\n", "expected full commit SHA")
    sub._git(target, "--no-replace-objects", "merge-base", "--is-ancestor", sha, main)
    delivery = dict(runId=successor, reviewedSha=sha, mainRef="refs/heads/main", mainSha=main)
    inbox._finish(project, target, worker, new, [delivery])
    core = new["coreRunId"]
    work = Path(worker.get("workDir") or target)
    base = work / ".moru"
    if work != target and not os.path.lexists(work):
        pin = _read(hq / "runs" / successor / "retired-finish.json", hashes, "retirement")
        base = target / ".moru/cleanup-archives" / pin["archive"]
    finish = _read(base / "runs" / core / "finish.json", hashes, "finish")
    _require(finish.get("schema_version") == 1 and finish.get("project") == str(work)
             and finish.get("missed_gates") == [] and finish.get("failures") == []
             and finish["request_intake"]["request"] == worker["prompt"], "finish scope mismatch")
    return dict(targetRepo=str(target), originalReqId=prior["reqId"], successorReqId=worker["reqId"],
                coreRunId=core, **delivery)


def _snapshot(project, args, done):
    hq, item = sub._hq(project), args.id
    original, successor, sha, scope, *failed = args.link.split(":")
    _require(re.fullmatch(r"leadreq-[A-Za-z0-9-]{1,64}", item)
             and inbox.RUN.fullmatch(original) and inbox.RUN.fullmatch(successor) and original != successor
             and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha)
             and failed == sorted(set(failed)), "invalid revalidation")
    _require(leader_project(os.environ, project) == project and not os.path.lexists(done), "running leader required")
    session = os.environ["MORU_SESSION_ID"].strip()
    assignment = done.parent / f".{item}.hq.json"
    if os.path.lexists(assignment):
        _require(_read(assignment, {}, "assignment").get("sessionId") == session, "different assignee")
    hashes = {}
    request = _read(done.parent / f"{item}.json", hashes, "inbox")
    plan = _read(done.parent / f".{item}.goals.json", hashes, "goals")
    roots = plan["rootRunIds"]
    _require(isinstance(request["request"], str) and request["request"].strip()
             and isinstance(roots, list) and request["id"] == plan["id"] == item and plan["inboxSha256"] == hashes["inbox"]
             and plan["complete"] is True and plan["morePlanned"] is False
             and original in roots and successor in roots, "unconfirmed goals")
    evidence = _pair(project, item, original, successor, failed, sha, scope, hashes)
    deliveries = sub._inbox_deliveries(project, sub._sub_runs_for(project, item))
    _require(all(d.get("mainRef", "refs/heads/main") == "refs/heads/main" for d in deliveries), "remote delivery")
    runs = inbox._check_runs(project, item, roots, [*deliveries, evidence], revalidated=original,
                             failed={f"{req}.failed.json" for req in failed})
    _require(runs[original][0] == [original] and runs[successor][0] == [successor]
             and not inbox._pending_owner(project, item)
             and all(hand.get("report") for hand in sub._handoff_rows(project, item, observe=False)),
             "unresolved request")
    folder = hq / "delegations"
    _require(not folder.is_symlink() and all(d["state"] == "done"
             and (sub._read(folder / (d["delId"] + ".done.json")) or {}).get("state") == "done"
             for d in delegate.delegations(project, item))
             and not any((sub._read(p) or {}).get("parentInboxId") == item for p in folder.glob("delreq-*.failed.json")),
             "delegation incomplete")
    return dict(schema=1, id=item, project=str(project), leaderSessionId=session, originalRunId=original,
                failedReqIds=failed, scopeSha256=scope, hashes=hashes, **evidence)


def check_link(project, args, done):
    """Called under open_request. One immutable pair per inbox in schema 1."""
    path = done.parent / f".{args.id}.revalidation.json"
    try:
        expected = _snapshot(project, args, done)
        if args.action == "inbox-verify-link":
            _require(_read(path, {}, "link") == expected, "link changed")
        _require(_snapshot(project, args, done) == expected, "evidence changed")
        if args.action == "inbox-revalidate":
            sub._write_atomic(path, expected, exclusive=True, create_parent=False)
            _require(_snapshot(project, args, done) == expected, "evidence changed during publication")
        raw = json.dumps(expected, ensure_ascii=False).encode()
        hashes = {}
        _require(_read(path, hashes, "link") == expected and hashes["link"] == _digest(raw), "invalid link")
        _require(leader_project(os.environ, project) == project and not os.path.lexists(done), "authority changed")
        return dict(linkVerified=True, eligible=False, done=False, link=expected, linkSha256=hashes["link"])
    except (KeyError, AttributeError, TypeError, RecursionError):
        raise ValueError("incomplete revalidation evidence") from None


def _check_hold_files(hq, item, link):
    """Tolerant listing readers cannot distinguish missing and malformed holds."""
    owner = _read(hq / "owner.json", {}, "owner")
    _require(type(owner["schema"]) is int and owner["schema"] == 1
             and owner["sessionId"] == link["leaderSessionId"], "invalid leader")
    waits = hq / "owner-waits"
    _require(not waits.is_symlink(), "invalid owner waits")
    for path in waits.glob("wait-*.json"):
        if path.name.endswith(".resolved.json"):
            continue
        wait = _read(path, {}, "wait")
        if wait.get("requestId") == item and wait.get("kind", "decision") in ("decision", "action"):
            resolved = _read(path.with_suffix(".resolved.json"), {}, "resolved")
            _require(wait["id"] == path.stem == resolved["id"], "unresolved owner wait")
    for path in (hq / "delegations").glob("delreq-*.json"):
        if _read(path, {}, "delegation").get("parentInboxId") == item:
            receipt = path.with_name(path.name.split(".")[0] + ".done.json")
            row = _read(receipt, {}, "delegated")
            _require(row.get("parentInboxId") == item and row.get("state") == "done", "unresolved delegation")


def verified_pair(project, item, digest):
    """Reconstruct the exact schema 1 link under the caller's inbox lock."""
    folder = sub._hq(project) / "lead-inbox"
    path = folder / f".{item}.revalidation.json"
    try:
        _require(re.fullmatch("[a-f0-9]{64}", digest) and leader_project(os.environ, project) == project,
                 "invalid digest or leader")
        hashes = {}
        link = _read(path, hashes, "link")
        _require(hashes["link"] == digest and type(link["schema"]) is int and link["schema"] == 1
                 and link["id"] == item and link["project"] == str(project)
                 and link["leaderSessionId"] == os.environ["MORU_SESSION_ID"].strip()
                 and isinstance(link["failedReqIds"], list), "link mismatch")
        spec = ":".join([link["originalRunId"], link["runId"], link["reviewedSha"], link["scopeSha256"],
                         *link["failedReqIds"]])
        args = SimpleNamespace(action="inbox-verify-link", id=item, link=spec)
        _check_hold_files(folder.parent, item, link)
        proof = check_link(project, args, folder / f"{item}.done.json")
        _require(proof["linkSha256"] == digest and proof["link"] == link, "link changed")
        return link
    except (OSError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("invalid revalidation evidence") from None
