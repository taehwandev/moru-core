"""Registry-owned loop state transactions; enrollment never grants authority.

Owner: loop admission and storage. Imports: existing run registry, session and
atomic state contracts. Callers/tests: LoopRun and binding tests. No source I/O.
"""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from agent_execution_capsule_state import atomic_write_json, read_json_object
from agent_loop_contract import validate_state
from agent_run_registry import ledger_writable_run_claim_transaction, registry_path, route_fingerprint
from agent_runtime_session import (resolve_owned_runtime_evidence, resolve_runtime_evidence,
                                   runtime_session, same_runtime_session)
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from workflow_effect_policy import route_minimum_effect


class LoopBinding:
    def __init__(self, project: Path, run_id: str | None = None):
        self.project = project.resolve()
        invalid_explicit = run_id is not None and not (isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id))
        if invalid_explicit:
            self.evidence = None
        elif run_id is not None:
            self.evidence = project_state_dir_target(self.project) / "runs" / run_id / "preflight.json"
        else:
            self.evidence = _current_binding(self.project)[0]
        has_ev = self.evidence is not None
        ev_name = self.evidence.name if has_ev else ""
        dir_name = self.evidence.parent.name if has_ev else ""
        loop_path = self.evidence.parent / "loop.json" if has_ev else None
        ev_canon = bool(has_ev and self.evidence.resolve() == self.evidence)
        loop_canon = bool(loop_path is not None and loop_path.resolve() == loop_path)
        bad_run_dir = not re.fullmatch(r"[0-9a-f]{32}", dir_name)
        must_fail = invalid_explicit or not has_ev or ev_name != "preflight.json" or bad_run_dir or not loop_canon or not ev_canon
        if run_id is None or isinstance(run_id, str):
            _check_binding_admission(
                {
                    "kind": "init",
                    "explicit_run_id": run_id,
                    "has_evidence": has_ev,
                    "evidence_name": ev_name,
                    "evidence_dir_name": dir_name,
                    "evidence_is_canonical": ev_canon,
                    "loop_path_is_canonical": loop_canon,
                },
                must_fail=must_fail,
                fallback_error=(
                    "invalid loop run id" if invalid_explicit
                    else "loop requires an exact registered run" if (not has_ev or ev_name != "preflight.json")
                    else "loop requires a durable run directory" if bad_run_dir
                    else "loop state cannot follow symlinks"
                ),
            )
        elif must_fail:
            raise ValueError("invalid loop run id")
        self.run_id = dir_name
        self.path = loop_path

    @contextmanager
    def transaction(self):
        if self.path.resolve() != self.path or self.evidence.resolve() != self.evidence:
            raise ValueError("loop state cannot follow symlinks")
        active, identity = _current_binding(self.project)
        if active != self.evidence:
            raise ValueError("loop is not this session's active run")
        with ledger_writable_run_claim_transaction(
                self.project, self.evidence, self.run_id, self.path) as owned:
            preflight = read_json_object(self.evidence)
            runs = read_json_object(registry_path(self.project)).get("runs", [])
            run = next((item for item in runs if item.get("run_id") == self.run_id), {})
            route = preflight.get("route") or {}
            exp_fp = route_fingerprint(route)
            read_only = bool(preflight.get("execution_mode", {}).get("read_only", True))
            same_session = bool(same_runtime_session(
                preflight.get("runtime_session"), identity,
                resume_generation=int(run.get("resume_generation") or 0),
            ))
            run_state, run_cmd, route_cmd = run.get("state"), run.get("command"), route.get("command")
            run_fp, preflight_proj = run.get("route_fingerprint"), preflight.get("project")
            must_fail = (
                not owned or run_state != "running" or run_cmd != route_cmd
                or run_fp != exp_fp or preflight_proj != str(self.project)
                or read_only or route_minimum_effect(route_cmd if isinstance(route_cmd, str) else "") == "read"
                or not same_session
            )
            opt_fields = (run_state, run_cmd, route_cmd, run_fp, preflight_proj)
            if all(val is None or type(val) is str for val in opt_fields):
                _check_binding_admission(
                    {
                        "kind": "transaction",
                        "owned": bool(owned),
                        "run_state": run_state,
                        "run_command": run_cmd,
                        "route_command": route_cmd,
                        "run_route_fingerprint": run_fp,
                        "expected_route_fingerprint": exp_fp,
                        "preflight_project": preflight_proj,
                        "expected_project": str(self.project),
                        "read_only": read_only,
                        "same_session": same_session,
                    },
                    must_fail=must_fail,
                    fallback_error="loop requires the current writable run owner",
                )
            elif must_fail:
                raise ValueError("loop requires the current writable run owner")
            yield

    def read(self) -> dict:
        if self.path.is_symlink() or self.path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("invalid loop state file")
        state = json.loads(self.path.read_text(encoding="utf-8"))
        validate_state(state, self.run_id)
        return state

    def load(self) -> tuple[dict, float]:
        state = self.read()
        now = time.time()
        _check_binding_admission(
            {"kind": "clock", "now": now, "updated_at": state["updated_at"]},
            must_fail=now < state["updated_at"],
            fallback_error="clock moved backwards; budgets cannot be extended",
        )
        state["updated_at"] = now
        return state, now

    def save(self, state: dict) -> dict:
        validate_state(state, self.run_id)
        encoder = NativeProbe.encode_loop_state if NativeProbe.available() else None
        atomic_write_json(self.path, state, write_payload=encoder)
        return state


def _check_binding_admission(payload: dict, *, must_fail: bool, fallback_error: str) -> None:
    reply = NativeProbe.request("--completion-probe", "loop-binding-admission", payload)
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
    ):
        if not reply["ok"]:
            raise ValueError(reply["error"])
        return
    if must_fail:
        raise ValueError(fallback_error)


def _current_binding(project: Path) -> tuple:
    identity = runtime_session()
    evidence = resolve_runtime_evidence(project)
    if evidence is None and not identity:
        evidence = resolve_owned_runtime_evidence(project)
        if evidence is not None:
            identity = read_json_object(evidence).get("runtime_session") or {}
    return evidence, identity


def _require_groups_finished(state: dict) -> None:
    for group in (state["inflight"] or {}).get("groups", []):
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            continue
        except PermissionError as error:
            raise ValueError("verification child group cannot be probed; reconcile its handle") from error
        raise ValueError("verification child group is still live; reconcile its handle")


def _require_no_check(state: dict) -> None:
    inflight = state["inflight"]
    if inflight is not None:
        _require_groups_finished(state)
        try:
            os.kill(inflight["owner"], 0)
        except ProcessLookupError:
            return
        except PermissionError as error:
            raise ValueError("verification process cannot be probed; reconcile its handle") from error
        raise ValueError("verification process is still live; wait for its handle")
