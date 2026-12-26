"""Read-only content-free status and run-efficiency trend API for Moru Core."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Iterable
import uuid

from agent_state_read import events_path, registry_path, scheduler_path, read_json_object
from agent_state_lock import project_state_lock, state_lock
from agent_os_api import api_contract_manifest, runtime_adapter_catalog
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


API_VERSION = 2
DEFAULT_SPILL_DB = Path.home() / "Library" / "Application Support" / "Spill" / "token-metering" / "events.sqlite3"
DEFAULT_CODEX_DB = Path.home() / ".codex" / "state_5.sqlite"


def status_snapshot(project: Path) -> dict[str, Any]:
    project = project.resolve()
    captured_at = datetime.now(timezone.utc).isoformat()
    with project_state_lock(project):
        with state_lock(registry_path(project)):
            registry = read_json_object(registry_path(project))
        with state_lock(scheduler_path(project)):
            scheduler = read_json_object(scheduler_path(project))
        with state_lock(events_path(project)):
            events_payload = read_json_object(events_path(project))
    runs = registry.get("runs") if isinstance(registry.get("runs"), list) else []
    tasks = scheduler.get("tasks") if isinstance(scheduler.get("tasks"), list) else []
    events = events_payload.get("events") if isinstance(events_payload.get("events"), list) else []
    task_counts: dict[str, int] = {}
    for task in tasks:
        state = str(task.get("state") or "unknown")
        task_counts[state] = task_counts.get(state, 0) + 1
    event_counts: dict[str, int] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        event_type = str(event.get("event_type") or "unknown")
        event_counts[event_type] = event_counts.get(event_type, 0) + 1
    active_runs = sum(run.get("state") in {"running", "paused"} for run in runs if isinstance(run, dict))
    if len(runs) <= 16_384 and len(tasks) <= 16_384 and len(events) <= 16_384:
        reply = NativeProbe.request("--completion-probe", "os-status-snapshot-rollup", {
            "run_states": [r.get("state") if isinstance(r.get("state"), str) else None for r in runs if isinstance(r, dict)],
            "task_states": [str(t.get("state")) if t.get("state") else None for t in tasks],
            "event_types": [str(e.get("event_type")) if e.get("event_type") else None for e in events if isinstance(e, dict)],
        })
        if (
            isinstance(reply, dict) and set(reply) == {"active_runs", "task_counts", "event_counts"}
            and reply["active_runs"] == active_runs and type(reply["active_runs"]) is int
            and reply["task_counts"] == task_counts and reply["event_counts"] == event_counts
        ):
            active_runs, task_counts, event_counts = reply["active_runs"], reply["task_counts"], reply["event_counts"]
    return {
        "api_version": API_VERSION, "snapshot_id": uuid.uuid4().hex, "captured_at": captured_at,
        "consistency": "project-state-lock", "api_contract": api_contract_manifest(),
        "runtime_adapters": runtime_adapter_catalog(),
        "active_runs": active_runs,
        "task_counts": task_counts, "events": event_counts,
        "registry_present": registry_path(project).exists(), "scheduler_present": scheduler_path(project).exists(),
    }


def discover_governed_projects(workspace_root: Path | None = None) -> list[Path]:
    """Return local git repositories under ``workspace_root`` that contain ``.moru`` state."""
    root = (workspace_root or (Path.home() / "git")).expanduser().resolve()
    if NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "status-trend-projects", {"root": str(root)})
        if (result is not None and set(result) == {"projects"} and type(result["projects"]) is list
                and all(type(path) is str and Path(path).is_absolute() for path in result["projects"])):
            return [Path(path) for path in result["projects"]]
    return _discover_governed_projects_reference(root)


def _discover_governed_projects_reference(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return [
        c.resolve() for c in ordered_paths(root)
        if c.is_dir() and ((project_state_dir_target(c) / "runs").is_dir() or (project_state_dir_target(c) / "run-registry.json").is_file())
    ]


def efficiency_trend_snapshot(
    projects: Iterable[Path], *, spill_db: Path | None = None, codex_db: Path | None = None, month: str = ""
) -> dict[str, Any]:
    """Build a content-free cohort and rolling trend summary across Moru runs."""
    resolved_projects = [Path(project).expanduser().resolve() for project in projects]
    spill_db = (spill_db or DEFAULT_SPILL_DB).expanduser()
    codex_db = (codex_db or DEFAULT_CODEX_DB).expanduser()
    month = month.strip()
    if NativeProbe.available() and spill_db.is_absolute() and codex_db.is_absolute():
        # Keep run identifiers and individual events inside the local reader.
        summary = NativeProbe.request("--completion-probe", "status-trend-snapshot", {
            "projects": list(map(str, resolved_projects)), "month": month,
            "spill_db": str(spill_db), "codex_db": str(codex_db),
        })
        if _valid_trend_snapshot(summary, month, len(resolved_projects)):
            return {"captured_at": datetime.now(timezone.utc).isoformat(), **summary}
    raw_runs = _collect_runs(resolved_projects)
    session_ids = {run["session_id"] for run in raw_runs if run["session_id"]}
    codex_threads = _load_codex_threads(codex_db, session_ids)
    spill_ids = {run["spill_run_id"] for run in raw_runs if run["spill_run_id"]}
    spill_events = _load_spill_events(spill_db, spill_ids)
    bound_runs = _bind_run_metrics(raw_runs, spill_events, codex_threads, month=month)
    summary = _native_trend_report(bound_runs, month, len(resolved_projects))
    if summary is None:
        summary = _trend_report_reference(bound_runs, month, len(resolved_projects))
    return {"captured_at": datetime.now(timezone.utc).isoformat(), **summary}


_TREND_GROUP_FIELDS = ("runtime", "model", "reasoning_effort", "same_work_mode", "route",
                       "period_bucket", "state", "turns", "weighted_tokens", "reasoning_tokens",
                       "required_docs_count", "reused_gate_count")
_TREND_GROUP_KEYS = {"cohorts", "route_cohorts", "period_trends"}
_TREND_REPORT_KEYS = _TREND_GROUP_KEYS | {
    "schema_version", "month_filter", "project_count", "total_runs", "session_bound_runs",
    "spill_matched_runs", "binding_coverage_ratio", "fresh_runs", "continuation_runs",
}


def _valid_trend_snapshot(report: dict | None, month: str, project_count: int) -> bool:
    if type(report) is not dict or set(report) != _TREND_REPORT_KEYS:
        return False
    counts = _TREND_REPORT_KEYS - _TREND_GROUP_KEYS - {"month_filter", "binding_coverage_ratio"}
    if (any(type(report[key]) is not int or report[key] < 0 for key in counts)
            or report["schema_version"] != 1 or report["project_count"] != project_count
            or report["month_filter"] != (month or "all")
            or type(report["binding_coverage_ratio"]) not in (float, int)
            or not 0 <= report["binding_coverage_ratio"] <= 1):
        return False
    # A mismatched reader must not expose extra fields inside aggregate rows.
    cohort = {"runtime", "model", "reasoning_effort", "same_work_mode"}
    groups = {"cohorts": cohort, "period_trends": cohort | {"period"}, "route_cohorts": {"route", "same_work_mode"}}
    metrics = {"run_count", "completed_runs", "turns_p50", "turns_p90", "turns_mean",
               "weighted_tokens_m_p50", "weighted_tokens_m_p90", "weighted_tokens_m_mean",
               "avg_required_docs", "avg_reused_gates", "reasoning_tokens_per_turn"}
    for group, labels in groups.items():
        rows = report[group]
        if type(rows) is not list or not all(
            type(row) is dict and set(row) == labels | metrics and all(type(row[k]) is str for k in labels)
            and all(type(row[k]) in (int, float) for k in metrics) for row in rows
        ):
            return False
    return True


def _native_trend_report(bound_runs: list[dict[str, Any]], month: str, project_count: int) -> dict | None:
    if not NativeProbe.available():
        return None
    runs = [
        {**{key: run[key] for key in (_TREND_GROUP_FIELDS if run["turns"] > 0 else ("turns", "same_work_mode"))},
         "session_bound": bool(run["runtime"] and run["session_id"])}
        for run in bound_runs
    ]
    summary = NativeProbe.request("--completion-probe", "status-trend-report", {
        "runs": runs, "month": month, "project_count": project_count,
    })
    if (summary is not None and set(summary) == _TREND_REPORT_KEYS
            and all(type(summary[key]) is list for key in _TREND_GROUP_KEYS)):
        return summary
    return None


def _trend_report_reference(bound_runs: list[dict[str, Any]], month: str, project_count: int) -> dict[str, Any]:

    matched = [run for run in bound_runs if run["turns"] > 0]
    groups = _trend_groups(matched)
    session_bound = [run for run in bound_runs if run["runtime"] and run["session_id"]]
    return {
        "schema_version": 1, "month_filter": month or "all", "project_count": project_count,
        "total_runs": len(bound_runs), "session_bound_runs": len(session_bound),
        "spill_matched_runs": len(matched),
        "binding_coverage_ratio": round(len(matched) / len(session_bound), 4) if session_bound else 0.0,
        "fresh_runs": sum(1 for run in matched if run["same_work_mode"] == "fresh"),
        "continuation_runs": sum(1 for run in matched if run["same_work_mode"] == "continuation"),
        **groups,
    }


def _trend_groups(matched: list[dict[str, Any]]) -> dict[str, Any]:
    if matched and NativeProbe.available():
        # Exclude paths, session IDs and unrelated source record fields.
        selected = [{field: run[field] for field in _TREND_GROUP_FIELDS} for run in matched]
        result = NativeProbe.request("--completion-probe", "status-trend-groups", {"matched": selected})
        if (result is not None and set(result) == _TREND_GROUP_KEYS
                and all(type(value) is list for value in result.values())):
            return result
    return _trend_groups_reference(matched)


def _trend_groups_reference(matched: list[dict[str, Any]]) -> dict[str, Any]:
    cohort_groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    route_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    period_groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)

    for run in matched:
        cohort_key = (run["runtime"], run["model"], run["reasoning_effort"], run["same_work_mode"])
        cohort_groups[cohort_key].append(run)
        route_groups[(run["route"], run["same_work_mode"])].append(run)
        period_groups[(run["period_bucket"], *cohort_key)].append(run)

    cohorts = [
        {"runtime": k[0], "model": k[1], "reasoning_effort": k[2], "same_work_mode": k[3], **_summarize_runs(v)}
        for k, v in sorted(cohort_groups.items(), key=lambda item: (-len(item[1]), item[0]))
    ]
    route_cohorts = [
        {"route": k[0], "same_work_mode": k[1], **_summarize_runs(v)}
        for k, v in sorted(route_groups.items(), key=lambda item: (-len(item[1]), item[0]))
    ]
    periods = [
        {"period": k[0], "runtime": k[1], "model": k[2], "reasoning_effort": k[3], "same_work_mode": k[4], **_summarize_runs(v)}
        for k, v in sorted(period_groups.items(), key=lambda item: (item[0][0], -len(item[1])))
    ]
    return {"cohorts": cohorts, "route_cohorts": route_cohorts, "period_trends": periods}


def _trend_run_sources_reference(state_dir: Path) -> Iterable[tuple]:
    reg_runs = read_json_object(state_dir / "run-registry.json").get("runs")
    reg_by_id = {str(i.get("run_id")): i for i in (reg_runs if isinstance(reg_runs, list) else []) if isinstance(i, dict) and i.get("run_id")}
    runs_dir = state_dir / "runs"
    if not runs_dir.is_dir():
        return
    for run_dir in ordered_paths(runs_dir):
        preflight_path = run_dir / "preflight.json"
        preflight = read_json_object(preflight_path) if preflight_path.is_file() else {}
        if preflight:
            route = preflight.get("route")
            docs = route.get("required_docs") if isinstance(route, dict) else None
            yield (run_dir.name, reg_by_id.get(run_dir.name) or {}, preflight,
                   len(docs) if isinstance(docs, list) else 0, run_dir / "gate-evidence.json")


def _trend_run_sources(state_dir: Path) -> Iterable[tuple | list]:
    if NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "status-trend-run-files", {"state_dir": str(state_dir)})
        if result is not None and set(result) == {"runs"} and type(result["runs"]) is list:
            rows = result["runs"]
            if all(type(row) is list and len(row) == 5
                   and tuple(map(type, row)) == (str, dict, dict, int, int) for row in rows):
                return rows
    return _trend_run_sources_reference(state_dir)


_METADATA_TEXT = ("run_id", "work_id", "runtime", "session_id", "spill_run_id", "stamped_model",
                  "stamped_effort", "route", "state", "same_work_mode", "started_at", "settled_at")
_METADATA_COUNTS = ("resume_generation", "required_docs_count", "reused_gate_count")
_METADATA_KEYS = frozenset((*_METADATA_TEXT, *_METADATA_COUNTS))


def _valid_metadata(rows: object) -> bool:
    if type(rows) is not list or len(rows) > 4096:
        return False
    previous = ""
    for row in rows:
        if (type(row) is not dict or row.keys() != _METADATA_KEYS
                or any(type(row[key]) is not str for key in _METADATA_TEXT)
                or any(type(row[key]) is not int for key in _METADATA_COUNTS)
                or row["required_docs_count"] < 0 or row["reused_gate_count"] < 0
                or row["run_id"] <= previous or not _ROUTE_TOKEN_RE.fullmatch(row["route"])
                or row["same_work_mode"] not in ("fresh", "continuation")):
            return False
        previous = row["run_id"]
    return True


def _metadata_groups(states: list[str]) -> list | None:
    reply = NativeProbe.request("--completion-probe", "status-trend-metadata", {"state_dirs": states})
    groups = reply["groups"] if type(reply) is dict and set(reply) == {"groups"} else None
    if type(groups) is not list or len(groups) != len(states):
        return None
    # Check the whole sequence before using any slot. Aliases can resolve to the same state directory.
    for index, group in enumerate(groups):
        if (type(group) is not dict or set(group) != {"index", "state_dir", "runs"}
                or type(group["index"]) is not int or group["index"] != index
                or group["state_dir"] != states[index]):
            return None
    return [group["runs"] for group in groups]


def _collect_runs(projects: list[Path]) -> list[dict[str, Any]]:
    if not NativeProbe.available():
        return _collect_runs_reference(projects)
    collected = []
    grouped = True
    for offset in range(0, len(projects), 8):
        batch = projects[offset:offset + 8]
        states = [str(project_state_dir_target(project)) for project in batch]
        groups = None
        if grouped and len(batch) > 1:
            groups = _metadata_groups(states)
            grouped = groups is not None  # Only one unsupported request per snapshot.
        for index, project in enumerate(batch):
            if groups is None:
                reply = NativeProbe.request("--completion-probe", "status-trend-metadata", {"state_dir": states[index]})
                rows = reply["runs"] if type(reply) is dict and set(reply) == {"runs"} else None
            else:
                rows = groups[index]
            if _valid_metadata(rows):
                collected.extend(rows)
            else:
                collected.extend(_collect_runs_reference([project]))
    return collected


def _collect_runs_reference(projects: list[Path]) -> list[dict[str, Any]]:
    import hashlib

    collected: list[dict[str, Any]] = []
    for project in projects:
        for run_name, reg, preflight, docs_count, gates in _trend_run_sources(project_state_dir_target(project)):
            session = preflight.get("runtime_session") if isinstance(preflight.get("runtime_session"), dict) else {}
            runtime, session_id = str(session.get("runtime") or "").strip().lower(), str(session.get("session_id") or "").strip()
            if runtime == "agy":
                runtime = "antigravity"
            norm_start = _utc_iso(reg.get("started_at") or preflight.get("timestamp"))
            if not norm_start:
                continue
            work = preflight.get("work") if isinstance(preflight.get("work"), dict) else {}
            resume_gen = _safe_int(reg.get("resume_generation") or session.get("resume_generation"))
            is_cont = bool(str(work.get("previous_action") or "").strip()) or resume_gen > 0
            route_obj = preflight.get("route") if isinstance(preflight.get("route"), dict) else {}
            spill_id = ("run_" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24] if runtime in {"codex", "antigravity"} else session_id) if (runtime and session_id) else ""
            collected.append({
                "run_id": run_name, "work_id": str(work.get("id") or run_name),
                "runtime": runtime, "session_id": session_id, "spill_run_id": spill_id,
                "stamped_model": str(session.get("model") or "").strip(),
                "stamped_effort": str(session.get("reasoning_effort") or "").strip().lower(),
                "route": _extract_route_name(reg, preflight, route_obj), "state": str(reg.get("state") or "unknown"),
                "same_work_mode": "continuation" if is_cont else "fresh",
                "resume_generation": resume_gen, "required_docs_count": docs_count,
                "reused_gate_count": _count_reused_gates(gates) if isinstance(gates, Path) else gates,
                "started_at": norm_start,
                "settled_at": _utc_iso(reg.get("updated_at")) if str(reg.get("state") or "") in _SETTLED_STATES else "",
            })
    return collected


_ROUTE_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]{1,32}$")
# A settled run's registry `updated_at` is when it finished or was cancelled.
_SETTLED_STATES = frozenset({"completed", "cancelled"})


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _utc_iso(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).isoformat()
    except ValueError:
        return text


def _trend_helper_reply(payload: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    reply = NativeProbe.request("--completion-probe", "os-status-trend-helpers", payload)
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[k]) is type(expected[k]) for k in expected)
    ):
        return reply
    return expected


def _extract_route_name(reg: dict[str, Any], preflight: dict[str, Any], route_obj: dict[str, Any]) -> str:
    expected = "unknown"
    for candidate in (reg.get("command"), route_obj.get("command"), route_obj.get("workflow_command")):
        if isinstance(candidate, str) and _ROUTE_TOKEN_RE.match(candidate.strip()):
            expected = candidate.strip()
            break
    rc = preflight.get("route_command")
    argv = rc.get("command") if isinstance(rc, dict) else None
    if expected == "unknown" and isinstance(argv, list) and len(argv) >= 4 and argv[2] == "route" and isinstance(argv[3], str) and _ROUTE_TOKEN_RE.match(argv[3].strip()):
        expected = argv[3].strip()
    proj_argv = argv[:4] if isinstance(argv, list) and all(isinstance(x, (str, int, float, bool, type(None))) for x in argv[:4]) else None
    return _trend_helper_reply({
        "kind": "extract_route_name",
        "reg_command": reg.get("command") if isinstance(reg.get("command"), (str, int, float, bool, list, dict, type(None))) else None,
        "route_command": route_obj.get("command") if isinstance(route_obj.get("command"), (str, int, float, bool, list, dict, type(None))) else None,
        "workflow_command": route_obj.get("workflow_command") if isinstance(route_obj.get("workflow_command"), (str, int, float, bool, list, dict, type(None))) else None,
        "route_argv": proj_argv,
    }, {"route": expected})["route"]


def _count_reused_gates(gate_evidence_path: Path) -> int:
    entries = read_json_object(gate_evidence_path).get("entries") if gate_evidence_path.is_file() else None
    if not isinstance(entries, list):
        return 0
    expected = sum(
        1 for e in entries if isinstance(e, dict) and (
            bool(e.get("reused")) or str(e.get("source") or "").strip().lower() in {"reuse", "reused"} or isinstance(e.get("reuse_provenance"), dict)
        )
    )
    if len(entries) <= 1024:
        proj = [
            {"reused": bool(e.get("reused")), "source": e.get("source") if isinstance(e.get("source"), str) else None,
             "reuse_provenance": {} if isinstance(e.get("reuse_provenance"), dict) else None}
            if isinstance(e, dict) else None for e in entries
        ]
        return _trend_helper_reply({"kind": "count_reused_gates", "entries": proj}, {"count": expected})["count"]
    return expected


def _native_trend_db_rows(dataset: str, path: Path, ids: set[str]) -> list | None:
    if not NativeProbe.available():
        return None
    operation = "status-trend-db-utc" if dataset == "spill" else "status-trend-db"
    result = NativeProbe.request("--completion-probe", operation, {
        "dataset": dataset, "path": str(path), "ids": sorted(ids),
    })
    if result is None or set(result) != {"rows"} or type(result["rows"]) is not list:
        return None
    rows = result["rows"]
    width = 3 if dataset == "codex" else 6
    for row in rows:
        if (type(row) is not list or len(row) != width
                or any(type(value) is not str for value in row[:3]) or row[0] not in ids):
            return None
        if width == 6 and (type(row[3]) not in (int, float) or any(type(value) is not int for value in row[4:])):
            return None
    return rows


def _load_codex_threads(codex_db: Path, session_ids: set[str]) -> dict[str, tuple[str, str]]:
    if not session_ids or not codex_db.is_file():
        return {}
    rows = _native_trend_db_rows("codex", codex_db, session_ids)
    if rows is None:
        import sqlite3

        try:
            with closing(sqlite3.connect(f"file:{codex_db}?mode=ro", uri=True)) as conn:
                rows = conn.execute("SELECT id, COALESCE(model, ''), COALESCE(reasoning_effort, '') FROM threads").fetchall()
        except sqlite3.Error:
            return {}
    return {str(r[0]): (str(r[1]).strip(), str(r[2]).strip().lower() or "unknown")
            for r in rows if r and r[0] and str(r[0]) in session_ids}


def _load_spill_events(spill_db: Path, spill_run_ids: set[str]) -> dict[str, list[tuple[str, str, float, int, int]]]:
    if not spill_db.is_file() or not spill_run_ids:
        return {}
    by_run: dict[str, list[tuple[str, str, float, int, int]]] = defaultdict(list)
    rows = _native_trend_db_rows("spill", spill_db, spill_run_ids)
    normalized = rows is not None
    if rows is None:
        import sqlite3

        try:
            with closing(sqlite3.connect(f"file:{spill_db}?mode=ro", uri=True)) as conn:
                rows = conn.execute(
                    "SELECT run_id, created_at, COALESCE(model, ''), "
                    "(COALESCE(accounting_uncached_input_tokens, 0)*1.0 + COALESCE(accounting_cache_creation_input_tokens, 0)*1.25 + "
                    "COALESCE(accounting_cache_read_input_tokens, 0)*0.1 + COALESCE(output_tokens, 0)*1.0), "
                    "COALESCE(total_tokens, 0), COALESCE(accounting_reasoning_output_tokens, 0) "
                    "FROM token_usage_events WHERE run_id IS NOT NULL"
                ).fetchall()
        except sqlite3.Error:
            return {}
    for run_id, created_at, model, weighted, total, reasoning in rows:
        if str(run_id or "") in spill_run_ids:
            norm_ts = created_at if normalized else _utc_iso(created_at)
            if norm_ts:
                by_run[str(run_id)].append((norm_ts, str(model or "").strip(), float(weighted or 0.0), int(total or 0), int(reasoning or 0)))
    for key in by_run:
        by_run[key].sort(key=lambda item: item[0])
    return by_run


def _bind_run_metrics(
    runs: list[dict[str, Any]], spill_events: dict[str, list[tuple[str, str, float, int, int]]],
    codex_threads: dict[str, tuple[str, str]], *, month: str
) -> list[dict[str, Any]]:
    if runs and NativeProbe.available():
        sessions, spills, projected, events, threads = {}, {}, [], {}, {}
        for index, run in enumerate(runs):
            session, spill = run["session_id"], run["spill_run_id"]
            session_key = sessions.setdefault(session, str(len(sessions))) if session else ""
            spill_key = spills.setdefault(spill, str(len(spills))) if spill else ""
            projected.append({key: run.get(key, "") for key in (
                "runtime", "started_at", "settled_at", "stamped_model", "stamped_effort",
            )} | {"index": index, "session_id": session_key, "spill_run_id": spill_key})
            if spill_key not in events and spill in spill_events:
                events[spill_key] = spill_events[spill]
            if session in codex_threads:
                threads[session_key] = codex_threads[session]
        result = NativeProbe.request("--completion-probe", "status-trend-binding", {
            "runs": projected, "spill_events": events, "codex_threads": threads, "month": month,
        })
        fields = ("model", "reasoning_effort", "period_bucket", "turns", "weighted_tokens",
                  "raw_tokens", "reasoning_tokens")
        if result is not None and type(result.get("runs")) is list:
            rows = result["runs"]
            expected = {index for index, run in enumerate(runs) if run["started_at"].startswith(month)}
            if (len(rows) == len(expected)
                    and all(type(row) is dict and type(row.get("index")) is int
                            and all(key in row for key in fields) for row in rows)
                    and {row["index"] for row in rows} == expected):
                return [runs[row["index"]] | {key: row[key] for key in fields} for row in rows]
    return _bind_run_metrics_reference(runs, spill_events, codex_threads, month=month)


def _bind_run_metrics_reference(
    runs: list[dict[str, Any]], spill_events: dict[str, list[tuple[str, str, float, int, int]]],
    codex_threads: dict[str, tuple[str, str]], *, month: str
) -> list[dict[str, Any]]:
    by_session: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    unbound: list[dict[str, Any]] = []
    for run in runs:
        (by_session[(run["runtime"], run["session_id"])] if run["runtime"] and run["session_id"] else unbound).append(run)
    sessions = []
    for (runtime, session_id), session_runs in by_session.items():
        session_runs.sort(key=lambda item: item["started_at"])
        events = spill_events.get(session_runs[0]["spill_run_id"], [])
        sessions.append((runtime, session_id, session_runs, events))
    native_windows = _native_trend_windows(
        [(session_runs, events) for _, _, session_runs, events in sessions], month,
    )
    bound: list[dict[str, Any]] = []
    for session_index, (runtime, session_id, session_runs, events) in enumerate(sessions):
        codex_model, codex_effort = codex_threads.get(session_id, ("", "unknown"))
        for idx, run in enumerate(session_runs):
            start_ts = run["started_at"]
            if month and not start_ts.startswith(month):
                continue
            if native_windows is None:
                next_start = session_runs[idx + 1]["started_at"] if idx + 1 < len(session_runs) else None
                settled = str(run.get("settled_at") or "")
                end = settled if settled > start_ts and (next_start is None or settled < next_start) else next_start
                metrics = _trend_window_reference(events, start_ts, end if end is not None else "9999-99-99")
            else:
                metrics = native_windows[session_index][idx]
            event_model = metrics.pop("event_model")
            bound.append({
                **run, "model": run["stamped_model"] or codex_model or event_model or "unknown",
                "reasoning_effort": run["stamped_effort"] or (codex_effort if runtime == "codex" else "unknown") or "unknown",
                "period_bucket": _period_bucket(start_ts, single_month=bool(month)), **metrics,
            })
    for run in unbound:
        if not month or run["started_at"].startswith(month):
            bound.append({
                **run, "model": run["stamped_model"] or "unknown", "reasoning_effort": run["stamped_effort"] or "unknown",
                "period_bucket": _period_bucket(run["started_at"], single_month=bool(month)),
                "turns": 0, "weighted_tokens": 0.0, "raw_tokens": 0, "reasoning_tokens": 0,
            })
    return bound


def _native_trend_windows(sessions: list[tuple[list[dict[str, Any]], list]], month: str) -> list | None:
    if not sessions or not NativeProbe.available():
        return None
    # Preserve session boundaries without transmitting identifiers or paths.
    projected = [{"runs": [(run["started_at"], str(run.get("settled_at") or "")) for run in runs],
                  "events": events} for runs, events in sessions]
    result = NativeProbe.request("--completion-probe", "status-trend-windows", {
        "sessions": projected, "month": month,
    })
    if result is None or set(result) != {"windows"}:
        return None
    windows = result["windows"]
    if type(windows) is not list or len(windows) != len(sessions):
        return None
    integer_fields = ("turns", "raw_tokens", "reasoning_tokens")
    for (runs, _), metrics in zip(sessions, windows):
        if type(metrics) is not list or len(metrics) != len(runs):
            return None
        for run, window in zip(runs, metrics):
            if not run["started_at"].startswith(month):
                if window is not None:
                    return None
            elif (type(window) is not dict
                    or set(window) != {*integer_fields, "event_model", "weighted_tokens"}
                    or type(window["event_model"]) is not str
                    or any(type(window[key]) is not int for key in integer_fields)
                    or type(window["weighted_tokens"]) not in (int, float)):
                return None
    return windows


def _trend_window_reference(events: list, start: str, end: str) -> dict[str, Any]:
    window = [event for event in events if start <= event[0] < end]
    return {
        "event_model": next((event[1] for event in reversed(window) if event[1]), ""),
        "turns": len(window), "weighted_tokens": sum(event[2] for event in window),
        "raw_tokens": sum(event[3] for event in window),
        "reasoning_tokens": sum(event[4] for event in window),
    }


def _period_bucket(timestamp: str, *, single_month: bool) -> str:
    ym = timestamp[:7] if len(timestamp) >= 7 else "unknown"
    expected = f"{ym}-W{min(4, ((int(timestamp[8:10]) - 1) // 7) + 1)}" if (single_month and len(timestamp) >= 10 and timestamp[8:10].isdigit()) else ym
    return _trend_helper_reply({"kind": "period_bucket", "timestamp": timestamp, "single_month": single_month},
                               {"bucket": expected})["bucket"]


def _percentile(sorted_values: list[float], ratio: float) -> float:
    return float(sorted_values[min(len(sorted_values) - 1, max(0, int(round((len(sorted_values) - 1) * ratio))))]) if sorted_values else 0.0


def _summarize_runs(items: list[dict[str, Any]]) -> dict[str, Any]:
    import statistics

    turns = sorted(float(item["turns"]) for item in items)
    weighted_m = sorted(float(item["weighted_tokens"]) / 1_000_000.0 for item in items)
    total_turns, total_reasoning = sum(int(item["turns"]) for item in items), sum(int(item["reasoning_tokens"]) for item in items)
    expected = {
        "run_count": len(items), "completed_runs": sum(1 for item in items if item["state"] == "completed"),
        "turns_p50": round(statistics.median(turns), 1) if turns else 0.0,
        "turns_p90": round(_percentile(turns, 0.9), 1) if turns else 0.0,
        "turns_mean": round(statistics.mean(turns), 1) if turns else 0.0,
        "weighted_tokens_m_p50": round(statistics.median(weighted_m), 3) if weighted_m else 0.0,
        "weighted_tokens_m_p90": round(_percentile(weighted_m, 0.9), 3) if weighted_m else 0.0,
        "weighted_tokens_m_mean": round(statistics.mean(weighted_m), 3) if weighted_m else 0.0,
        "avg_required_docs": round(statistics.mean(item["required_docs_count"] for item in items), 2) if items else 0.0,
        "avg_reused_gates": round(statistics.mean(item["reused_gate_count"] for item in items), 2) if items else 0.0,
        "reasoning_tokens_per_turn": round(total_reasoning / total_turns, 1) if total_turns else 0.0,
    }
    if len(items) <= 4096 and max(abs(total_turns), abs(total_reasoning)) < (1 << 53):
        proj = [
            {k: item[k] for k in ("turns", "weighted_tokens", "reasoning_tokens", "state", "required_docs_count", "reused_gate_count")}
            for item in items
        ]
        return _trend_helper_reply({"kind": "summarize_runs", "items": proj}, expected)
    return expected
