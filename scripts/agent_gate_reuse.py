"""Validate references to prior local gate evidence without granting authority."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import git_state
from agent_evidence_inputs import EvidenceInputs
from agent_gate_evidence import gate_evidence_path_for_preflight, merge_gate_evidence_from_ledger
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


_LOCAL_GATES = frozenset({"source docs", "documentation", "documentation impact", "tests", "package", "smoke"})


class GateEvidenceReuse:
    """Owner: gate reference validation; no authorization or external operations.

    Imports: local ledger and Git snapshot readers. Caller: gate hook writer.
    Verification: test_agent_gate_reuse, including stale and foreign references.
    """

    def __init__(self, preflight: dict[str, Any]):
        self.preflight = preflight
        self.project = Path(preflight.get("project") or ".").resolve()
        self.rules = Path(preflight.get("rules") or ".").resolve()
        self.snapshots: dict[str, dict[str, Any]] = {}

    def prepare(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result = []
        for record in records:
            if "reuse_from" in record:
                record = self._resolve(record)
            record = dict(record)
            if "input_paths" in record and (
                record.get("gate") not in _LOCAL_GATES
                or not isinstance(record["input_paths"], list)
            ):
                raise ValueError("input_paths requires a list on a local reusable gate")
            # Callers cannot supply a trusted snapshot through the CLI.
            record.pop("reuse_snapshot", None)
            if record.get("gate") in _LOCAL_GATES and record.get("status", "SUCCESS") == "SUCCESS":
                snapshot = self._snapshot(record.get("input_paths"))
                if snapshot is not None:
                    record["reuse_snapshot"] = snapshot
            result.append(record)
        return result

    @staticmethod
    def supports(gate: str) -> bool:
        return gate in _LOCAL_GATES

    def _snapshot(self, paths: list[str] | None = None) -> dict[str, Any] | None:
        key = json.dumps(paths, sort_keys=True)
        if key in self.snapshots:
            return self.snapshots[key]
        session = self.preflight.get("runtime_session") or {}
        if (not self.preflight.get("project") or not self.preflight.get("rules")
                or not session.get("runtime") or not session.get("session_id")):
            if paths is not None:
                raise ValueError("input_paths snapshot requires bound project, rules and runtime session")
            return None
        try:
            snapshot = _capture_snapshot(self.project, self.rules, session, paths)
            self.snapshots[key] = snapshot
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            if paths is not None:
                # Do not publish SUCCESS with an explicitly requested dependency
                # declaration silently discarded, or expose filesystem errors.
                raise ValueError("input_paths snapshot capture failed; check relative file declarations, readability and capture limits") from None
            return None
        return snapshot

    def _resolve(self, record: dict[str, Any]) -> dict[str, Any]:
        gate = record.get("gate")
        if gate not in _LOCAL_GATES or gate not in (self.preflight.get("route") or {}).get("gates", []):
            raise ValueError(f"gate reuse is not allowed for {gate}; record current authority/external/review evidence normally")
        if set(record) - {"gate", "reuse_from", "reuse_reason"}:
            raise ValueError("gate reuse cannot override source status, evidence, or fields")
        reason = record.get("reuse_reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("gate reuse requires reuse_reason confirming matching scope, artifacts, toolchain and external inputs")
        run_id = record.get("reuse_from")
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("reuse_from must be one registered source run id in this project")
        state_dir = project_state_dir_target(self.project)
        path = state_dir / "runs" / run_id / "preflight.json"
        if path.resolve() != path or path.parent.is_symlink():
            raise ValueError("gate reuse source must stay in its registered run directory")
        registry = _read(state_dir / "run-registry.json")
        if not any(isinstance(run, dict) and run.get("run_id") == run_id
                   and run.get("evidence_name", "preflight.json") == "preflight.json"
                   for run in registry.get("runs", [])):
            raise ValueError("gate reuse source run is not registered")
        prior = _read(path)
        if (prior.get("project") != str(self.project) or prior.get("rules") != str(self.rules)
                or (not _same_hq_task(prior, self.preflight) and prior.get("runtime_session") != self.preflight.get("runtime_session"))
                or prior.get("agent_run_id") != run_id):
            raise ValueError("gate reuse source project, rules, run or session differs")
        ledger_path = gate_evidence_path_for_preflight(path)
        if ledger_path.resolve() != ledger_path:
            raise ValueError("gate reuse ledger must stay in its registered run directory")
        ledger = _read(ledger_path)
        merged, diagnostics = merge_gate_evidence_from_ledger(route=prior.get("route") or {}, evidence_path=path)
        if gate not in merged or diagnostics.get("warnings"):
            raise ValueError(f"gate reuse has no valid latest SUCCESS for {gate}")
        if _read(ledger_path) != ledger or _read(path) != prior:
            raise ValueError("gate reuse source changed during validation")
        entry = next((item for item in reversed(ledger.get("entries", []))
                      if isinstance(item, dict) and item.get("gate") == gate), {})
        if entry.get("status") != "SUCCESS":
            raise ValueError(f"gate reuse has no valid latest SUCCESS for {gate}")
        original = entry.get("reuse_snapshot") or {}
        if not isinstance(original, dict):
            raise ValueError("invalid input snapshot")
        paths = original.get("input_paths") if original.get("schema_version") == 2 else None
        current = self._snapshot(paths)
        if current is None or _comparable(entry.get("reuse_snapshot"), prior, self.preflight) != _comparable(current, prior, self.preflight):
            raise ValueError("gate reuse inputs changed or original snapshot is unavailable; revalidate only affected evidence")
        if gate == "source docs" and (prior.get("route") or {}).get("required_docs") != (self.preflight.get("route") or {}).get("required_docs"):
            raise ValueError("gate reuse required-document manifest changed")
        # Keep the accepted narrative verbatim. Internal capsule/doc receipts
        # must be regenerated by the current writer, never copied as authority.
        fields = {key: value for key, value in entry.get("fields", {}).items()
                  if key not in {"execution_capsule_binding", "artifact_receipt_version",
                                 "baseline_sha256", "final_sha256", "final_size_bytes"}}
        result = {"gate": gate, "status": "SUCCESS", "source": "reuse",
                "evidence": entry.get("evidence", ""), "fields": fields,
                "reuse_provenance": {"run_id": run_id, "created_at": entry.get("created_at"),
                                     "reason": reason}}
        if paths is not None:
            result["input_paths"] = paths
        return result


def _same_hq_task(prior: dict[str, Any], current: dict[str, Any]) -> bool:
    """Attempts of one HQ task run in separate runtime sessions by design."""
    hq_task = str(current.get("hq_run_id") or "")
    return bool(hq_task) and prior.get("hq_run_id") == hq_task


def _comparable(snapshot: Any, prior: dict[str, Any], current: dict[str, Any]) -> Any:
    """Drop only the session for one HQ task; project, rules and inputs must match."""
    if _same_hq_task(prior, current) and isinstance(snapshot, dict):
        return {key: value for key, value in snapshot.items() if key != "session"}
    return snapshot


def _read(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("oversized gate reuse evidence")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid gate reuse evidence")
    return value


def _scoped_digest(root: Path, paths: list[str]) -> str:
    if (type(paths) is list and 0 < len(paths) <= 5000 and NativeProbe.available()
            and all(type(p) is str and p and not Path(p).is_absolute()
                    and not {"..", ".git"}.intersection(Path(p).parts) for p in paths)):
        files = sorted(set(paths))
        reply = NativeProbe.request("--completion-probe", "review-scope-binding", {
            "project": str(root), "file_inputs": files,
        })
        if (type(reply) is dict and set(reply) == {"inputs", "digest"}
                and type(reply["digest"]) is str and re.fullmatch("[0-9a-f]{64}", reply["digest"])
                and type(reply["inputs"]) is list and len(reply["inputs"]) == len(files)):
            total = 0
            for name, row in zip(files, reply["inputs"]):
                path = root / name
                try:
                    meta = path.lstat()
                    if not stat.S_ISREG(meta.st_mode) or path.parent.resolve() != path.parent:
                        break
                except OSError:
                    break
                total += meta.st_size
                identity = [meta.st_dev, meta.st_ino, meta.st_mode, meta.st_size,
                            *divmod(meta.st_mtime_ns, 10**9), *divmod(meta.st_ctime_ns, 10**9)]
                if (total > 256 * 1024 * 1024 or row != [name, identity]
                        or any(type(n) is not int for n in row[1])):
                    break
            else:
                return reply["digest"]
    return EvidenceInputs.capture(root, paths)


def _capture_snapshot(project: Path, rules: Path, session: dict, paths: list[str] | None) -> dict:
    """Capture input identity independently from reuse admission and ledger validation."""
    states = {}
    snapshot = {"schema_version": 1, "project": str(project),
                "rules": str(rules), "session": session, "states": states}
    if paths is not None:
        snapshot.update(schema_version=2, input_paths=paths)
        states["project"] = _scoped_digest(project, paths)
        states["rules"] = (states["project"] if not paths and project == rules
                           else EvidenceInputs.capture(rules, []))
    else:
        for name, root in (("project", project), ("rules", rules)):
            if name == "rules" and project == rules:
                states[name] = states["project"].copy()
                continue
            state = git_state(root)
            states[name] = {key: state[key] for key in ("head", "worktree_fingerprint")}
    return snapshot
