"""Owner: same-leadreq predecessor verification, dependency-graph acyclicity, and requirement field validators.

Allowed imports: Python standard library, read-only and validation helpers from agent_sub_run and agent_inbox_completion.
Forbidden imports: provider runtimes, worker dispatch, Git mutation, lifecycle writers.
Callers/tests: agent_goal_requirements, agent_inbox_completion, test_agent_goal_requirements.
Verification: python3 -m unittest tests.test_agent_goal_requirements tests.test_agent_inbox_completion.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

LEAD_RE = re.compile(r"leadreq-[A-Za-z0-9-]{1,64}")
RUN_RE = re.compile(r"hqrun-[A-Za-z0-9-]{1,64}")
MAX_REQUIREMENT_ORDER = 99
MAX_LABEL_CHARS = 100
META_KEYS = ("requirementOrder", "label", "dependsOnRunId")
_SECRET_ASSIGN = re.compile(r"(?:TOKEN|SECRET|API_KEY|PASSWORD|PRIVATE_KEY)\s*=", re.IGNORECASE)
_NOT_FINISHED = re.compile(r"^\s*NOT FINISHED\b", re.IGNORECASE)


def require(condition: Any, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def validate_requirement_order(value: Any) -> int:
    require(type(value) is int and 1 <= value <= MAX_REQUIREMENT_ORDER,
            f"requirementOrder must be an integer between 1 and {MAX_REQUIREMENT_ORDER}")
    return value


def validate_label(value: Any) -> str:
    require(isinstance(value, str) and "\x00" not in value, "label must be text without NUL bytes")
    cleaned = " ".join(value.split())
    require(1 <= len(cleaned) <= MAX_LABEL_CHARS, f"label must be 1 to {MAX_LABEL_CHARS} characters")
    require(not _SECRET_ASSIGN.search(cleaned), "label must not contain secret assignments")
    return cleaned


def validate_depends_on(value: Any) -> str:
    require(isinstance(value, str) and RUN_RE.fullmatch(value), "dependsOnRunId must be a valid hqrun-* id")
    return value


def validate_meta_field(key: str, value: Any) -> Any:
    if key == "requirementOrder":
        return validate_requirement_order(value)
    if key == "label":
        return validate_label(value)
    if key == "dependsOnRunId":
        return validate_depends_on(value)
    raise ValueError(f"unsupported metadata key: {key}")


def canonical_hq_dirs(project: Path) -> Path:
    import agent_sub_run as sub
    hq = sub._hq(project)
    for directory in (hq, hq / "sub-requests", hq / "runs", hq / "lead-inbox"):
        if os.path.lexists(directory):
            require(not directory.is_symlink() and directory.is_dir() and directory.resolve() == directory,
                    f"invalid HQ directory: {directory.name}")
    return hq


def inbox_request_rows(project: Path, item: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    import agent_sub_run as sub
    folder = canonical_hq_dirs(project) / "sub-requests"
    rows_by_run: dict[str, dict[str, Any]] = {}
    pending_rows: list[dict[str, Any]] = []
    if not folder.is_dir():
        return rows_by_run, pending_rows
    for path in sorted(folder.glob("subreq-*.json")):
        if path.name.endswith((".failed.json", ".waiting.json")):
            continue
        require(not path.is_symlink(), "invalid sub-request path")
        row = sub._read(path)
        if not row or row.get("inboxId") != item:
            continue
        if path.name.endswith(".processed.json"):
            run = row.get("runId")
            require(isinstance(run, str) and RUN_RE.fullmatch(run) and run not in rows_by_run,
                    "invalid or duplicate processed sub-request")
            rows_by_run[run] = row
        else:
            pending_rows.append(row)
    return rows_by_run, pending_rows


def assert_no_cycles(edges: dict[str, set[str]]) -> None:
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        state[node] = 1
        for dep in edges.get(node, ()):
            require(dep != node and state.get(dep) != 1, "dependency cycle detected")
            if state.get(dep) != 2:
                visit(dep)
        state[node] = 2

    for node in list(edges):
        if state.get(node) != 2:
            visit(node)


def dependency_edges(
    project: Path,
    item: str,
    runs: dict[str, tuple[list[str], Any]],
    rows_by_run: dict[str, dict[str, Any]],
    *,
    pending_rows: list[dict[str, Any]] = (),
    goals_items: list[dict[str, Any]] | None = None,
    include_saved_goals: bool = True,
) -> dict[str, set[str]]:
    import agent_sub_run as sub
    run_to_root = {run: root for root, (chain, _) in runs.items() for run in chain}
    edges: dict[str, set[str]] = {root: set() for root in runs}
    for root, (chain, _) in runs.items():
        for run in chain:
            row = rows_by_run.get(run) or {}
            if "dependsOnRunId" in row:
                dep = validate_depends_on(row["dependsOnRunId"])
                dep_root = run_to_root.get(dep)
                require(dep_root is not None, f"dependsOnRunId {dep} is missing or foreign to {item}")
                require(dep_root != root, "dependency cycle: run cannot depend on its own chain")
                edges[root].add(dep_root)
    for row in pending_rows:
        if "dependsOnRunId" not in row:
            continue
        dep = validate_depends_on(row["dependsOnRunId"])
        dep_root = run_to_root.get(dep)
        require(dep_root is not None, f"dependsOnRunId {dep} is missing or foreign to {item}")
        parent = row.get("previousRunId") or row.get("replacesRunId")
        if isinstance(parent, str) and parent in run_to_root:
            owner_root = run_to_root[parent]
            require(dep_root != owner_root, "dependency cycle: run cannot depend on its own chain")
            edges[owner_root].add(dep_root)
    if goals_items is None and include_saved_goals:
        plan = sub._read(sub._hq(project) / "lead-inbox" / f".{item}.goals.json") or {}
        if plan.get("id") == item and isinstance(plan.get("items"), list):
            goals_items = plan["items"]
    for entry in goals_items or ():
        if not isinstance(entry, dict) or "dependsOnRunId" not in entry:
            continue
        owner_root = entry.get("rootRunId")
        dep = validate_depends_on(entry["dependsOnRunId"])
        dep_root = run_to_root.get(dep)
        require(dep_root is not None, f"dependsOnRunId {dep} is missing or foreign to {item}")
        if isinstance(owner_root, str) and owner_root in edges:
            require(dep_root != owner_root, "dependency cycle: run cannot depend on its own chain")
            edges[owner_root].add(dep_root)
    return edges


def _check_not_finished_text(hq: Path, run: str, status: dict[str, Any]) -> None:
    import agent_sub_run as sub
    summary = status.get("summary")
    if isinstance(summary, str):
        require(not _NOT_FINISHED.match(summary), f"predecessor {run} ended NOT FINISHED")
    final_path = hq / "runs" / run / "final.json"
    if os.path.lexists(final_path):
        require(not final_path.is_symlink() and final_path.resolve() == final_path and final_path.is_file(),
                "invalid predecessor final receipt")
        final_doc = sub._read(final_path)
        require(final_doc is not None, "unreadable predecessor final receipt")
        if final_doc.get("runId") == run and isinstance(final_doc.get("answer"), str):
            require(not _NOT_FINISHED.match(final_doc["answer"]), f"predecessor {run} ended NOT FINISHED")


def _check_no_waiting_permission(hq: Path, run: str) -> None:
    import agent_sub_run as sub
    perm_path = hq / "runs" / run / "permission.json"
    if os.path.lexists(perm_path):
        require(not perm_path.is_symlink() and perm_path.resolve() == perm_path and perm_path.is_file(),
                "invalid predecessor permission file")
        perm = sub._read(perm_path)
        require(perm is not None and perm.get("state") != "waiting", f"predecessor {run} has pending approval")


def _verify_chain_verified_done(
    project: Path,
    item: str,
    dep_root: str,
    chain: list[str],
    rows_by_run: dict[str, dict[str, Any]],
    pending_rows: list[dict[str, Any]],
) -> None:
    import agent_inbox_completion as completion
    import agent_sub_run as sub
    hq = canonical_hq_dirs(project)
    require(bool(chain), f"predecessor {dep_root} has not started yet")
    chain_set = set(chain)
    require(not any(row.get("previousRunId") in chain_set or row.get("replacesRunId") in chain_set
                    for row in pending_rows),
            f"predecessor {dep_root} has a pending follow-up or retry")
    for run in chain:
        require(run in rows_by_run, f"predecessor {run} lacks a processed sub-request receipt")
        require(isinstance(rows_by_run[run].get("approvedMainIntegration", False), bool),
                "invalid main approval on predecessor")
    target = rows_by_run[dep_root].get("targetRepo") or str(project)
    require(isinstance(target, str) and Path(target).is_absolute() and str(Path(target).resolve()) == target,
            "invalid predecessor target")
    previous, last = None, {}
    for run in chain:
        row, status = rows_by_run[run], completion._status(project, run)
        completion._identity(project, item, target, run, status, row)
        require(not (status.get("previousRunId") and status.get("replacesRunId"))
                and (status.get("previousRunId") or status.get("replacesRunId")) == previous
                and status.get("state") in (*completion.RETRY, "done")
                and not os.path.lexists(hq / "sub-requests" / f".{run}.successor"),
                f"unresolved predecessor run {run}")
        if previous:
            require(last.get("continuedBy") == run
                    and (not row.get("replacesRunId") or last.get("state") in completion.RETRY),
                    f"invalid predecessor retry link for {run}")
        previous, last = run, status
    tail = previous
    require(tail is not None and last.get("continuedBy") is None, "incomplete predecessor retry")
    require(last.get("state") == "done", f"predecessor {tail} is not verified done (state: {last.get('state')})")
    require(sub._unverified_closeout(last) is None, f"predecessor {tail} is unverified")
    _check_not_finished_text(hq, tail, last)
    _check_no_waiting_permission(hq, tail)
    deliveries: list[dict[str, Any]] = []
    approval = next((rows_by_run[r] for r in reversed(chain) if rows_by_run[r].get("approvedMainIntegration") is True),
                    None)
    if approval is not None:
        delivery = sub._verified_main_delivery(project, approval, last, tail)
        require(delivery.get("mainRef") == "refs/heads/main", f"predecessor {tail} is not verified on local main")
        deliveries.append({"runId": tail, **delivery})
    receipt = completion._finish(project, Path(target), rows_by_run[tail], last, deliveries)
    require(not receipt.get("missed_gates"), f"predecessor {tail} has missed gates")


def verify_predecessor(
    project: Path,
    item: str,
    depends_on: str,
    *,
    exclude_root: str | None = None,
    extra_edges: dict[str, set[str]] | None = None,
    include_saved_goals: bool = True,
) -> str:
    """Verify same-leadreq predecessor chain is strictly verified done with no cycles; return predecessor rootRunId."""
    import agent_sub_run as sub
    require(isinstance(item, str) and LEAD_RE.fullmatch(item), "invalid inbox id")
    dep = validate_depends_on(depends_on)
    canonical_hq_dirs(project)
    runs = sub._sub_runs_for(project, item)
    match = next(((root, chain) for root, (chain, _) in runs.items() if chain and dep in chain), None)
    require(match is not None, f"predecessor {dep} is missing or does not belong to {item}")
    dep_root, chain = match
    require(exclude_root is None or dep_root != exclude_root, "dependency cycle: run cannot depend on its own chain")
    rows_by_run, pending_rows = inbox_request_rows(project, item)
    _verify_chain_verified_done(project, item, dep_root, chain, rows_by_run, pending_rows)
    edges = dependency_edges(project, item, runs, rows_by_run, pending_rows=pending_rows,
                             include_saved_goals=include_saved_goals)
    if exclude_root is not None:
        edges.setdefault(exclude_root, set()).add(dep_root)
    if extra_edges:
        for owner, deps in extra_edges.items():
            edges.setdefault(owner, set()).update(deps)
    assert_no_cycles(edges)
    return dep_root
