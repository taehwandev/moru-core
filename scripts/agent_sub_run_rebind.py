"""Rebind a Control-prepared sub-run preflight to the runtime's own session, once.

Owner: one-time rebind of an HQ sub run's session-bound preflight evidence from
the placeholder session Moru Control bound before start to the session the
runtime actually reports on its first hook call.
Allowed imports: standard library; lazily agent_execution_capsule_state,
agent_gate_evidence, agent_continuation_checkpoint (the same writers
bind_resumed_runtime_session uses).
Forbidden imports: claude_pretool_* gates, provider runtimes; registry writes
only through agent_run_registry.adopt_sub_run_owner (lazy).
Callers/tests: agent_runtime_session.resolve_runtime_evidence,
agent_sub_run_preflight.py (writes the binding marker);
tests/test_agent_sub_run_rebind.py.
Verification: PYTHONPATH=tests:scripts python3 -m pytest tests/test_agent_sub_run_rebind.py.

Codex, Antigravity and Grok pick their session id when a fresh run starts, so
Moru Control can bind a preflight only to a placeholder. The worker gets the
evidence path and the placeholder through MORU_SUB_RUN_EVIDENCE and
MORU_SUB_RUN_SESSION_ID. The first hook of the worker whose own session matches
no run rebinds that evidence to its session when, and only when:

- the evidence lies in ``<project>/.moru/runs/<run>/`` of the project the hook
  resolved from its cwd, the hook's cwd is inside that project, and the
  evidence names that project (another repo's evidence never counts);
- the preflight helper left ``sub-run-binding.json`` beside it naming that
  placeholder and work directory;
- the evidence is still bound to the placeholder for the same runtime;
- no earlier rebind claimed it (``sub-run-rebind.claim`` is created
  exclusively, so a second session can never take the run over).

Owner adoption: ``start`` ran under the orchestrator, so the registry records
the orchestrator's process as run owner and the worker's own ``checkpoint`` /
``finish`` would fail as ``owner_changed``. ``adopt_sub_run_owner_for_session``
lets the worker whose session is the one bound in the evidence (after any
rebind) take over the owner once per run (``sub-run-owner.claim``), under the
same project/cwd/marker checks. Any other session never adopts.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

EVIDENCE_ENV = "MORU_SUB_RUN_EVIDENCE"
SESSION_ENV = "MORU_SUB_RUN_SESSION_ID"
BINDING_NAME = "sub-run-binding.json"
CLAIM_NAME = "sub-run-rebind.claim"
OWNER_CLAIM_NAME = "sub-run-owner.claim"


def _read(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_binding_marker(evidence: Path, *, placeholder: str, work_dir: Path, runtime: str,
                         rebind: bool = True, approved_path: str | None = None) -> Path:
    """Record (preflight helper side) the sub-run binding; ``rebind`` allows one rebind from ``placeholder``."""

    marker = evidence.parent / BINDING_NAME
    marker.write_text(json.dumps({
        "schema": 1, "placeholderSessionId": placeholder, "workDir": str(work_dir.resolve()), "runtime": runtime,
        "rebind": bool(rebind),
        **({"approvedPath": approved_path, "coreRunId": evidence.parent.name} if approved_path else {}),
    }), encoding="utf-8")
    return marker


def _eligible(project: Path, session_id: str, env: Mapping[str, str], cwd: Path,
              normalize: Callable[[object], str], runtime: str) -> tuple[Path, dict[str, Any]] | None:
    raw = str(env.get(EVIDENCE_ENV) or "").strip()
    placeholder = str(env.get(SESSION_ENV) or "").strip()
    if not raw or not placeholder or not session_id or placeholder == session_id:
        return None
    evidence = Path(raw)
    if not evidence.is_absolute():
        return None
    evidence = evidence.resolve()
    project = project.resolve()
    if evidence.parent.parent != (project / ".moru" / "runs").resolve() or not evidence.is_file():
        return None
    here = cwd.resolve()
    if here != project and project not in here.parents:
        return None
    marker = _read(evidence.parent / BINDING_NAME)
    if marker.get("placeholderSessionId") != placeholder or marker.get("rebind", True) is not True:
        return None
    if normalize(marker.get("runtime")) != normalize(runtime):
        return None
    if Path(str(marker.get("workDir") or "/nonexistent")).resolve() != project:
        return None
    payload = _read(evidence)
    if (Path(str(payload.get("project") or "/nonexistent")).resolve() != project
            or payload.get("agent_run_id") != evidence.parent.name
            or evidence.name != "preflight.json"):
        return None
    bound = payload.get("runtime_session")
    if not isinstance(bound, dict) or bound.get("session_id") != placeholder:
        return None
    if normalize(bound.get("runtime")) != normalize(runtime):
        return None
    return evidence, payload


def _claim(path: Path, session_id: str) -> bool:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _read(path).get("sessionId") == session_id
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"sessionId": session_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, handle)
    return True


def _write(project: Path, evidence: Path, payload: dict[str, Any]) -> None:
    from agent_continuation_checkpoint import write_continuation_checkpoint
    from agent_execution_capsule_state import atomic_write_json
    from agent_gate_evidence import bind_gate_evidence_to_capsule, resync_gate_evidence_ledger

    atomic_write_json(evidence, payload)
    resync_gate_evidence_ledger(evidence, payload)
    bind_gate_evidence_to_capsule(evidence_path=evidence, preflight=payload)
    write_continuation_checkpoint(
        project=project, rules=Path(str(payload.get("rules") or project)).resolve(),
        run_id=payload["agent_run_id"], kind="lifecycle", binding_path=evidence,
    )


def rebind_sub_run_evidence(
    project: Path, runtime: str, session_id: str, *, normalize: Callable[[object], str],
    environ: Mapping[str, str] | None = None, cwd: Path | None = None,
) -> Path | None:
    """Rebind the Control-provided evidence to ``session_id`` once; the evidence path, or None when not eligible."""

    env = os.environ if environ is None else environ
    here = cwd or Path.cwd()
    eligible = _eligible(project, session_id, env, here, normalize, runtime)
    if eligible is None:
        return None
    from agent_state_lock import state_lock

    evidence, _ = eligible
    with state_lock(evidence.parent / OWNER_CLAIM_NAME):
        eligible = _eligible(project, session_id, env, here, normalize, runtime)
        if eligible is None or not _claim(evidence.parent / CLAIM_NAME, session_id):
            return None
        _, payload = eligible
        if not _complete_handoff(project.resolve(), evidence, payload, session_id):
            return None
        req_proj = str(env.get("MORU_HQ_REQUESTING_PROJECT") or "").strip()
        hq_run_id = str(env.get("MORU_HQ_ATTEMPT_RUN_ID") or "").strip()
        if req_proj and hq_run_id and Path(req_proj).is_absolute():
            from agent_raw_agents_grant import claim_raw_agents_grant_session

            claim_raw_agents_grant_session(Path(req_proj), hq_run_id, session_id)
        return evidence


def _complete_handoff(project: Path, evidence: Path, payload: dict[str, Any], session_id: str) -> bool:
    from agent_execution_capsule_state import atomic_write_json
    from agent_run_registry import adopt_sub_run_owner

    bound = payload["runtime_session"]
    generation = bound.get("resume_generation", 0)
    if type(generation) is not int or generation < 0:
        return False
    owner_claim = evidence.parent / OWNER_CLAIM_NAME
    retry = owner_claim.exists()
    if retry and _read(owner_claim).get("sessionId") != session_id:
        return False
    adopted = adopt_sub_run_owner(
        project, evidence, payload["agent_run_id"], generation, retry_only=retry,
    )
    if adopted is None or not _claim(owner_claim, session_id):
        return False
    updated = {**payload, "runtime_session": {
        **bound, "session_id": session_id, "resume_generation": adopted,
    }}
    if bound["session_id"] != session_id:
        updated["sub_run_rebind"] = {"from": bound["session_id"], "to": session_id}
    try:
        _write(project, evidence, updated)
    except Exception:
        # Keep the claim and restore the original session stamp for an exact retry.
        try:
            atomic_write_json(evidence, payload)
        except OSError:
            pass
        return False
    return True


def adopt_sub_run_owner_for_session(
    project: Path, evidence: Path, runtime: str, session_id: str, *, normalize: Callable[[object], str],
    environ: Mapping[str, str] | None = None, cwd: Path | None = None,
) -> bool:
    """Let the worker session bound to this Control-prepared evidence become the run owner, once."""

    env = os.environ if environ is None else environ
    raw = str(env.get(EVIDENCE_ENV) or "").strip()
    if not raw or not session_id or not Path(raw).is_absolute():
        return False
    project = project.resolve()
    evidence = evidence.resolve()
    if (Path(raw).resolve() != evidence or evidence.name != "preflight.json"
            or evidence.parent.parent != (project / ".moru" / "runs").resolve()):
        return False
    here = (cwd or Path.cwd()).resolve()
    if here != project and project not in here.parents:
        return False
    marker = _read(evidence.parent / BINDING_NAME)
    placeholder = str(env.get(SESSION_ENV) or "").strip()
    if (not placeholder or marker.get("placeholderSessionId") != placeholder
            or Path(str(marker.get("workDir") or "/nonexistent")).resolve() != project
            or normalize(marker.get("runtime")) != normalize(runtime)):
        return False

    from agent_state_lock import state_lock

    with state_lock(evidence.parent / OWNER_CLAIM_NAME):
        payload = _read(evidence)
        bound = payload.get("runtime_session")
        if (payload.get("project") != str(project) or payload.get("agent_run_id") != evidence.parent.name
                or not isinstance(bound, dict) or bound.get("session_id") != session_id
                or normalize(bound.get("runtime")) != normalize(runtime)):
            return False
        if marker.get("rebind", True):
            if payload.get("sub_run_rebind") != {"from": placeholder, "to": session_id}:
                return False
        elif session_id != placeholder:
            return False
        if (evidence.parent / OWNER_CLAIM_NAME).exists():
            return False
        return _complete_handoff(project, evidence, payload, session_id)
