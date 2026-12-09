"""Rebind a Control-prepared sub-run preflight to the runtime's own session, once.

Owner: one-time rebind of an HQ sub run's session-bound preflight evidence from
the placeholder session Moru Control bound before start to the session the
runtime actually reports on its first hook call.
Allowed imports: standard library; lazily agent_execution_capsule_state,
agent_gate_evidence, agent_continuation_checkpoint (the same writers
bind_resumed_runtime_session uses).
Forbidden imports: claude_pretool_* gates, provider runtimes, agent_run_registry
writes.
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


def _read(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_binding_marker(evidence: Path, *, placeholder: str, work_dir: Path, runtime: str) -> Path:
    """Record (preflight helper side) that this evidence may be rebound once from ``placeholder``."""

    marker = evidence.parent / BINDING_NAME
    marker.write_text(json.dumps({
        "schema": 1, "placeholderSessionId": placeholder, "workDir": str(work_dir.resolve()), "runtime": runtime,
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
    if marker.get("placeholderSessionId") != placeholder:
        return None
    if Path(str(marker.get("workDir") or "/nonexistent")).resolve() != project:
        return None
    payload = _read(evidence)
    if Path(str(payload.get("project") or "/nonexistent")).resolve() != project:
        return None
    bound = payload.get("runtime_session")
    if not isinstance(bound, dict) or bound.get("session_id") != placeholder:
        return None
    if normalize(bound.get("runtime")) != normalize(runtime):
        return None
    return evidence, payload


def _claim(evidence: Path, session_id: str) -> bool:
    try:
        fd = os.open(evidence.parent / CLAIM_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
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
    run_id = str(payload.get("agent_run_id") or evidence.parent.name)
    write_continuation_checkpoint(
        project=project, rules=Path(str(payload.get("rules") or project)).resolve(), run_id=run_id,
        kind="lifecycle", binding_path=evidence,
    )


def rebind_sub_run_evidence(
    project: Path, runtime: str, session_id: str, *, normalize: Callable[[object], str],
    environ: Mapping[str, str] | None = None, cwd: Path | None = None,
) -> Path | None:
    """Rebind the Control-provided evidence to ``session_id`` once; the evidence path, or None when not eligible."""

    env = os.environ if environ is None else environ
    eligible = _eligible(project, session_id, env, cwd or Path.cwd(), normalize, runtime)
    if eligible is None:
        return None
    evidence, payload = eligible
    if not _claim(evidence, session_id):
        return None
    previous = json.loads(json.dumps(payload))
    bound = dict(payload["runtime_session"])
    payload["runtime_session"] = {**bound, "session_id": session_id}
    payload["sub_run_rebind"] = {"from": bound["session_id"], "to": session_id}
    try:
        _write(project.resolve(), evidence, payload)
    except Exception:
        # A failed rebind leaves the placeholder binding and keeps the claim: the run fails closed.
        try:
            _write(project.resolve(), evidence, previous)
        except Exception:  # noqa: BLE001 - restoring is best effort; the claim already blocks a second rebind
            pass
        return None
    return evidence
