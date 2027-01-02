"""Owner: sequential requirement CLI specs, retry metadata preservation, and goals.items assembly/validation.

Allowed imports: Python standard library, agent_goal_dependencies, and read-only helpers from agent_sub_run.
Forbidden imports: provider runtimes, worker dispatch, Git mutation, lifecycle writers.
Callers/tests: agent_sub_run, agent_inbox_completion, test_agent_goal_requirements, test_agent_inbox_completion.
Verification: python3 -m unittest tests.test_agent_goal_requirements tests.test_agent_inbox_completion.
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from typing import Any

from agent_goal_dependencies import (
    LEAD_RE,
    META_KEYS,
    RUN_RE,
    assert_no_cycles,
    canonical_hq_dirs,
    dependency_edges,
    inbox_request_rows,
    require,
    validate_meta_field,
    verify_predecessor,
)

ITEM_KEYS = frozenset({"rootRunId", *META_KEYS})


def normalize_request_meta(
    inbox_id: str | None,
    *,
    requirement_order: int | None = None,
    label: str | None = None,
    depends_on: str | None = None,
) -> dict[str, Any]:
    raw = {"requirementOrder": requirement_order, "label": label, "dependsOnRunId": depends_on}
    present = {key: value for key, value in raw.items() if value is not None}
    if not present:
        return {}
    require(isinstance(inbox_id, str) and LEAD_RE.fullmatch(inbox_id),
            "--requirement-order, --label, and --depends-on require a valid --for leadreq-* inbox id")
    return {key: validate_meta_field(key, value) for key, value in present.items()}


def attach_request_meta(
    request: dict[str, Any],
    inbox_id: str | None,
    *,
    requirement_order: int | None = None,
    label: str | None = None,
    depends_on: str | None = None,
    emit: Any = None,
) -> None:
    meta = normalize_request_meta(inbox_id, requirement_order=requirement_order, label=label, depends_on=depends_on)
    if meta:
        require(not (emit and "dependsOnRunId" in meta), "--depends-on cannot be used with emit")
        request.update(meta)


def chain_meta(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Collect latest explicit non-authority requirement metadata across a run chain (oldest first)."""
    meta: dict[str, Any] = {}
    for row in records:
        for key in META_KEYS:
            if key in row:
                meta[key] = validate_meta_field(key, row[key])
    return meta


def merge_inherited_meta(request: dict[str, Any], records: list[dict[str, Any]]) -> None:
    """Preserve non-authority requirement metadata from prior chain records when not explicitly overridden."""
    inherited = chain_meta(records)
    for key in META_KEYS:
        if key not in request and key in inherited:
            request[key] = inherited[key]


class GoalSpecAction(argparse.Action):
    """Preserve exact CLI order of --root and per-root --requirement-order/--label/--depends-on."""

    def __call__(self, parser, namespace, values, option_string=None):
        specs = getattr(namespace, "_goal_specs", None)
        if specs is None:
            specs = []
            setattr(namespace, "_goal_specs", specs)
        specs.append((self.dest, values))
        if self.dest == "root":
            roots = getattr(namespace, "root", None)
            if roots is None:
                roots = []
                setattr(namespace, "root", roots)
            roots.append(values)


def parse_goal_cli_specs(specs: list[tuple[str, Any]], roots: list[str]) -> dict[str, dict[str, Any]]:
    require(len(set(roots)) == len(roots) and all(isinstance(r, str) and RUN_RE.fullmatch(r) for r in roots),
            "invalid roots")
    per_root: dict[str, dict[str, Any]] = {root: {} for root in roots}
    if not specs:
        return per_root
    dest_to_key = {"requirement_order": "requirementOrder", "label": "label", "depends_on": "dependsOnRunId"}
    leading: dict[str, Any] = {}
    had_leading = False
    current_root: str | None = None
    seen_roots = 0
    for dest, raw in specs:
        if dest == "root":
            if had_leading and seen_roots >= 1:
                raise ValueError("--requirement-order/--label/--depends-on must follow the --root they describe "
                                 "when multiple --root values are given")
            current_root = raw
            seen_roots += 1
            if leading and seen_roots == 1:
                per_root[current_root].update(leading)
                leading.clear()
            continue
        key = dest_to_key[dest]
        validated = validate_meta_field(key, raw)
        target = leading if current_root is None else per_root[current_root]
        require(key not in target, f"duplicate {key} for {current_root or 'goal'}")
        target[key] = validated
        if current_root is None:
            had_leading = True
    if leading:
        require(len(roots) == 1, "--requirement-order/--label/--depends-on requires a --root")
        per_root[roots[0]].update(leading)
    for root, meta in per_root.items():
        if meta.get("dependsOnRunId") == root:
            raise ValueError("dependency cycle: run cannot depend on itself")
    return per_root


def _reject_foreign_roots(project: Path, item: str, roots: list[str]) -> None:
    import agent_sub_run as sub
    hq = canonical_hq_dirs(project)
    for root in roots:
        status = sub._read(hq / "runs" / root / "status.json")
        if status and status.get("inboxId") not in (None, item):
            raise ValueError(f"root {root} belongs to another request")
    folder = hq / "sub-requests"
    if folder.is_dir():
        root_set = set(roots)
        for path in folder.glob("subreq-*.processed.json"):
            row = sub._read(path) or {}
            if row.get("runId") in root_set and row.get("inboxId") != item:
                raise ValueError(f"root {row['runId']} belongs to another request")


def _prior_goal_items(plan_path: Path, item: str, allowed_roots: set[str]) -> dict[str, dict[str, Any]]:
    import agent_sub_run as sub
    prior = sub._read(plan_path) or {}
    if prior.get("id") != item or not isinstance(prior.get("items"), list):
        return {}
    by_root: dict[str, dict[str, Any]] = {}
    for entry in prior["items"]:
        if not isinstance(entry, dict):
            continue
        root = entry.get("rootRunId")
        if not isinstance(root, str) or root not in allowed_roots:
            continue
        by_root[root] = {key: validate_meta_field(key, entry[key]) for key in META_KEYS if key in entry}
    return by_root


def build_goal_plan(project: Path, item: str, plan_path: Path, args: Any) -> dict[str, Any]:
    """Validate and build .<id>.goals.json preserving explicit per-root metadata without arbitrary matching."""
    import agent_sub_run as sub
    require(isinstance(item, str) and LEAD_RE.fullmatch(item), "invalid inbox id")
    require(not args.complete or args.root, "name every independent root")
    cli_by_root = parse_goal_cli_specs(getattr(args, "_goal_specs", []), list(args.root))
    _reject_foreign_roots(project, item, list(args.root))
    runs = sub._sub_runs_for(project, item)
    rows_by_run, _ = inbox_request_rows(project, item)
    for root, meta in cli_by_root.items():
        if meta:
            require(root in runs and bool(runs[root][0]), f"root {root} is missing or not an original root of {item}")
    prior_by_root = _prior_goal_items(plan_path, item, set(args.root))
    items: list[dict[str, Any]] = []
    for root in args.root:
        chain_records = [rows_by_run[r] for r in runs[root][0] if r in rows_by_run] if root in runs else []
        sub_meta, prior_meta, cli_meta = chain_meta(chain_records), prior_by_root.get(root, {}), cli_by_root.get(root, {})
        entry: dict[str, Any] = {"rootRunId": root}
        for key in META_KEYS:
            for source in (cli_meta, prior_meta, sub_meta):
                if key in source:
                    entry[key] = source[key]
                    break
        items.append(entry)
    run_to_root = {run: root for root, (chain, _) in runs.items() for run in chain}
    planned_edges: dict[str, set[str]] = {}
    for entry in items:
        if "dependsOnRunId" in entry:
            dep = entry["dependsOnRunId"]
            dep_root = run_to_root.get(dep)
            require(dep_root is not None, f"predecessor {dep} is missing or does not belong to {item}")
            planned_edges.setdefault(entry["rootRunId"], set()).add(dep_root)
    for entry in items:
        if "dependsOnRunId" in entry:
            dep_root = verify_predecessor(
                project, item, entry["dependsOnRunId"],
                exclude_root=entry["rootRunId"], extra_edges=planned_edges, include_saved_goals=False,
            )
            if args.complete:
                require(dep_root in args.root, f"dependsOnRunId root {dep_root} must be included in --root")
    goals: dict[str, Any] = {
        "id": item, "rootRunIds": list(args.root),
        "complete": bool(args.complete), "morePlanned": bool(args.more_planned),
    }
    if any(len(entry) > 1 for entry in items):
        goals["items"] = items
    goals["inboxSha256"] = hashlib.sha256((plan_path.parent / f"{item}.json").read_bytes()).hexdigest()
    return goals


def _validate_goals_items_shape(goals: dict[str, Any], roots: list[str]) -> list[dict[str, Any]]:
    if "items" not in goals:
        return []
    raw_items = goals["items"]
    require(isinstance(raw_items, list), "invalid goals items")
    seen: set[str] = set()
    root_set = set(roots)
    validated: list[dict[str, Any]] = []
    for entry in raw_items:
        require(isinstance(entry, dict) and set(entry) <= ITEM_KEYS and "rootRunId" in entry, "invalid goals item entry")
        root = entry["rootRunId"]
        require(isinstance(root, str) and RUN_RE.fullmatch(root) and root in root_set and root not in seen,
                "goals item root mismatch")
        seen.add(root)
        for key in META_KEYS:
            if key in entry:
                validate_meta_field(key, entry[key])
        validated.append(entry)
    return validated


def verify_goals_metadata(
    project: Path, item: str, goals: dict[str, Any], runs: dict[str, tuple[list[str], Any]],
    *, revalidated: str | None = None,
) -> None:
    """Strict verification of goals.items and sub-request requirement/dependency metadata at eligibility/auto-done."""
    rows_by_run, pending_rows = inbox_request_rows(project, item)
    for row in rows_by_run.values():
        for key in META_KEYS:
            if key in row:
                validate_meta_field(key, row[key])
    items = _validate_goals_items_shape(goals, list(goals.get("rootRunIds") or []))
    edges = dependency_edges(project, item, runs, rows_by_run, pending_rows=pending_rows,
                             goals_items=items, include_saved_goals=False)
    assert_no_cycles(edges)
    dep_pairs = [(root, row["dependsOnRunId"]) for root, (chain, _) in runs.items()
                 for run in chain for row in (rows_by_run.get(run) or {},) if "dependsOnRunId" in row]
    dep_pairs.extend((entry["rootRunId"], entry["dependsOnRunId"]) for entry in items if "dependsOnRunId" in entry)
    for owner_root, dep in dep_pairs:
        dep_root = verify_predecessor(project, item, dep, exclude_root=owner_root,
                                      extra_edges=edges, include_saved_goals=False)
        require(dep_root != revalidated, f"predecessor {dep_root} was not verified before dependent execution")


def verify_inbox_dependencies(
    project: Path, item: str, runs: dict[str, tuple[list[str], Any]], *, accepted: str = "",
) -> None:
    """Validate recorded metadata and dependency graph acyclicity/ownership during manual inbox-done."""
    import agent_sub_run as sub
    if not isinstance(item, str) or not LEAD_RE.fullmatch(item):
        return
    rows_by_run, pending_rows = inbox_request_rows(project, item)
    has_meta = any(any(key in row for key in META_KEYS) for row in (*rows_by_run.values(), *pending_rows))
    plan = sub._read(sub._hq(project) / "lead-inbox" / f".{item}.goals.json") or {}
    goals_items = None
    if plan.get("id") == item and "items" in plan:
        has_meta = True
        goals_items = _validate_goals_items_shape(plan, list(plan.get("rootRunIds") or []))
    if not has_meta:
        return
    for row in (*rows_by_run.values(), *pending_rows):
        for key in META_KEYS:
            if key in row:
                validate_meta_field(key, row[key])
    edges = dependency_edges(project, item, runs, rows_by_run, pending_rows=pending_rows,
                             goals_items=goals_items, include_saved_goals=False)
    assert_no_cycles(edges)
    if accepted:
        return
    for root, (chain, _) in runs.items():
        for run in chain:
            if "dependsOnRunId" in (row := rows_by_run.get(run) or {}):
                verify_predecessor(project, item, row["dependsOnRunId"], exclude_root=root,
                                   extra_edges=edges, include_saved_goals=False)
    for entry in goals_items or ():
        if "dependsOnRunId" in entry:
            verify_predecessor(project, item, entry["dependsOnRunId"], exclude_root=entry["rootRunId"],
                               extra_edges=edges, include_saved_goals=False)
