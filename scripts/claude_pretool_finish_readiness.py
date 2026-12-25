"""Refuse premature finish calls before they mutate the run's checkpoint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from agent_finish_retrospective_default import RETROSPECTIVE_GATE, retrospective_left_to_finish
from agent_gate_evidence import merge_gate_evidence_from_ledger
from agent_run_registry import registered_run
from claude_bash_readonly import _launcher_hook_tokens
from support.native_probe_transport import NativeProbe


# Finish derives these itself; requiring their ledger entries here would deadlock closure.
_FINISH_OWNED_GATES = frozenset({"finish", "commit readiness", "request intake"})


def _native_parse_finish_argv(
    command: list[str],
) -> tuple[bool, str | None, str | None, bool] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-finish-readiness-policy",
        {"kind": "parse_finish_argv", "command": command},
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"check", "project_arg", "evidence_arg", "has_retrospective_record"}
        or type(reply["check"]) is not bool
        or type(reply["has_retrospective_record"]) is not bool
    ):
        return None
    proj = reply["project_arg"]
    evid = reply["evidence_arg"]
    if (proj is not None and not isinstance(proj, str)) or (
        evid is not None and not isinstance(evid, str)
    ):
        return None
    if not reply["check"] and (
        proj is not None or evid is not None or reply["has_retrospective_record"]
    ):
        return None
    return reply["check"], proj, evid, reply["has_retrospective_record"]


def _native_evaluate_finish_readiness(
    gates: list[str],
    satisfied_gates: list[str],
    has_retrospective_record: bool,
    has_retrospective_contract: bool,
    retrospective_left_to_finish: bool,
    has_warnings: bool,
    cancelled_or_superseded: bool,
) -> tuple[bool, list[str], str] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "pretool-finish-readiness-policy",
        {
            "kind": "evaluate_readiness",
            "gates": gates,
            "satisfied_gates": satisfied_gates,
            "has_retrospective_record": has_retrospective_record,
            "has_retrospective_contract": has_retrospective_contract,
            "retrospective_left_to_finish": retrospective_left_to_finish,
            "has_warnings": has_warnings,
            "cancelled_or_superseded": cancelled_or_superseded,
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"denied", "remaining", "reason"}
        or type(reply["denied"]) is not bool
        or not isinstance(reply["remaining"], list)
        or not all(isinstance(item, str) for item in reply["remaining"])
        or not isinstance(reply["reason"], str)
    ):
        return None
    if reply["denied"]:
        if not reply["reason"].startswith("Moru lifecycle: "):
            return None
        return True, reply["remaining"], reply["reason"]
    if has_warnings and not cancelled_or_superseded:
        return None
    if reply["reason"] != "" or reply["remaining"]:
        return None
    return False, [], ""


def finish_readiness_denial(
    tokens: list[str],
    cwd: Path,
    session_id: str,
    evidence_reader: Callable[[Path, str], Path | None],
) -> str:
    command = _launcher_hook_tokens(tokens)
    if "finish" not in command:
        return ""
    project = cwd
    evidence_path = None
    has_retrospective_record = False
    parsed = _native_parse_finish_argv(command)
    if parsed is not None:
        should_check, project_arg, evidence_arg, has_retrospective_record = parsed
        if not should_check:
            return ""
        if project_arg is not None:
            path = Path(project_arg).expanduser()
            project = (path if path.is_absolute() else cwd / path).resolve()
        if evidence_arg is not None:
            path = Path(evidence_arg).expanduser()
            evidence_path = (path if path.is_absolute() else cwd / path).resolve()
    else:
        # The executable shebang form includes the interpreter in its normalized argv.
        if len(command) > 2 and Path(command[1]).name == "agent-hook.py":
            command = command[1:]
        if len(command) < 2 or command[1] != "finish" or {"--help", "-h"} & set(command):
            return ""
        for index, token in enumerate(command[2:], start=2):
            if token == "--":
                break
            name, separator, inline = token.partition("=")
            if name not in {"--project", "--evidence", "--retrospective-record"}:
                continue
            value = inline if separator else command[index + 1] if index + 1 < len(command) else ""
            if name == "--retrospective-record":
                # Finish validates and records the payload with the ordinary gate
                # validator before checking completion.
                has_retrospective_record = bool(value and (separator or not value.startswith("--")))
                continue
            if not value or value.startswith("--"):
                return ""  # argparse owns invalid invocations; do not guess their target.
            path = Path(value).expanduser()
            path = path if path.is_absolute() else cwd / path
            if name == "--project":
                project = path.resolve()
            else:
                evidence_path = path.resolve()
    evidence_path = evidence_path or evidence_reader(project, session_id)
    if evidence_path is None:
        return ""  # Entry/session validation still belongs to the hook.

    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        run_id = str(preflight.get("agent_run_id") or "").strip()
        run = registered_run(project, evidence_path, run_id=run_id) if run_id else None
        # Finish validates transfer receipts and diagnoses superseded runs before gates.
        if isinstance(run, dict) and (
            isinstance(run.get("cancellation"), dict)
            or (run.get("state") == "cancelled" and run.get("superseded_by"))
        ):
            return ""
        route = preflight["route"]
        gates = route["gates"]
        if not isinstance(gates, list) or not all(isinstance(gate, str) for gate in gates):
            raise ValueError("invalid route gates")
        evidence, diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=evidence_path)
        has_warnings = bool(diagnostics["warnings"])
        has_retro_contract = "retrospective_contract" in route
        retro_left = (not has_retro_contract) and bool(
            retrospective_left_to_finish(evidence, diagnostics)
        )
        satisfied_gates = [gate for gate in gates if evidence.get(gate)]
        native_eval = _native_evaluate_finish_readiness(
            gates,
            satisfied_gates,
            has_retrospective_record,
            has_retro_contract,
            retro_left,
            has_warnings,
            False,
        )
        if native_eval is not None:
            denied, _native_remaining, reason = native_eval
            return reason if denied else ""
        remaining = [gate for gate in gates if gate not in _FINISH_OWNED_GATES and not evidence.get(gate)]
        # Only legacy manifests permit a derived default. Current manifests
        # still require evidence, which finish can take in the same call.
        if RETROSPECTIVE_GATE in remaining and (has_retrospective_record or retro_left):
            remaining.remove(RETROSPECTIVE_GATE)
        if has_warnings:
            raise ValueError("unreadable gate ledger")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return (
            "Moru lifecycle: finish prerequisites cannot be read. Inspect the bound run with "
            "gate-batch --template and correct its evidence before finish."
        )
    if remaining:
        record_hint = (
            " Submit its fields with finish --retrospective-record or record the gate first."
            if remaining == [RETROSPECTIVE_GATE] else ""
        )
        return (
            f"Moru lifecycle: finish must wait for successful gate evidence: {remaining}. "
            "Check the Remaining route gates result and record the missing evidence before finish."
            + record_hint
        )
    return ""
