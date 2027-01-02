"""Owner: explicit HQ retries and automatic inbox completion.
Allowed imports: stdlib, agent_sub_run, checkout and lead delegation readers.
Forbidden imports: providers, lifecycle writers. Callers/tests: agent_sub_run, test_agent_inbox_completion.
Verification: unittest test_agent_inbox_completion and test_agent_sub_run.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re

import agent_sub_run as sub

RUN = re.compile(r"hqrun-[A-Za-z0-9-]{1,64}")
RETRY = ("failed", "stopped", "superseded")


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


@contextmanager
def open_request(project, item, *, allow_closed=False):
    """Serialize Core publishers on the existing inbox inode, without creating reader lock files."""
    _require(sub._id_or_none(item) == item, "invalid inbox id")
    sub._require_inbox_item(project, item)
    folder = sub._hq(project) / "lead-inbox"
    _require(folder.resolve() == folder, "invalid inbox directory")
    with (folder / f"{item}.json").open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        _require(os.path.samestat(os.fstat(stream.fileno()), (folder / f"{item}.json").stat()), "inbox changed")
        done = folder / f"{item}.done.json"
        _require(allow_closed or not os.path.lexists(done), "inbox already closed")
        yield done


def _identity(project, item, target, run, status, row):
    _require(status.get("origin") == "lead_sub" and status.get("inboxId") == item
             and status.get("runId") == run and row.get("inboxId") == item
             and row.get("runId") == run
             and (row.get("previousRunId") or status.get("hqTaskId", row.get("reqId")) == row.get("reqId")),
             "run identity mismatch")
    for doc in (row, status):
        for key in ("cwd", "requestingProject", "projectRoot"):
            _require(doc.get(key, str(project)) == str(project), "project mismatch")
        repo = doc.get("targetRepo", str(project))
        _require(isinstance(repo, str) and Path(repo).is_absolute() and str(Path(repo).resolve()) == target,
                 "target mismatch")


def _status(project, run):
    _require(isinstance(run, str) and RUN.fullmatch(run), "invalid run id")
    path = sub._hq(project) / "runs" / run / "status.json"
    _require(path.resolve() == path, "invalid status path")
    return sub._read(path) or {}


def _replacement(project, folder, request, prior):
    item = request["inboxId"]
    _require(re.fullmatch(r"leadreq-[A-Za-z0-9-]{1,64}", item), "invalid --for")
    target = request.get("targetRepo", str(project))
    chains = sub._sub_runs_for(project, item)
    chain = next((ids for ids, _ in chains.values() if ids and ids[-1] == prior), None)
    _require(chain and len(chain) < sub.MAX_CHAIN, "invalid predecessor chain")
    rows = {r["runId"]: r for r in map(sub._read, sub._processed_requests(folder)) if r and r.get("runId") in chain}
    previous = None
    for run in chain:
        status = _status(project, run)
        _identity(project, item, target, run, status, rows.get(run, {}))
        _require((status.get("previousRunId") or status.get("replacesRunId")) == previous, "invalid ancestor")
        previous = run
    _require(status.get("state") in RETRY and status.get("continuedBy") is None, "run not replaceable")
    for path in folder.parent.glob("runs/*/status.json"):
        other = sub._read(path) or {}
        _require(prior not in (other.get("previousRunId"), other.get("replacesRunId"))
                 and (other.get("runId") != prior or path.parent.name == prior), "conflicting successor")
    return chain, rows


def enqueue(project, folder, request, *, replaces=None, current_root=None):
    import agent_goal_requirements as reqs
    prior = replaces
    previous = request.get("previousRunId")
    item = request.get("inboxId")
    if prior is not None:
        _require(item and isinstance(prior, str) and RUN.fullmatch(prior), "--replaces requires --for and a valid run")
        request["replacesRunId"] = prior
    path = folder / (request["reqId"] + ".json")
    if not item or (previous and not os.path.lexists(folder.parent / "lead-inbox" / f"{item}.json")):
        _require(not any(key in request for key in reqs.META_KEYS),
                 "requirement metadata requires an existing leadreq inbox item")
        if previous:
            sub._close_decision(project, previous)
        return sub._write_atomic(path, request)
    with open_request(project, item):
        exclude_root = current_root
        if prior or previous:
            parent = prior or previous
            _require(not os.path.lexists(folder / f".{parent}.successor"), "successor reserved")
            for candidate in folder.glob("subreq-*.json"):
                if candidate.name.endswith(".failed.json"):
                    continue
                row = sub._read(candidate) or {}
                _require(row.get("replacesRunId") != parent and (not prior or row.get("previousRunId") != parent),
                         "successor already requested")
            if prior:
                chain, rows = _replacement(project, folder, request, prior)
                latest = _status(project, prior)
                _require(latest.get("state") in RETRY and latest.get("continuedBy") is None, "predecessor changed")
                reqs.merge_inherited_meta(request, [rows[r] for r in chain if r in rows])
                exclude_root = chain[0]
        if "dependsOnRunId" in request:
            reqs.verify_predecessor(project, item, request["dependsOnRunId"], exclude_root=exclude_root)
        if previous and not prior:
            sub._close_decision(project, previous)
        sub._write_atomic(path, request)


def _archive_bytes(archive, core):
    path = archive / "runs" / core / "finish.json"
    _require(path.resolve(strict=True) == path and path.is_file(), "invalid archived finish path")
    with path.open("rb") as stream:
        data = stream.read(sub.MAX_JSON_BYTES + 1)
    _require(len(data) <= sub.MAX_JSON_BYTES, "oversized archived finish")
    return data


def bind_retired_finish(project, run, target, work, branch, tip, archive):
    """Pin only the archive returned by this retirement, outside the archived checkout."""
    if not isinstance(run, str) or not RUN.fullmatch(run) or work.parent != target / ".moru/worktrees":
        return
    status = _status(project, run)
    core = status.get("coreRunId")
    if (status.get("origin") != "lead_sub" or status.get("state") != "done"
            or status.get("runId") != run or status.get("workDir") != str(work)
            or not status.get("inboxId") or status.get("verifiedTip") != tip
            or not isinstance(core, str) or not re.fullmatch(r"[a-f0-9-]{8,64}", core)):
        return
    path = sub._hq(project) / "runs" / run / "retired-finish.json"
    try:
        data = _archive_bytes(archive, core)
    except (OSError, RuntimeError, ValueError):
        return  # Missing or unsafe evidence cannot authorize later completion.
    sub._write_atomic(path, dict(archive=archive.name, sha256=hashlib.sha256(data).hexdigest(),
                                 project=str(project), workDir=str(work), branch=branch, tip=tip,
                                 coreRunId=core, runId=run, inboxId=status.get("inboxId")),
                      exclusive=True, create_parent=False)


def _retired_finish(project, target, work, row, status, core):
    from agent_checkout_retirement import inspect_checkout
    run = status["runId"]
    path = sub._hq(project) / "runs" / run / "retired-finish.json"
    pin = sub._read(path) or {}
    name, tip, branch = pin.get("archive"), status.get("verifiedTip"), pin.get("branch")
    _require(isinstance(name, str) and re.fullmatch(re.escape(work.name) + r"-[a-z0-9_]{8}", name)
             and isinstance(branch, str) and branch and row.get("branch", branch) == branch
             and isinstance(tip, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", tip)
             and inspect_checkout(target, work, branch, sub._git) == "absent", "invalid retirement")
    archive = target / ".moru/cleanup-archives" / name
    data = _archive_bytes(archive, core)
    _require(pin == dict(archive=name, sha256=hashlib.sha256(data).hexdigest(),
                         project=str(project), workDir=str(work), branch=branch, tip=tip,
                         coreRunId=core, runId=run, inboxId=status.get("inboxId"))
             and sub._read(archive / "retired-checkout.json") == dict(source=work.name, tip=tip),
             "retired finish mismatch")
    receipt = json.loads(data)
    _require(isinstance(receipt, dict) and receipt.get("project") == str(work)
             and receipt.get("schema_version") == 1, "invalid retired receipt")
    return receipt


def _finish(project, target, row, status, deliveries):
    core = status.get("coreRunId")
    finish = status.get("coreFinish") or {}
    _require(isinstance(core, str) and re.fullmatch(r"[a-f0-9-]{8,64}", core)
             and status.get("state") == "done" and status.get("closeout") == "finished"
             and finish.get("verified") is True and finish.get("coreRunId", core) == core
             and row.get("coreRunId", core) == core, "unverified finish")
    work = Path(row.get("workDir") or target)
    _require((status.get("workDir") or str(target)) == str(work) and
             (work == target or work.parent == target / ".moru/worktrees"), "checkout mismatch")
    base = work / ".moru/runs" / core
    evidence = str(base / "preflight.json")
    _require(base.resolve() == base and status.get("coreEvidence", evidence) == evidence
             and row.get("coreEvidence", evidence) == evidence, "finish location mismatch")
    if work != target and not os.path.lexists(work):
        _require(any(d.get("runId") == status["runId"] and d.get("mainRef") == "refs/heads/main"
                     and d.get("reviewedSha") == status.get("verifiedTip") for d in deliveries),
                 "retired checkout requires verified local main")
        try:
            receipt = _retired_finish(project, target, work, row, status, core)
        except (OSError, RuntimeError, RecursionError, ValueError):
            raise ValueError("retired finish unavailable or invalid") from None
    else:
        receipt = sub._read(base / "finish.json") or {}
    _require(receipt.get("run_id") == core and receipt.get("hq_run_id") == status["runId"]
             and receipt.get("project", str(work)) == str(work) and not receipt.get("failures")
             and not receipt.get("missed_gates")
             and receipt.get("verdict") == "passed" and receipt.get("closeout", "finished") == "finished",
             "finish receipt mismatch")
    return receipt


def _awaiting_permission(project, run):
    path = sub._hq(project) / "runs" / run / "permission.json"
    return path.resolve() == path and (sub._read(path) or {}).get("state") == "waiting"


def _check_runs(project, item, roots, deliveries, *, revalidated=None, failed=()):
    hq = sub._hq(project)
    _require(not (hq / "sub-requests").is_symlink(), "invalid request directory")
    runs = sub._sub_runs_for(project, item)
    _require(roots and sorted(runs) == sorted(roots), "independent goals mismatch")
    if revalidated:
        from agent_inbox_revalidation import _read as strict_read
    rows = {}
    for path in (hq / "sub-requests").glob("subreq-*.json"):
        row = strict_read(path, {}, "request") if revalidated else sub._read(path) or {}
        if revalidated and row.get("previousRunId") == revalidated:
            _require(path.name in failed and row.get("inboxId") == item, "unaccounted followup")
        if row.get("inboxId") != item:
            continue
        _require(isinstance(row.get("approvedMainIntegration", False), bool), "invalid main approval")
        if path.name in failed:
            continue
        run = row.get("runId")
        _require(path.name.endswith(".processed.json") and run and run not in rows, "pending or failed request")
        rows[run] = row
    _require(set(rows) == {run for chain, _ in runs.values() for run in chain}, "incomplete chain")
    for path in (hq / "runs").glob("*/status.json"):
        status = sub._read(path) or {}
        if status.get("inboxId") == item and status.get("origin") == "lead_sub":
            _require(path.parent.name in rows, "untracked run")
    for root, (chain, _) in runs.items():
        target = rows[root].get("targetRepo") or str(project)
        _require(Path(target).is_absolute() and str(Path(target).resolve()) == target, "invalid target")
        previous, last = None, {}
        for run in chain:
            row, status = rows[run], _status(project, run)
            _identity(project, item, target, run, status, row)
            _require(not (status.get("previousRunId") and status.get("replacesRunId"))
                     and (status.get("previousRunId") or status.get("replacesRunId")) == previous
                     and status.get("state") in (*RETRY, "done")
                     and not os.path.lexists(hq / "sub-requests" / f".{run}.successor"), "unresolved run")
            if previous:
                _require(last.get("continuedBy") == run and (not row.get("replacesRunId")
                         or last.get("state") in RETRY), "invalid retry")
            previous, last = run, status
        _require(last.get("continuedBy") is None, "incomplete retry")
        permission = hq / "runs" / previous / "permission.json"
        if revalidated and os.path.lexists(permission):
            _require(strict_read(permission, {}, "permission")["state"] != "waiting", "approval pending")
        else:
            _require(not _awaiting_permission(project, previous), "approval pending")
        if previous != revalidated:
            _finish(project, Path(target), rows[previous], last, deliveries)
    return runs


def _pending_owner(project, item):
    from agent_owner_wait import _open_waits
    return any(isinstance(row.get("question"), str) and row["question"].strip()
               and row.get("kind", "decision") in ("decision", "action")
               for row in _open_waits(project, item))


def failure_holds(project, item, runs, silent, delegated):
    plan = sub._read(sub._hq(project) / "lead-inbox" / f".{item}.goals.json") or {}
    holds = []
    if _pending_owner(project, item):
        holds.append("owner wait pending")
    if plan.get("id") == item and plan.get("morePlanned") is True:
        holds.append("more work planned")
    for root, (chain, status) in runs.items():
        state = (status or {}).get("state")
        if chain and _awaiting_permission(project, chain[-1]):
            holds.append(f"{chain[-1]} (approval pending)")
        elif state not in (*RETRY, "done"):
            holds.append(f"{chain[-1] if chain else root} ({state or 'not reported'})")
    holds.extend(f"{session} (missing report)" for session in silent)
    holds.extend(f"{row['delId']} (delegation pending)" for row in delegated
                 if row.get("state") not in (*RETRY, "done"))
    return holds


def _candidates(project, item):
    # Pending request ids and continuation/replacement children are never goals.
    runs = sub._sub_runs_for(project, item)
    return sorted(root for root, (chain, _) in runs.items() if chain and RUN.fullmatch(root))


def _prepare(project, item, plan, summary, digest=None):
    import agent_lead_delegate as delegate
    _require(not _pending_owner(project, item), "owner wait pending")
    goals = sub._read(plan) or {}
    _require(not (goals.get("id") == item and goals.get("morePlanned") is True), "more work planned")
    _require(goals.get("id") == item and goals.get("complete") is True and goals.get("morePlanned") is False,
             "goals not confirmed")
    roots = goals.get("rootRunIds")
    _require(isinstance(roots, list) and roots and all(RUN.fullmatch(r) for r in roots), "invalid roots")
    original, failed = None, set()
    deliveries = []
    if digest is not None:
        from agent_inbox_revalidation import verified_pair
        link = verified_pair(project, item, digest)
        original = link["originalRunId"]
        failed = {f"{req}.failed.json" for req in link["failedReqIds"]}
        deliveries.append(link)
    record = sub._prepare_inbox_done(project, item, summary=summary, revalidated=original)
    if original:
        record["revalidation"] = dict(linkSha256=digest, originalRunId=original, successorRunId=link["runId"])
    deliveries.extend(record.get("deliveries", []))
    runs = _check_runs(project, item, roots, deliveries, revalidated=original, failed=failed)
    import agent_goal_requirements as reqs
    reqs.verify_goals_metadata(project, item, goals, runs, revalidated=original)
    folder = sub._hq(project) / "delegations"
    _require(not folder.is_symlink() and all(d["state"] == "done"
             and (sub._read(folder / (d["delId"] + ".done.json")) or {}).get("state") == "done"
             for d in delegate.delegations(project, item))
             and not any((sub._read(p) or {}).get("parentInboxId") == item for p in folder.glob("delreq-*.failed.json")),
             "delegation incomplete")
    digest = hashlib.sha256((plan.parent / f"{item}.json").read_bytes()).hexdigest()
    _require(sub._read(plan) == goals and goals.get("inboxSha256") == digest
             and sorted(record["delegation"]["runs"]) == sorted(roots), "goals changed")
    _require(all(hand.get("report") for hand in sub._handoff_rows(project, item, observe=False)), "missing report")
    for delivery in record.get("deliveries", []):
        if "mainRef" in delivery:
            _require(delivery["mainRef"] == "refs/heads/main", "local main unverified")
    return record, runs


def add_parsers(parsers):
    for action in ("inbox-revalidate", "inbox-verify-link"):
        parser = parsers.add_parser(action, allow_abbrev=False)
        parser.add_argument("--id", required=True)
        parser.add_argument("--link", required=True, help="original:successor:sha:scope[:failedReqId...]")
    for action in ("inbox-goals", "inbox-eligibility", "inbox-auto-done"):
        parser = parsers.add_parser(action, allow_abbrev=action == "inbox-goals")
        parser.add_argument("--id", required=True)
        if action == "inbox-goals":
            from agent_goal_requirements import GoalSpecAction
            parser.add_argument("--root", action=GoalSpecAction, default=[],
                                help="one independent original run, repeat for all")
            parser.add_argument("--requirement-order", action=GoalSpecAction, type=int, metavar="N",
                                help="original 1-based requirement number for the preceding (or sole) --root")
            parser.add_argument("--label", action=GoalSpecAction, metavar="TEXT",
                                help="short human-readable label for the preceding (or sole) --root")
            parser.add_argument("--depends-on", action=GoalSpecAction, metavar="RUN",
                                help="same-leadreq predecessor run id for the preceding (or sole) --root")
            mode = parser.add_mutually_exclusive_group(required=True)
            mode.add_argument("--complete", action="store_true", help="lead confirms all goals and no further work planned")
            mode.add_argument("--more-planned", action="store_true")
        else:
            parser.add_argument("--revalidation-sha256", action="append", help="independently verified Control link SHA256")
        if action == "inbox-auto-done":
            parser.add_argument("--summary", required=True)


def handle(project, args):
    item = args.id
    result = {"id": item, "eligible": False, "alreadyClosed": False, "done": False}
    with open_request(project, item, allow_closed=True) as done, sub._checkout_reads():
        plan = done.parent / f".{item}.goals.json"
        if args.action in ("inbox-revalidate", "inbox-verify-link"):
            from agent_inbox_revalidation import check_link
            return check_link(project, args, done)
        if os.path.lexists(done):
            return _closed(done, result)
        if args.action == "inbox-goals":
            import agent_goal_requirements as reqs
            goals = reqs.build_goal_plan(project, item, plan, args)
            sub._write_atomic(plan, goals)
            return goals
        summary = getattr(args, "summary", "")
        try:
            values = getattr(args, "revalidation_sha256", None)
            _require(values is None or len(values) == 1, "expected one revalidation digest")
            digest = values[0] if values else None
            record, runs = _prepare(project, item, plan, summary, digest)
            if args.action == "inbox-auto-done":
                _require(summary.strip(), "summary required")
                fresh, current = _prepare(project, item, plan, summary, digest)
                _require(current == runs and dict(record, doneAt=fresh["doneAt"]) == fresh, "evidence changed")
                if digest is not None:
                    from agent_inbox_revalidation import verified_pair
                    verified_pair(project, item, digest)
                sub._write_atomic(done, fresh, exclusive=True, create_parent=False)
                result.update(done=True, state="done")
            return dict(result, eligible=True, rootRunIds=list(runs))
        except FileExistsError:
            return _closed(done, result)
        except (ValueError, RuntimeError, TypeError, AttributeError, KeyError) as error:
            if os.path.lexists(done):
                return _closed(done, result)
            if args.action == "inbox-eligibility":
                try:
                    result["candidateRootRunIds"] = _candidates(project, item)
                except (ValueError, TypeError, AttributeError, KeyError):
                    result.update(candidateRootRunIds=[], candidateError="invalid run evidence")
            return dict(result, reason=str(error) if isinstance(error, ValueError) else "invalid evidence")


def _closed(path, result):
    row = sub._read(path) or {}
    _require(row.get("id") == result["id"] and row.get("state") in sub.DONE_STATES, "invalid receipt")
    return dict(result, alreadyClosed=True, done=row["state"] == "done", state=row["state"])
