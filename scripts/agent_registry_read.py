"""Prepared native registry reads with the canonical Python compatibility path.

Owner: registry read integration. Allowed: state locations/keys, state vocabulary
and private native transport. Forbidden: claims, ownership decisions, mutation,
caches and per-candidate subprocesses. Callers/tests: runtime-session discovery;
test_native_registry_read and registry/session regressions verify parity.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import sys

from agent_run_states import ACTIVE_RUN_STATES
from agent_state_read import evidence_binding_key, registry_path
from support.native_probe_transport import NativeProbe


_LOCAL_BINDINGS = ContextVar("callback_local_bindings", default=False)


@contextmanager
def callback_bindings():
    """Keep only latest-binding reads with the replayed Python owner."""
    token = _LOCAL_BINDINGS.set(True)
    try:
        yield
    finally:
        _LOCAL_BINDINGS.reset(token)


def _local_bindings(project: Path) -> bool:
    if not _LOCAL_BINDINGS.get():
        return False
    # The reference opens existing locks for append, the native reader can
    # also lock read-only files. Preserve that distinction. Missing locks
    # already decline natively and are initialized by the reference.
    state = registry_path(project).parent
    for name in (".state.lock.lock", ".run-registry.json.lock"):
        path = state / name
        if path.exists() and not os.access(path, os.R_OK | os.W_OK):
            return False
    return True


def _registry_fields(project: Path) -> dict:
    state = registry_path(project).parent
    return {"state_dir": str(state), "legacy_key": evidence_binding_key(project, state / "preflight.json")}


def _request(project: Path, operation: str, **fields) -> dict | None:
    return NativeProbe.request("--registry-read-probe", operation, {**_registry_fields(project), **fields})


def prepared_evidence_binding(project: Path, evidence_path: Path) -> dict:
    return {**_registry_fields(project), "evidence_key": evidence_binding_key(project, evidence_path)}


def active_runs(project: Path) -> list[dict]:
    result = _request(project, "active", states=sorted(ACTIVE_RUN_STATES))
    if result is not None:
        return result["value"]
    from agent_run_registry import active_runs as legacy
    return legacy(project)


def active_run_bindings(project: Path, states: frozenset[str] = ACTIVE_RUN_STATES) -> dict[str, dict]:
    if not _local_bindings(project) and all(isinstance(s, str) for s in states):
        result = _request(project, "bindings", states=sorted(states))
        if result is not None:
            return {key: run for key, run in result["value"]}
    from agent_run_registry import active_run_bindings as legacy
    return legacy(project, states)


def registered_evidence_candidates(
    project: Path, bindings: dict[str, dict],
) -> tuple[Path, ...] | None:
    """Prepare canonical evidence paths from the caller's exact registry snapshot."""
    return _registered_evidence_paths(project, bindings)


def registered_session_matches(
    project: Path, bindings: dict[str, dict], *, runtime: str, session_id: str,
) -> tuple[Path, ...] | None:
    """Read exact session and generation matches from a canonical claim set."""
    generations = [run.get("resume_generation", 0) for run in bindings.values()]
    if any(type(gen) is not int or not -(1 << 63) <= gen < 1 << 63 for gen in generations):
        return None
    return _registered_evidence_paths(project, bindings, {
        "runtime": runtime, "session": session_id, "generations": generations,
    })


def _registered_evidence_paths(
    project: Path, bindings: dict[str, dict], session: dict | None = None,
) -> tuple[Path, ...] | None:
    if len(bindings) > 256:
        return None
    claims = [(key, run.get("run_id"), run.get("evidence_name")) for key, run in bindings.items()]
    if any(type(value) is not str for claim in claims for value in claim):
        return None
    operation = "evidence-candidates" if session is None else "evidence-session-matches"
    result = NativeProbe.request("--registry-read-probe", operation,
                                 {"project": str(project), "claims": claims, **(session or {})})
    indices = result["value"] if type(result) is dict and set(result) == {"value"} else None
    if (type(indices) is not list or len(indices) > len(claims)
            or any(type(index) is not int or not 0 <= index < len(claims) for index in indices)
            or len(set(indices)) != len(indices)
            or (session is None and len(indices) != len(claims))):
        return None
    return tuple(project / ".moru" / "runs" / claims[index][1] / claims[index][2] for index in indices)


def completed_session_matches(project: Path, *, runtime: str, session_id: str) -> list[Path] | None:
    """Read every completed claim and matching session in one uncached snapshot."""
    if type(runtime) is not str or type(session_id) is not str or not NativeProbe.available():
        return None
    result = NativeProbe.request("--registry-read-probe", "completed-session-evidence", {
        **_registry_fields(project), "project": str(project), "runtime": runtime, "session": session_id,
    })
    value = result["value"] if type(result) is dict and set(result) == {"value"} else None
    if type(value) is not dict or set(value) != {"claims", "matches"}:
        return None
    claims, matches = value["claims"], value["matches"]
    if (type(claims) is not list or len(claims) > 256 or type(matches) is not list
            or len(matches) > len(claims)
            or any(type(i) is not int or not 0 <= i < len(claims) for i in matches)):
        return None
    paths, keys = [], set()
    for claim in claims:
        if type(claim) is not list or len(claim) != 3 or any(type(v) is not str for v in claim):
            return None
        key, run_id, name = claim
        if (len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id)
                or name in {"", ".", ".."} or "/" in name or "\0" in name):
            return None
        path = project / ".moru" / "runs" / run_id / name
        if key in keys or evidence_binding_key(project, path) != key:
            return None
        keys.add(key)
        paths.append(path)
    selected = [paths[i] for i in matches]
    return selected if selected == sorted(set(selected)) else None


def completed_evidence_binding(project: Path, evidence_path: Path) -> bool:
    """Check one exact latest evidence binding without transporting other runs."""
    binding = prepared_evidence_binding(project, evidence_path)
    result = NativeProbe.request("--registry-read-probe", "completed-binding", binding)
    if result is not None and set(result) == {"value"} and type(result["value"]) is bool:
        return result["value"]
    from agent_run_registry import active_run_bindings as legacy
    return binding["evidence_key"] in legacy(project, frozenset({"completed"}))


def latest_run_id(project: Path, evidence_path: Path) -> str | None:
    state = registry_path(project).parent
    result = _request(project, "latest", evidence_key=evidence_binding_key(project, evidence_path),
        legacy_default=evidence_path.resolve() == state / "preflight.json", evidence_name=evidence_path.name)
    if result is not None:
        return result["value"]
    from agent_run_registry import latest_run_id as legacy
    return legacy(project, evidence_path)


def retention_states(path: Path, states: frozenset[str]) -> tuple[bool, dict | None]:
    """Read a retention map without locks; decline before any deletion decision."""
    if type(path) is not type(Path()) or type(states) not in (set, frozenset) or any(type(s) is not str for s in states):
        return False, None
    try:
        result = NativeProbe.request("--registry-read-probe", "retention-states", {
            "state_dir": str(path.parent), "states": sorted(states),
            "int_digits": getattr(sys, "get_int_max_str_digits", lambda: 0)()})
    except (OSError, ValueError, RuntimeError):
        return False, None
    if type(result) is not dict or set(result) != {"value"}:
        return False, None
    rows = result["value"]
    if rows is None:
        return True, None
    if type(rows) is not list:
        return False, None
    values = {}
    for row in rows:
        if (type(row) is not list or len(row) != 2 or any(type(v) is not str for v in row)
                or not row[0] or row[0] in values or row[1] not in states):
            return False, None
        values[row[0]] = row[1]
    return True, values


def retention_identities(paths: list[Path]) -> dict | None:
    """Project a whole preview in one process, preserving complete identities."""
    if type(paths) is not list or any(type(path) is not type(Path()) for path in paths):
        return None
    if not paths:
        return {}
    try:
        result = NativeProbe.request("--registry-read-probe", "retention-identities", {"paths": [str(path) for path in paths]})
    except (OSError, ValueError, RuntimeError):
        return None
    if type(result) is not dict or set(result) != {"value"} or type(result["value"]) is not list:
        return None
    if len(result["value"]) != len(paths):
        return None
    identities = [_identity_rows(rows) for rows in result["value"]]
    return dict(zip(paths, identities)) if all(value is not None for value in identities) else None


def _identity_rows(rows) -> tuple | None:
    if type(rows) is not list:
        return None
    previous = None
    for index, row in enumerate(rows):
        if (type(row) is not list or len(row) != 7 or type(row[0]) is not str
                or any(type(value) is not int for value in row[1:]) or any(value < 0 for value in row[1:5])):
            return None
        name = row[0]
        order = tuple(name.split("/"))
        if index == 0:
            if name != ".":
                return None
        elif (not name or name.startswith("/") or any(part in {"", ".", ".."} for part in order)
              or previous is not None and order <= previous):
            return None
        else:
            previous = order
    return tuple(tuple(row) for row in rows) if rows else None


def retention_summary(directory: Path, context: dict) -> dict[str, int] | None:
    """Accept only bounded counts for reporting, never a removal plan."""
    try:
        result = NativeProbe.request("--registry-read-probe", "retention-plan", {
            "preview": {"directory": str(directory), **context},
        })
    except (OSError, ValueError, RuntimeError):
        return None
    if type(result) is not dict or set(result) != {"value"}:
        return None
    data = result["value"]
    groups = ("finished", "unfinished", "abandoned", "orphaned", "unclassified")
    if type(data) is not dict or set(data) != {*groups, "removable", "removable_bytes", "unclassified_bytes"}:
        return None
    if any(type(data[k]) is not int or data[k] < 0 for k in (*groups, "removable")):
        return None
    if sum(data[k] for k in groups) > 4096:
        return None
    minimum = max(0, data["finished"] - context["keep"]) + data["abandoned"]
    if not minimum <= data["removable"] <= minimum + data["orphaned"]:
        return None
    if context["registry_uncertain"] and any(data[k] for k in ("finished", "abandoned", "orphaned")):
        return None
    if context["registry_states"] is None and data["orphaned"]:
        return None
    summary = dict(data, removed=0, freed_bytes=0)
    for group in ("removable", "unclassified"):
        value = data[group + "_bytes"]
        if (data[group] > 256 or type(value) is not str or not 1 <= len(value) <= 24
                or not value.isascii() or not value.isdecimal() or str(int(value)) != value
                or (not data[group] and value != "0")):
            return None
        summary[group + "_bytes"] = int(value)
    return summary


def retention_plan(directory: Path, context: dict, *, recheck: bool = False) -> dict | None:
    """Project prepared, read-only planning data; opaque policy options stay local."""
    try:
        payload = {"directory": str(directory), **context}
        result = NativeProbe.request("--registry-read-probe", "retention-plan",
                                     {"recheck": payload} if recheck else payload)
    except (OSError,ValueError,RuntimeError):
        return None
    keys=("finished","unfinished","abandoned","orphaned","unclassified","kept","removable")
    if type(result) is not dict or set(result)!={"value"} or type(result["value"]) is not dict:
        return None
    value=result["value"]
    if set(value) != (set(keys) if recheck else {*keys, "identities"}):
        return None
    for key in keys:
        names=value[key]
        if (type(names) is not list or any(type(name) is not str or not name or name in {".",".."}
                or "/" in name or "\0" in name for name in names) or len(names)!=len(set(names))):
            return None
        if key!="unclassified" and any(len(name)!=32 or any(c not in "0123456789abcdef" for c in name) for name in names):
            return None
    all_names=[name for key in keys[:5] for name in value[key]]
    if len(all_names)>4096 or len(all_names)!=len(set(all_names)):
        return None
    finished=value["finished"];removable=value["removable"]
    if len(removable)>256:
        return None
    prefix=finished[context["keep"]:]+value["abandoned"]
    tail=removable[len(prefix):]
    tail_set = set(tail)
    if (value["kept"]!=finished[:context["keep"]] or removable[:len(prefix)]!=prefix
            or tail!=[name for name in value["orphaned"] if name in tail_set]):
        return None
    held=set(context["protected"])
    states=context["registry_states"] or {}
    if (set(removable)&held or any(states.get(name) in context["holding_states"] for name in removable)
            or context["registry_uncertain"] and any(value[key] for key in ("finished","abandoned","orphaned"))):
        return None
    if recheck:
        if context["registry_states"] is None:
            if value["orphaned"]:
                return None
        elif (any(name in states for name in value["orphaned"])
              or any(name not in states for name in prefix)):
            return None
        # Bare membership cannot authorize deletion or replace observed metadata.
        return {"removable": frozenset(directory / name for name in removable)}
    rows=value["identities"]
    if type(rows) is not list or len(rows)!=len(removable):
        return None
    identities={}
    for name,row in zip(removable,rows):
        if type(row) is not list or len(row)!=2 or type(row[0]) is not str or row[0]!=name:
            return None
        identity=_identity_rows(row[1])
        if identity is None:
            return None
        identities[directory/name]=identity
    return {**{key:[directory/name for name in value[key]] for key in keys},"identities":identities}


def retention_bytes(paths: list[Path]) -> int | None:
    if type(paths) is not list or any(type(path) is not type(Path()) for path in paths):
        return None
    if not paths:
        return 0
    try:
        result=NativeProbe.request("--registry-read-probe","retention-bytes",{"paths":[str(path) for path in paths]})
    except (OSError,ValueError,RuntimeError):
        return None
    if type(result) is not dict or set(result)!={"value"}:
        return None
    value=result["value"]
    if (type(value) is not str or not value or len(value)>24 or not value.isascii() or not value.isdecimal()
            or len(value)>1 and value.startswith("0")):
        return None
    return int(value)
