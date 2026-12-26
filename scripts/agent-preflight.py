#!/usr/bin/env python3
"""Create executable preflight evidence for Moru Core tasks."""

from __future__ import annotations


import argparse
import functools
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule import create_preflight_snapshot
from agent_disk_headroom import disk_headroom
from agent_hq_report import hq_run_id_from_env
from agent_execution_capsule_state import atomic_write_json
from support.stage_timing import stage
from agent_project_route_docs import project_route_docs
from agent_route_state import request_fingerprint
from agent_block_lessons import recurring_lines
from agent_global_lessons import lesson_summary, state_home
from agent_skill_backlog import skill_backlog_notice
from agent_runtime_session import cli_runtime_session_scope, runtime_session
from agent_hook_gate_records import reset_and_record_preflight_gate
from agent_preflight_runtime import (
    active_runtime_label,
    check_agent_hooks,
)
from workflow_spill import write_spill_label
from agent_vibeguard_cache import cached_vibeguard, skipped_vibeguard
from agent_worker_evidence import (
    claim_worker_reservation,
    worker_reservation_matches,
)
from agent_workspace_policy import is_git_status_review_only, non_git_writing_workspace_note
from support.global_state import project_scoped_state_error, project_state_dir_target
from support.native_probe_transport import NativeProbe
from workflow_catalog import COMMANDS, CONCERNS, PLATFORM_CONCERNS, PLATFORMS, SPILL_ROUTE_LABELS
from workflow_common import unique
from workflow_doc_surfaces import extract_request_surface_paths, git_status_surface_paths
from workflow_classified_exemption import (
    classified_intake_decision,
    parent_evidence_path,
)
from workflow_intent_dual_run import route_intake_decision
from workflow_intent_envelope import read_approval_record, read_intent_envelope
from workflow_request import infer_concerns_from_request, inferred_concern_note
from workflow_platform_inference import infer_platform, infer_project_platform
from workflow_effect_policy import route_minimum_effect
from workflow_route import resolve_docs


from agent_command_runtime import (
    parse_overall_record as parse_overall,
    run_command,
    vibeguard_command,
)


def route_command(args: argparse.Namespace, moru_root: Path) -> list[str]:
    script = str(moru_root / "scripts" / "workflow.py")
    project = str(args.project.resolve())
    req_val = args.request
    ev_val = args.classification_evidence
    can_native = (
        type(script) is str and bool(script)
        and type(args.command) is str and bool(args.command)
        and type(project) is str and bool(project)
        and (type(req_val) is str or (args.request_classified and req_val is None))
        and (type(ev_val) is str or (not args.request_classified and ev_val is None))
    )
    if can_native:
        reply = NativeProbe.request("--completion-probe", "preflight-route-command", {
            "script": script,
            "command": args.command,
            "project": project,
            "request": req_val or "",
            "request_classified": bool(args.request_classified),
            "classification_evidence": ev_val or "",
            "continuation_scope": str(getattr(args, "continuation_scope", "") or ""),
            "intent_envelope": str(getattr(args, "intent_envelope", "") or ""),
            "approval_record": str(getattr(args, "approval_record", "") or ""),
            "runtime_session_id": str(getattr(args, "runtime_session_id", "") or ""),
            "parent_evidence": str(args.parent_evidence) if getattr(args, "parent_evidence", None) else "",
            "platforms": list(args.platform),
            "concerns": list(args.concern),
            "surface_paths": list(args.surface_path),
        })
        if (
            isinstance(reply, dict) and set(reply) == {"argv"}
            and type(reply["argv"]) is list and all(type(item) is str for item in reply["argv"])
            and len(reply["argv"]) >= 8 and reply["argv"][:4] == ["python3", script, "route", args.command]
        ):
            return reply["argv"]
    command = ["python3", script, "route", args.command, "--format", "json", "--project", project]
    if args.request_classified:
        command.extend(["--request-classified", "--classification-evidence", args.classification_evidence])
        if args.request:
            command.extend(["--request", args.request])
    else:
        command.extend(["--request", args.request])
    for flag, attr in (
        ("--continuation-scope", "continuation_scope"),
        ("--intent-envelope", "intent_envelope"),
        ("--approval-record", "approval_record"),
        ("--runtime-session-id", "runtime_session_id"),
    ):
        val = getattr(args, attr, "")
        if val:
            command.extend([flag, val])
    if getattr(args, "parent_evidence", None):
        command.extend(["--parent-evidence", str(args.parent_evidence)])
    for flag, items in (
        ("--platform", args.platform),
        ("--concern", args.concern),
        ("--surface-path", args.surface_path),
    ):
        for item in items:
            command.extend([flag, item])
    return command


def route_result(
    args: argparse.Namespace,
    moru_root: Path,
    project: Path,
    git_status: dict[str, Any],
) -> dict[str, Any]:
    command = route_command(args, moru_root)
    try:
        route, error, returncode = route_payload(args, git_status)
    except Exception as error:
        return {
            "command": command,
            "cwd": str(project),
            "returncode": 1,
            "stdout": "",
            "stderr": f"{error.__class__.__name__}: {error}",
            "in_process": True,
        }
    return {
        "command": command,
        "cwd": str(project),
        "returncode": returncode,
        "stdout": json.dumps(route, indent=2, sort_keys=True) if route else "",
        "stderr": error,
        "in_process": True,
    }


def route_payload(
    args: argparse.Namespace,
    git_status: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str, int]:
    if args.request_classified and not args.classification_evidence:
        return (
            None,
            "Route --request-classified requires --classification-evidence so request intake cannot be skipped silently.",
            2,
        )
    project_root = args.project.expanduser().resolve()
    request_classification, failures = route_intake_decision(
        args.command,
        read_intent_envelope(getattr(args, "intent_envelope", "")),
        approval=read_approval_record(getattr(args, "approval_record", "")),
        request_fingerprint=request_fingerprint(request_intake(args)),
        runtime_session_id=str(getattr(args, "runtime_session_id", "") or ""),
        project=project_root,
        request_text=str(getattr(args, "request", "") or ""),
        continuation_scope=str(getattr(args, "continuation_scope", "") or ""),
    )
    if failures:
        return None, "\n".join(failures), 2
    if request_classification is None:
        # A capsule may reuse prior intake only after the envelope boundary has
        # allowed this route. Question-resolution routes are the sole no-envelope
        # path and still use the established classification rules.
        request_classification, block_reason = classified_intake_decision(
            args.command,
            args.request,
            args.request_classified,
            args.classification_evidence or "",
            getattr(args, "continuation_scope", ""),
            project=project_root,
            rules=getattr(args, "rules", None),
            parent_evidence=parent_evidence_path(
                project_root, getattr(args, "parent_evidence", None)
            ),
        )
        if block_reason:
            stderr = block_reason
            if request_classification:
                stderr += (
                    "\nClassification: "
                    f"{request_classification['clarity']} / "
                    f"response_mode: {request_classification['response_mode']} / "
                    f"grill_me: {str(request_classification['grill_me']).lower()}"
                )
            return None, stderr, 2

    intent_text = args.request or args.classification_evidence or ""
    inferred_concerns = infer_concerns_from_request(intent_text)
    if args.request_classified and args.classification_evidence and args.request:
        # Classification evidence describes the resolved scope, and it used to be
        # the only intent text available. Now that a request is always required
        # alongside the flag, keep inferring concerns from the evidence too so a
        # scope named only there does not silently drop its route concern.
        inferred_concerns = unique(
            [*inferred_concerns, *infer_concerns_from_request(args.classification_evidence)]
        )
    concerns = unique([*args.concern, *inferred_concerns])
    newly_inferred = [concern for concern in inferred_concerns if concern not in args.concern]
    surface_paths = unique(args.surface_path)
    surface_candidates = {
        "request_paths": [
            path
            for path in extract_request_surface_paths(intent_text)
            if path not in surface_paths
        ],
        "dirty_paths": [
            path
            for path in git_status_surface_paths((git_status or {}).get("stdout", ""))
            if path not in surface_paths
        ],
    }
    # Intake above has already bound and authorized the current request plus
    # continuation. Reuse its scope for document selection only, without
    # promoting contextual words to explicit concerns or action authority.
    document_context = "\n".join(filter(None, (
        intent_text, getattr(args, "continuation_scope", ""),
    )))
    resolved_platform = (
        args.platform[-1]
        if args.platform
        else infer_platform(
            args.request or "", getattr(args, "continuation_scope", "")
        )
        or infer_project_platform(args.project.resolve())
    )
    route = resolve_docs(
        args.command,
        resolved_platform,
        concerns,
        request_classification=request_classification,
        request_classified=args.request_classified,
        classification_evidence=args.classification_evidence or "",
        request_text=document_context,
        surface_paths=surface_paths,
        project_root=args.project.resolve(),
        inferred_concerns=newly_inferred,
    )
    if newly_inferred:
        route["inferred_concerns"] = newly_inferred
        notes = route.get("notes")
        if isinstance(notes, list):
            notes.append(inferred_concern_note(newly_inferred))
    if any(surface_candidates.values()):
        route["surface_candidates"] = surface_candidates
        notes = route.get("notes")
        if isinstance(notes, list):
            notes.append(
                "Request and dirty paths are discovery candidates only. Verify the change "
                "owner before passing a path through --surface-path."
            )
    return route, "", 1 if route["missing"] or route.get("blocking") else 0


def write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_json(path, payload)


def build_parser(moru_root: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run route, git status, and VibeGuard before agent work."
    )
    parser.add_argument("--command", required=True, choices=sorted(COMMANDS), help="workflow.py route command")
    parser.add_argument("--request", help="current user request")
    parser.add_argument(
        "--intent-envelope",
        default="",
        help=(
            "runtime intent envelope as JSON or a path to it; when supplied it "
            "is the authority for intent, target and effect"
        ),
    )
    parser.add_argument(
        "--approval-record",
        "--user-approval",
        dest="approval_record",
        default="",
        help=(
            "separate bound user-approval record as JSON or a path; "
            "--user-approval is a compatibility alias; required when the "
            "effective route reaches git_write or above"
        ),
    )
    parser.add_argument(
        "--runtime-session-id",
        default="",
        help="current opaque runtime session id that must match the intent envelope",
    )
    parser.add_argument(
        "--runtime",
        default="",
        help="explicit runtime name for CLI session binding when no session env var is set",
    )
    parser.add_argument(
        "--owner-message-evidence",
        default="",
        help="owner message claim (session_id, message_id or timestamp, quote) that start already validated",
    )
    parser.add_argument(
        "--continuation-scope",
        default="",
        help=(
            "bounded prior scope for a terse follow-up; supplies target identity "
            "without changing current-request question, action, or risk signals"
        ),
    )
    parser.add_argument(
        "--request-classified",
        action="store_true",
        help=(
            "delegated-worker only: reuse request intake from a ready, valid, "
            "matching parent capsule; also pass the exact bound --request"
        ),
    )
    parser.add_argument(
        "--classification-evidence",
        help=(
            "required with --request-classified; describes the matching parent's "
            "resolved classification or answer-first handling"
        ),
    )
    parser.add_argument("--platform", action="append", choices=sorted(PLATFORMS), default=[])
    parser.add_argument(
        "--surface-path",
        action="append",
        default=[],
        help=(
            "repository-verified change-owner path; can be repeated. Request and "
            "dirty paths remain candidates until owner proof is recorded"
        ),
    )
    parser.add_argument(
        "--concern",
        action="append",
        choices=sorted(set(CONCERNS) | {key[1] for key in PLATFORM_CONCERNS}),
        default=[],
    )
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--rules", type=Path, default=moru_root)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="declare a non-mutating analysis run and skip VibeGuard audits",
    )
    parser.add_argument(
        "--parent-evidence",
        type=Path,
        help=(
            "parent preflight evidence whose execution capsule may honor "
            "--request-classified; defaults to <project>/.moru/preflight.json"
        ),
    )
    parser.add_argument(
        "--worker-reservation-token",
        default="",
        help="opaque token issued by the parent handoff for this worker evidence path",
    )
    return parser


def resolve_evidence_path(args: argparse.Namespace, project: Path) -> Path:
    _enforce_worker_environment(args)
    # Project-scoped state must land in a project. Silently creating it
    # elsewhere is what put a 54 KB preflight.json in the global ~/.moru and left
    # the Stop gate demanding a finish for $HOME. A missing .moru is fine -- a
    # fresh repo has none yet; only the global install directory is refused.
    scope_error = project_scoped_state_error(project)
    if scope_error:
        raise ValueError(scope_error)
    if not args.evidence:
        return project_state_dir_target(project) / "preflight.json"
    requested = args.evidence.expanduser().absolute()
    worker_root = project_state_dir_target(project) / "workers"
    lexical_worker_root = project_state_dir_target(args.project.expanduser().absolute()) / "workers"
    try:
        try:
            relative = requested.relative_to(worker_root)
        except ValueError:
            relative = requested.relative_to(lexical_worker_root)
    except ValueError:
        has_token = bool(args.worker_reservation_token)
        err = _worker_evidence_error(
            under_root=False, parts_len=0, filename=requested.name, root_symlink=False,
            parent_dir=True, parent_symlink=False, has_token=has_token, token_matches=False,
        )
        if err:
            raise ValueError(err)
        return requested.resolve()
    requested = worker_root / relative
    parts_len = len(relative.parts)
    filename = relative.parts[-1] if relative.parts else ""
    root_symlink = worker_root.resolve() != worker_root
    parent_dir = requested.parent.is_dir()
    parent_symlink = requested.parent.resolve() != requested.parent if parent_dir else False
    has_token = bool(args.worker_reservation_token)
    token_matches = (
        parts_len == 2 and filename == "preflight.json" and not root_symlink
        and parent_dir and not parent_symlink and has_token
        and worker_reservation_matches(requested.parent, args.worker_reservation_token)
    )
    err = _worker_evidence_error(
        under_root=True, parts_len=parts_len, filename=filename, root_symlink=root_symlink,
        parent_dir=parent_dir, parent_symlink=parent_symlink,
        has_token=has_token, token_matches=token_matches,
    )
    if err:
        raise ValueError(err)
    return requested


def _worker_evidence_error(
    *, under_root: bool, parts_len: int, filename: str, root_symlink: bool,
    parent_dir: bool, parent_symlink: bool, has_token: bool, token_matches: bool,
) -> str:
    must_fail = (
        has_token if not under_root else (
            parts_len != 2 or filename != "preflight.json" or root_symlink
            or not parent_dir or parent_symlink or not has_token or not token_matches
        )
    )
    reply = NativeProbe.request("--completion-probe", "preflight-worker-evidence", {
        "under_worker_root": under_root, "relative_parts_len": parts_len,
        "filename": filename, "root_is_symlink": root_symlink,
        "parent_is_dir": parent_dir, "parent_is_symlink": parent_symlink,
        "has_token": has_token, "token_matches": token_matches,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
    ):
        return reply["error"]
    if not under_root:
        return "worker reservation tokens are valid only under the project worker evidence root" if has_token else ""
    if parts_len != 2 or filename != "preflight.json":
        return "worker evidence must use one reserved worker directory and preflight.json"
    if root_symlink:
        return "worker evidence root must not resolve through a symlink"
    if not parent_dir or parent_symlink:
        return "worker evidence directory must already be exclusively reserved and must not be a symlink"
    if not has_token:
        return "worker evidence requires a single-use worker reservation token"
    if not token_matches:
        return "worker reservation token does not match this evidence path"
    return ""


def claim_worker_evidence_reservation(
    args: argparse.Namespace,
    evidence_path: Path,
    project: Path,
) -> None:
    if not args.worker_reservation_token:
        return
    worker_root = project_state_dir_target(project) / "workers"
    try:
        evidence_path.relative_to(worker_root)
    except ValueError:
        return
    if not claim_worker_reservation(
        evidence_path.parent,
        args.worker_reservation_token,
    ):
        raise ValueError(
            "worker reservation token was already claimed or does not match this evidence path"
        )


def _enforce_worker_environment(args: argparse.Namespace) -> None:
    enforcement = os.environ.get("MORU_CAPABILITY_ENFORCEMENT", "")
    parent_readonly = os.environ.get("MORU_PARENT_EVIDENCE_READONLY", "")
    expected = os.environ.get("MORU_WORKER_EVIDENCE", "")
    expected_path = str(Path(expected).expanduser().resolve()) if expected else ""
    actual = str(args.evidence.expanduser().resolve()) if (expected and args.evidence) else None
    expected_token = os.environ.get("MORU_WORKER_RESERVATION_TOKEN", "")
    actual_token = str(getattr(args, "worker_reservation_token", "") or "")
    must_fail = (
        parent_readonly == "1"
        or (not expected and bool(enforcement) and enforcement != "worker-evidence-and-state")
        or (
            bool(expected)
            and (
                enforcement != "worker-evidence-and-state"
                or actual != expected_path
                or not expected_token
                or actual_token != expected_token
            )
        )
    )
    reply = NativeProbe.request("--completion-probe", "preflight-worker-env", {
        "enforcement": enforcement, "parent_readonly": parent_readonly,
        "expected_evidence": expected_path, "actual_evidence": actual,
        "expected_token": expected_token, "actual_token": actual_token,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
    ):
        if reply["error"]:
            raise ValueError(reply["error"])
        return
    if parent_readonly == "1":
        if enforcement != "parent-evidence-readonly":
            raise ValueError("reusable worker is missing parent-evidence-readonly enforcement")
        raise ValueError(
            "this worker received a reusable parent capsule and cannot create or overwrite parent evidence"
        )
    if not expected:
        if enforcement and enforcement != "worker-evidence-and-state":
            raise ValueError("worker capability enforcement scope is unsupported")
        return
    if enforcement != "worker-evidence-and-state":
        raise ValueError("isolated worker is missing worker-evidence-and-state enforcement")
    if actual != expected_path:
        raise ValueError("worker start must use the launcher-issued isolated evidence path")
    if not expected_token or actual_token != expected_token:
        raise ValueError("worker start must use the launcher-issued single-use reservation token")


def request_intake(args: argparse.Namespace) -> dict[str, Any]:
    intake = {
        "request": args.request or "",
        "continuation_scope": getattr(args, "continuation_scope", "") or "",
        "request_classified": args.request_classified,
        "classification_evidence": args.classification_evidence or "",
    }
    owner_message = getattr(args, "owner_message_evidence", "") or ""
    if owner_message:
        # Only the parsed claim is kept; the retirement gate verifies its provenance.
        from agent_checkout_owner_message import parse_owner_message

        intake["owner_message"] = parse_owner_message(owner_message)
    return intake


def parse_route_payload(route_result: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if route_result["returncode"] != 0:
        return None, ""
    try:
        return json.loads(route_result["stdout"]), ""
    except json.JSONDecodeError as error:
        return None, str(error)


def route_command_record(
    route_result: dict[str, Any], route_payload: dict[str, Any] | None
) -> dict[str, Any]:
    """Drop the copy of the route that this evidence file already holds.

    The route is resolved in this process; the JSON string in `stdout` is that
    same object dumped so the reader below can parse it straight back. Writing
    both put the whole route in the file twice -- 32 KB of a 74 KB preflight,
    43% of it -- and the two copies say the same thing by construction.

    `stdout` is kept whenever it is the only account of what happened: a route
    that failed, or one whose output could not be parsed. There the string is
    the diagnostic, and `route` is empty. The key is omitted rather than
    emptied, because an empty `stdout` beside a zero return code reads as a
    route that printed nothing.
    """

    if route_result.get("returncode") != 0 or route_payload is None:
        return route_result
    return {key: value for key, value in route_result.items() if key != "stdout"}


def _evidence_plan(
    result: dict[str, Any], route: dict[str, Any] | None, failures: list[str]
) -> tuple[dict[str, Any], bool]:
    """Project ordered command fields without sending route or diagnostic values."""
    snapshot = not failures and bool(route)
    status = result.get("returncode")
    if type(status) is int and (route is None or type(route) is dict) and all(
        type(key) is str for key in result
    ):
        reply = NativeProbe.request("--completion-probe", "preflight-evidence-plan", {
            "status": status,
            "fields": list(result),
            "route": "absent" if route is None else ("present" if route else "empty"),
            "failed": bool(failures),
        })
        if type(reply) is dict and reply.keys() == {"fields", "snapshot"}:
            keep_stdout = status != 0 or route is None
            fields = reply["fields"]
            if reply["snapshot"] is snapshot and fields == [
                key for key in result if keep_stdout or key != "stdout"
            ]:
                return {key: result[key] for key in fields}, reply["snapshot"]
    return route_command_record(result, route), snapshot


def collect_failures(
    route_result: dict[str, Any],
    route_payload: dict[str, Any] | None,
    route_parse_error: str,
    git_status: dict[str, Any],
    vibeguard: dict[str, Any],
    hook_failures: list[str],
) -> list[str]:
    route_status = route_result.get("returncode")
    git_code = git_status.get("returncode")
    audit_code = vibeguard.get("returncode")
    if route_payload is None or isinstance(route_payload, dict):
        missing = route_payload.get("missing") if route_payload else None
        if route_status or route_parse_error or missing or git_code or audit_code or hook_failures:
            native = NativeProbe.request("--completion-probe", "preflight-failures", {
                "route_status": route_status,
                "route_stdout": route_result.get("stdout", "") if route_status else "",
                "route_stderr": route_result.get("stderr", "") if route_status else "",
                "route_parse_error": route_parse_error,
                "route_missing": missing,
                "git_status": git_code,
                "git_review_only": git_status.get("review_only", False),
                "audit_status": audit_code,
                "hook_failures": hook_failures,
            })
            if native is not None and set(native) == {"failures"}:
                result = native["failures"]
                if isinstance(result, list) and all(isinstance(item, str) for item in result):
                    return result
    return _collect_failures_python(route_result, route_payload, route_parse_error, git_status, vibeguard, hook_failures)


def _collect_failures_python(
    route_result: dict[str, Any],
    route_payload: dict[str, Any] | None,
    route_parse_error: str,
    git_status: dict[str, Any],
    vibeguard: dict[str, Any],
    hook_failures: list[str],
) -> list[str]:
    failures: list[str] = []
    if route_result["returncode"] != 0:
        route_reason = " ".join(
            (route_result.get("stdout", "") + " " + route_result.get("stderr", "")).split()
        )
        failures.append(
            "workflow route failed" + (f": {route_reason[:400]}" if route_reason else "")
        )
    elif route_parse_error:
        failures.append("workflow route output was not valid JSON")
    elif route_payload and route_payload.get("missing"):
        failures.append("workflow route reported missing documents")
    if git_status["returncode"] != 0 and not git_status.get("review_only"):
        failures.append("git status failed")
    if vibeguard["returncode"] != 0:
        failures.append("VibeGuard audit failed")
    failures.extend(hook_failures)
    return failures


def effective_read_only(command: str, requested: bool) -> bool:
    expected_floor = route_minimum_effect(command)
    expected = bool(requested) or expected_floor == "read"
    reply = NativeProbe.request("--completion-probe", "preflight-read-only-mode", {
        "command": command, "requested_read_only": bool(requested),
    })
    if (
        isinstance(reply, dict) and set(reply) == {"route_minimum_effect", "read_only", "skip_vibeguard"}
        and reply["route_minimum_effect"] == expected_floor
        and type(reply["read_only"]) is bool and type(reply["skip_vibeguard"]) is bool
        and reply["read_only"] is expected and reply["skip_vibeguard"] is expected
    ):
        return reply["read_only"]
    return expected


def _attach_project_route_docs(preflight: dict, project: Path, route: dict) -> None:
    project_docs = project_route_docs(project, str(route.get("command") or ""))
    if project_docs:
        preflight["project_route_docs"] = project_docs


def run_preflight(args: argparse.Namespace, moru_root: Path) -> int:
    with cli_runtime_session_scope(
        getattr(args, "runtime_session_id", ""),
        getattr(args, "runtime", ""),
    ):
        return _run_preflight_scoped(args, moru_root)


def _hq_binding() -> dict[str, str]:
    """The HQ task id links later attempts of the same task; it grants nothing."""
    hq_run_id = hq_run_id_from_env()
    return {"hq_run_id": hq_run_id} if hq_run_id else {}


def _warn_disk_headroom(disk: dict) -> None:
    if disk["cleanupRecommended"]:
        print(f"WARN: {disk['status']}, {disk['freeBytes']} bytes free; cleanup recommended", file=sys.stderr)


def _run_preflight_scoped(args: argparse.Namespace, moru_root: Path) -> int:
    project = args.project.resolve()
    rules = args.rules.resolve()
    evidence_path = resolve_evidence_path(args, project)
    read_only = effective_read_only(args.command, args.read_only)

    with stage("git_status"):
        git_status = run_command(["git", "status", "--short", "--untracked-files=all"], project)
    if is_git_status_review_only(project, git_status):
        git_status["review_only"] = True
        git_status["review_note"] = non_git_writing_workspace_note(project)
    with stage("route"):
        route_result_payload = route_result(args, moru_root, project, git_status)
        route_payload, route_parse_error = parse_route_payload(route_result_payload)
    if route_result_payload["returncode"] == 0:
        claim_worker_evidence_reservation(args, evidence_path, project)
    with stage("vibeguard"):
        vibeguard = (
            skipped_vibeguard(project)
            if read_only
            else cached_vibeguard(
                project=project,
                rules=rules,
                run_command=run_command,
                vibeguard_command=vibeguard_command,
                parse_overall=parse_overall,
                git_status_result=git_status,
            )
        )
    global_lessons = lesson_summary()

    preflight = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "moru_root": str(moru_root),
        "project": str(project),
        "rules": str(rules),
        "request_intake": request_intake(args),
        "execution_mode": {"read_only": read_only},
        "disk_headroom": disk_headroom(project),
        "route": route_payload,
        "route_parse_error": route_parse_error,
        "route_command": route_result_payload,
        "git_status": git_status,
        "vibeguard": vibeguard,
        "global_lessons": global_lessons,
        "runtime_session": runtime_session(), **_hq_binding(),
    }
    with stage("runtime_hooks"):
        hook_warnings, hook_failures = check_agent_hooks(moru_root)
    failures = collect_failures(
        route_result_payload, route_payload, route_parse_error,
        git_status, vibeguard, hook_failures,
    )
    preflight["route_command"], bind_snapshot = _evidence_plan(
        route_result_payload, route_payload, failures
    )
    if bind_snapshot:
        try:
            with stage("snapshot"):
                preflight["execution_snapshot"] = create_preflight_snapshot(
                    rules,
                    route_payload,
                    preflight.get("request_intake") or {},
                )
                _attach_project_route_docs(preflight, project, route_payload)
        except (OSError, RuntimeError, ValueError) as error:
            failures.append(f"preflight snapshot initialization failed: {error}")
    # Publish once, including diagnostics on failure, before binding the ledger.
    with stage("evidence_write"):
        write_json(evidence_path, preflight)
    if _gate_outcome(bool(failures), bool(route_payload))[0]:
        try:
            with stage("gate_init"):
                reset_and_record_preflight_gate(evidence_path, preflight)
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
            failures.append(f"preflight gate ledger initialization failed: {error}")

    print(f"Preflight evidence: {evidence_path}")
    if not runtime_session():
        # Silently writing an empty session leaves the Claude gate denying every
        # edit later, far from the cause. Say it here, where start can be rerun.
        print(
            "WARNING: no runtime session id in this environment; the Claude edit gate "
            "will deny edits until start runs with CLAUDE_CODE_SESSION_ID set.",
            file=sys.stderr,
        )
    if route_payload:
        print(f"Route: {route_payload.get('command')} gates={route_payload.get('gates')}")
    print(f"VibeGuard overall: {vibeguard['overall']['status']}")
    lessons_line = (
        "Global lessons: "
        f"accepted={len(global_lessons['accepted'])} "
        f"promoted={len(global_lessons['promoted'])} "
        f"candidates={global_lessons['candidate_count']}"
    )
    top_recurrence = global_lessons.get("top_recurrence") or {}
    recurring = recurring_lines(global_lessons.get("recurring") or [])
    # The recurring lines already name the worst current signature; repeating
    # it on the summary line only costs tokens.
    if top_recurrence and not recurring:
        lessons_line += (
            f"; unrepaired recurrence: {top_recurrence['failure_type']} "
            f"x{top_recurrence['occurrence_count']} "
            f"({top_recurrence['promotion_status']}, lesson {top_recurrence['lesson_id']})"
        )
    print(lessons_line)
    for line in recurring:
        print(line)
    backlog_line = skill_backlog_notice(state_home())
    if backlog_line:
        print(backlog_line)
    for warning in hook_warnings:
        print(f"WARN: {warning}", file=sys.stderr)
    _warn_disk_headroom(preflight["disk_headroom"])
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    return _preflight_result_with_label(failures, route_payload)


@functools.lru_cache(maxsize=4)
def _gate_outcome(failed: bool, routed: bool) -> tuple[bool, bool, int]:
    """Cache only immutable decisions, keyed by current failure and route presence."""
    accepted = routed and not failed
    expected = (accepted, accepted, int(failed))
    reply = NativeProbe.request("--completion-probe", "preflight-gate-outcome", {
        "failed": failed, "routed": routed,
    })
    if (type(reply) is dict and set(reply) == {"initialize_gate", "update_label", "exit_code"}
            and reply["initialize_gate"] is accepted and reply["update_label"] is accepted
            and type(reply["exit_code"]) is int and reply["exit_code"] == expected[2]):
        return reply["initialize_gate"], reply["update_label"], reply["exit_code"]
    return expected


def _preflight_result_with_label(failures: list[str], route: dict | None) -> int:
    """Only an accepted preflight may replace runtime workflow context."""
    # Gate initialization can add a failure after the evidence was written.
    _, update_label, code = _gate_outcome(bool(failures), bool(route))
    if update_label and route:
        task_type, stage = SPILL_ROUTE_LABELS[route["command"]]
        write_spill_label(task_type, stage)
    return code


def main() -> int:
    moru_root = Path(__file__).resolve().parents[1]
    parser = build_parser(moru_root)
    args = parser.parse_args()
    if args.request_classified and not args.classification_evidence:
        parser.error(
            "--request-classified requires --classification-evidence so request "
            "intake cannot be skipped silently"
        )
    if not args.request:
        parser.error("preflight requires --request with the real current request")
    try:
        return run_preflight(args, moru_root)
    except ValueError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
