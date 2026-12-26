#!/usr/bin/env python3
"""Provider-neutral execution capsule lifecycle and CLI."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_continuation_outbound import assert_no_continuation_outbound
from agent_execution_capsule_state import (
    CAPSULE_FILENAME,
    PREFLIGHT_SNAPSHOT_SCHEMA_VERSION,
    REUSE_POLICY,
    SCHEMA_VERSION,
    atomic_write_json,
    capsule_path_for_evidence,
    contained_doc_path,
    doc_hash_record,
    exact_capsule_policy,
    file_hash_record,
    git_states_for_paths,
    is_sha256,
    native_capsule_probe,
    read_json_object,
    write_native_capsule,
)
from agent_execution_capsule_validation import (
    gate_ledger_failures,
    validate_execution_capsule as _validate_execution_capsule,
)
from agent_execution_capsule_docs import current_required_docs
from agent_gate_evidence import gate_evidence_path_for_preflight
from agent_route_state import request_fingerprint, required_docs_for_route, route_fingerprint
from support.native_doc_transcript import validated_doc_hashes

_REFRESH_CLI_FLAGS = ("--help", "--project", "--rules", "--evidence", "--output")
_CHECK_CLI_FLAGS = ("--help", "--project", "--rules", "--evidence", "--capsule")
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")


def validate_capsule_cli_args(argv: list[str]) -> dict[str, Any]:
    """Fail-closed CLI argument classification mirroring _parser()."""
    def _res(status: str, *, action: str | None = None, project: str | None = None,
             rules: str | None = None, evidence: str | None = None, output: str | None = None,
             capsule: str | None = None, exit_code: int = 0,
             error_kind: str | None = None, error_detail: str | None = None) -> dict[str, Any]:
        return {
            "status": status, "action": action, "project": project, "rules": rules,
            "evidence": evidence, "output": output, "capsule": capsule,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref() -> dict[str, Any]:
        if not argv:
            return _res("error", exit_code=2, error_kind="missing_action", error_detail="action")
        if argv[0] == "-h" or (len(argv[0]) >= 3 and "--help".startswith(argv[0])):
            return _res("help")
        action = argv[0]
        if action == "refresh":
            flags = _REFRESH_CLI_FLAGS
        elif action == "check":
            flags = _CHECK_CLI_FLAGS
        else:
            return _res("error", exit_code=2, error_kind="invalid_action", error_detail=action)
        project = rules = evidence = output = capsule = None
        extras: list[str] = []
        after_dd, idx = False, 1
        while idx < len(argv):
            tok = argv[idx]
            idx += 1
            if after_dd or tok == "--":
                after_dd = True
                extras.append(tok)
                continue
            if tok == "-h":
                return _res("help")
            if tok.startswith("-h"):
                return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            name, sep, inline = tok.partition("=")
            matched = next((f for f in flags if len(name) >= 3 and f.startswith(name)), None)
            if matched == "--help":
                return (_res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                        if sep else _res("help"))
            if matched is not None:
                if sep:
                    val = inline
                elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
                    val = argv[idx]
                    idx += 1
                else:
                    return _res("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
                if matched == "--project":
                    project = val
                elif matched == "--rules":
                    rules = val
                elif matched == "--evidence":
                    evidence = val
                elif matched == "--output":
                    output = val
                elif matched == "--capsule":
                    capsule = val
            else:
                extras.append(tok)
        missing = [k for k, v in (("--project", project), ("--rules", rules), ("--evidence", evidence)) if v is None]
        if missing:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail=", ".join(missing))
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        return _res("ok", action=action, project=project, rules=rules, evidence=evidence,
                    output=output, capsule=capsule)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return exact_capsule_policy("capsule-policy-cli-parse", {"argv": list(argv)}, fallback)


def plan_capsule_refresh_policy(
    evidence_name: str, *, output_matches_default: bool, docs_available: bool, ledger_valid: bool,
) -> dict[str, Any]:
    """Fail-closed refresh phase and default-capsule eligibility plan."""
    capsule_filename = (
        CAPSULE_FILENAME if evidence_name == "preflight.json"
        else f"{Path(evidence_name).stem}-{CAPSULE_FILENAME}"
    )
    fallback = {
        "capsule_filename": capsule_filename,
        "phase": "ready" if docs_available and ledger_valid else "preflight",
        "native_refresh_eligible": evidence_name == "preflight.json" and bool(output_matches_default),
    }
    return exact_capsule_policy("capsule-refresh-policy", {
        "mode": "phase_plan", "evidence_name": evidence_name,
        "output_matches_default": bool(output_matches_default),
        "docs_available": bool(docs_available), "ledger_valid": bool(ledger_valid),
    }, fallback)


def refresh_execution_capsule(
    project: Path,
    rules: Path,
    evidence_path: Path,
    route: dict[str, Any],
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Create or refresh a capsule bound to the current local execution state."""

    project = project.resolve()
    rules = rules.resolve()
    evidence_path = evidence_path.resolve()
    selected_output = (output_path or capsule_path_for_evidence(evidence_path)).resolve()
    project_git, rules_git = git_states_for_paths(project, rules)
    docs = current_required_docs(rules, route)
    ledger_path = gate_evidence_path_for_preflight(evidence_path)
    ledger_failures = gate_ledger_failures(ledger_path, evidence_path, route)
    observed: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "route_fingerprint": route_fingerprint(route),
        "request_fingerprint": request_fingerprint(_request_intake(evidence_path)),
        "required_docs": docs,
        "project_git": project_git,
        "rules_git": rules_git,
    }
    plan = plan_capsule_refresh_policy(
        evidence_path.name,
        output_matches_default=(selected_output == evidence_path.with_name(CAPSULE_FILENAME)),
        docs_available=(docs is not None),
        ledger_valid=(not ledger_failures),
    )
    if plan["native_refresh_eligible"]:
        outbound = {"path": selected_output, "payload": observed}
        assert_no_continuation_outbound(outbound, boundary="execution_capsule")
        assert_no_continuation_outbound(outbound, boundary="artifact")
        result = write_native_capsule(selected_output, "capsule-refresh", {
            "observed": observed, "ledger_valid": not ledger_failures,
        })
        if result is not None:
            if set(result) != {"errno", "record"} or type(result["record"]) is not dict:
                raise OSError("native execution capsule refresh outcome could not be determined")
            return result["record"]

    capsule = {
        "schema_version": SCHEMA_VERSION,
        "created_at": observed["created_at"],
        "phase": plan["phase"],
        "route_fingerprint": observed["route_fingerprint"],
        "request_fingerprint": observed["request_fingerprint"],
        "preflight_evidence": file_hash_record(evidence_path),
        "required_docs": docs or [],
        "project_git": project_git,
        "rules_git": rules_git,
        "reuse_policy": REUSE_POLICY,
    }
    if ledger_path.is_file():
        capsule["gate_ledger"] = file_hash_record(ledger_path)
    _write_execution_capsule(selected_output, capsule)
    return capsule


def create_preflight_snapshot(
    rules: Path,
    route: dict[str, Any],
    request_intake: dict[str, Any],
) -> dict[str, Any]:
    """Capture the source-doc binding needed by a serial parent workflow.

    This deliberately excludes mutable worktree Git state.  That expensive
    state is only needed for a child-reuse capsule and is captured lazily by
    the handoff boundary.
    """

    rules = rules.resolve()
    try:
        names = required_docs_for_route(route)
    except (OSError, ValueError):
        names = []
    payload = {"route": route, "intake": request_intake}
    keys = {"route_fingerprint", "request_fingerprint"}
    if names:
        result = native_capsule_probe("capsule-snapshot", {**payload, "rules": str(rules), "docs": names})
        docs = (validated_doc_hashes(names, result["required_docs"])
                if type(result) is dict and result.keys() == keys | {"required_docs"} else None)
    else:
        result = native_capsule_probe("capsule-identities", payload)
        docs = [] if type(result) is dict and result.keys() == keys else None
    if docs is None or not all(is_sha256(result[key]) for key in keys):
        # Discard the entire reply on any mismatch. A second native probe could
        # bind an unrelated observation and costs another process on old installs.
        try:
            docs = [doc_hash_record(name, contained_doc_path(rules, name)) for name in names]
        except (OSError, ValueError):
            docs = []
        result = {"route_fingerprint": route_fingerprint(route),
                  "request_fingerprint": request_fingerprint(request_intake)}
    return {
        "schema_version": PREFLIGHT_SNAPSHOT_SCHEMA_VERSION,
        "route_fingerprint": result["route_fingerprint"],
        "request_fingerprint": result["request_fingerprint"],
        "required_docs": docs,
    }


def synchronize_execution_capsule_gate_ledger(
    capsule: dict[str, Any],
    evidence_path: Path,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Update only the ledger record after binding pre-existing gate evidence.

    Preflight must write request-intake evidence before a ready capsule exists,
    then bind that entry to the new capsule.  Recomputing the complete capsule
    after that binding would repeat the full worktree hash walk even though the
    ledger is the only changed input.  Keep the ready snapshot intact and
    atomically refresh just its ledger hash instead.
    """

    evidence_path = evidence_path.resolve()
    selected_output = (output_path or capsule_path_for_evidence(evidence_path)).resolve()
    ledger_path = gate_evidence_path_for_preflight(evidence_path)
    if not ledger_path.is_file():
        raise FileNotFoundError(f"execution capsule gate ledger is missing: {ledger_path}")
    updated = dict(capsule)
    updated["gate_ledger"] = file_hash_record(ledger_path)
    _write_execution_capsule(selected_output, updated)
    return updated


def _write_execution_capsule(path: Path, payload: dict[str, Any]) -> None:
    assert_no_continuation_outbound(
        {"path": path, "payload": payload},
        boundary="execution_capsule",
    )
    atomic_write_json(path, payload, native_capsule=True)


def read_execution_capsule(path: Path) -> dict[str, Any]:
    """Read a capsule without raising for a missing or malformed JSON file."""

    if type(path) is type(Path()):
        eligible = path.name == CAPSULE_FILENAME and path.parent.parent.name == "runs"
        if exact_capsule_policy("capsule-state-policy", {
            "mode": "native_io_admit", "submode": "path_eligible",
            "filename": path.name, "grandparent_name": path.parent.parent.name,
        }, {"eligible": eligible})["eligible"]:
            native = native_capsule_probe("capsule-read", {"path": str(path)})
            if native is not None and type(native.get("record")) is dict:
                return native["record"]
    return read_json_object(path)


def validate_execution_capsule(
    capsule: dict[str, Any],
    project: Path,
    rules: Path,
    evidence_path: Path,
    route: dict[str, Any],
) -> list[str]:
    """Return invalidation reasons; an empty list means reusable."""

    evidence_path = evidence_path.resolve()
    return _validate_execution_capsule(
        capsule,
        project.resolve(),
        rules.resolve(),
        evidence_path,
        route,
    )


def _load_route(evidence_path: Path) -> dict[str, Any]:
    payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    route = payload.get("route") if isinstance(payload, dict) else None
    if not isinstance(route, dict):
        raise ValueError("preflight evidence does not contain a route manifest")
    return route


def _request_intake(evidence_path: Path) -> dict[str, Any]:
    """Read only the preflight's request-identity fields for capsule binding."""

    payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    intake = payload.get("request_intake") if isinstance(payload, dict) else None
    return dict(intake) if isinstance(intake, dict) else {}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh or check an execution capsule.")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("refresh", "check"):
        command = commands.add_parser(action)
        command.add_argument("--project", type=Path, required=True)
        command.add_argument("--rules", type=Path, required=True)
        command.add_argument("--evidence", type=Path, required=True)
    commands.choices["refresh"].add_argument("--output", type=Path)
    commands.choices["check"].add_argument("--capsule", type=Path)
    return parser


def _check_report(path: str | None, reasons: list[str]) -> dict:
    report = {"reusable": not reasons, "reasons": reasons}
    if path is not None:
        report["capsule"] = path
    fallback = {"report": report, "exit": int(bool(reasons))}
    if len(reasons) > 256:
        return fallback
    try:
        if sum(len(text.encode("utf-8")) for text in [path or "", *reasons]) <= 65536:
            return exact_capsule_policy("capsule-check-report", {
                "capsule": path, "reasons": reasons,
            }, fallback)
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return fallback


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    if isinstance(raw, list) and raw[:1] != ["check"] and all(type(a) is str for a in raw):
        validate_capsule_cli_args(raw)
    args = _parser().parse_args(argv)
    try:
        if args.action == "check":
            options = [
                f"--project={args.project}", f"--rules={args.rules}",
                f"--evidence={args.evidence}",
            ]
            if args.capsule is not None:
                options.append(f"--capsule={args.capsule}")
            native = native_capsule_probe("capsule-check", {"options": options})
            if native is not None:
                accept_ref = (
                    set(native) == {"capsule", "reasons", "reusable"}
                    and type(native["capsule"]) is str and native["reasons"] == []
                    and native["reusable"] is True
                )
                if exact_capsule_policy("capsule-state-policy", {
                    "mode": "native_io_admit", "submode": "check_reply", "reply": native,
                }, {"accept": accept_ref})["accept"]:
                    print(json.dumps(native, sort_keys=True))
                    return 0
        evidence = args.evidence.resolve()
        route = _load_route(evidence)
        if args.action == "refresh":
            output = args.output.resolve() if args.output else capsule_path_for_evidence(evidence)
            capsule = refresh_execution_capsule(
                args.project, args.rules, evidence, route, output_path=output
            )
            print(json.dumps({"capsule": str(output), "phase": capsule["phase"]}, sort_keys=True))
            return 0
        capsule_path = args.capsule.resolve() if args.capsule else capsule_path_for_evidence(evidence)
        failures = validate_execution_capsule(
            read_execution_capsule(capsule_path),
            args.project,
            args.rules,
            evidence,
            route,
        )
        outcome = _check_report(str(capsule_path), failures)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        outcome = _check_report(None, [str(error)])
    print(json.dumps(outcome["report"], sort_keys=True))
    return outcome["exit"]


if __name__ == "__main__":
    raise SystemExit(main())
