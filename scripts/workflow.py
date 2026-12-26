#!/usr/bin/env python3
"""Resolve shared Moru Core workflow routes.

This CLI does not run project commands. It produces the document route and
gates an agent should use before it executes work in a target repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe

from workflow_catalog import COMMANDS, CONCERNS, PLATFORM_CONCERNS, PLATFORMS
from workflow_common import ROOT, unique
from workflow_classified_exemption import (
    classified_intake_decision,
    parent_evidence_path,
)
from agent_route_state import request_fingerprint, request_intake_from_args
from workflow_intent_dual_run import (
    classification_from_envelope,
    dual_run_decision,
    route_intake_decision,
)
from workflow_intent_envelope import read_approval_record, read_intent_envelope
from workflow_request import (
    classify_request,
    infer_concerns_from_request,
    inferred_concern_note,
    print_classification,
)
from workflow_advisory_echo import already_delivered, hook_session_id, record_delivery
from workflow_output import print_markdown, render_advisory_markdown
from workflow_route import resolve_docs
from workflow_search import print_query_results, search_docs_outcome
from workflow_spill import spill_label_for_args, write_spill_label

_WORK_KINDS = (
    "auto",
    "prd_design",
    "research",
    "analysis",
    "implementation",
    "complex_implementation",
    "repetitive",
    "final_review",
)


AUTO_COMMAND = "auto"


def _add_approval_record_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--approval-record",
        "--user-approval",
        dest="approval_record",
        default="",
        help=(
            "Separate bound user-approval record as JSON or a path. "
            "--user-approval is a compatibility alias; required when the "
            "effective route reaches git_write or above."
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Resolve Moru Core workflow routes.")
    parser.add_argument("--rules", type=Path, default=ROOT, help="Moru Core rules root directory.")
    subparsers = parser.add_subparsers(dest="action", required=True)

    _add_route_parser(subparsers)

    _add_dispatch_parser(subparsers)
    _add_dispatch_finalize_parser(subparsers)

    classify = subparsers.add_parser("classify", help="Classify request clarity and effort.")
    classify.add_argument("request", help="User request text to classify.")
    classify.add_argument("--continuation-scope", default="")
    classify.add_argument("--command", default="task")
    classify.add_argument(
        "--intent-envelope",
        default="",
        help="runtime intent envelope as JSON or a path to it; when given it decides",
    )
    _add_approval_record_argument(classify)
    classify.add_argument("--runtime-session-id", default="")
    classify.add_argument("--format", choices=("markdown", "json"), default="markdown")

    query = subparsers.add_parser("query", help="Search Moru Core docs by keyword relevance.")
    query.add_argument("terms", nargs="+", help="Search terms (space-separated keywords).")
    query.add_argument(
        "--max",
        type=int,
        default=8,
        dest="max_results",
        help="Maximum results to return (default: 8).",
    )
    query.add_argument("--format", choices=("markdown", "json"), default="markdown")
    query.add_argument(
        "--project",
        type=Path,
        help="Also search the organization guide bound to this project.",
    )
    query.add_argument("--rules", type=Path, default=argparse.SUPPRESS)
    from org_cli import add_org_parser

    add_org_parser(subparsers)

    subparsers.add_parser("list", help="List available commands, platforms, and concerns.")
    subparsers.add_parser("validate", help="Validate route references, markdown frontmatter, and links.")
    return parser


def _add_route_parser(subparsers: argparse._SubParsersAction) -> None:
    """Every option the `route` action takes.

    Split out of `build_parser`, which had grown past the block limit: one
    action's options were most of it, and the four other actions were hard
    to see past them.
    """

    route = subparsers.add_parser("route", help="Print a workflow route manifest.")
    route.add_argument(
        "command",
        choices=sorted(COMMANDS) + [AUTO_COMMAND],
        help=f"Task command profile, or {AUTO_COMMAND!r} to classify the prompt on stdin.",
    )
    route.add_argument(
        "--project",
        help="Target project root used for target-project readiness checks.",
    )
    route.add_argument("--platform", choices=sorted(PLATFORMS), help="Affected platform.")
    route.add_argument(
        "--concern",
        action="append",
        default=[],
        choices=sorted(set(CONCERNS) | {key[1] for key in PLATFORM_CONCERNS}),
        help="Affected concern. Can be repeated.",
    )
    route.add_argument("--request", help="Current user request text. Required for every non-advisory route.")
    route.add_argument(
        "--continuation-scope",
        default="",
        help=(
            "Bounded prior scope for a terse follow-up. It supplies target identity "
            "only and is never concatenated into the current request classifier."
        ),
    )
    route.add_argument(
        "--intent-envelope",
        default="",
        help=(
            "Runtime intent envelope as JSON or a path to it. When supplied it is "
            "the authority for intent, target and effect; the request text is not "
            "re-read to second-guess it."
        ),
    )
    _add_approval_record_argument(route)
    route.add_argument(
        "--runtime-session-id",
        default="",
        help="Current opaque runtime session id that must match the intent envelope.",
    )
    route.add_argument(
        "--surface-path",
        action="append",
        default=[],
        help="Repository-verified owner path; repeat to promote docs after owner proof.",
    )
    route.add_argument(
        "--request-classified",
        action="store_true",
        help=(
            "Delegated-worker only: reuse request intake from a ready, valid, "
            "matching parent execution capsule."
        ),
    )
    route.add_argument(
        "--classification-evidence",
        help=(
            "Required with --request-classified; describes the matching parent's "
            "resolved classification or answer-first handling."
        ),
    )
    route.add_argument("--rules", type=Path, default=argparse.SUPPRESS)
    route.add_argument(
        "--parent-evidence",
        type=Path,
        help=(
            "Parent preflight evidence whose execution capsule may honor "
            "--request-classified. Defaults to <project>/.moru/preflight.json."
        ),
    )
    route.add_argument(
        "--advisory",
        action="store_true",
        help=(
            "Print the document listing without writing label context or asserting request "
            "intake. An advisory route satisfies no downstream gate."
        ),
    )
    route.add_argument(
        "--hook-stdin",
        action="store_true",
        help=(
            "This call is a runtime prompt hook: read the hook payload on stdin for "
            "its session id, and replace an advisory route this session already "
            "received with a one-line reminder. Only the session id is read."
        ),
    )
    route.add_argument("--format", choices=("markdown", "json"), default="markdown")


def _add_dispatch_parser(subparsers: argparse._SubParsersAction) -> None:
    dispatch = subparsers.add_parser(
        "dispatch", help="Build a Codex task handoff from a workflow profile."
    )
    dispatch.add_argument("command", choices=sorted(COMMANDS), help="Task command profile.")
    dispatch.add_argument("--request", required=True, help="Current user request text.")
    dispatch.add_argument("--continuation-scope", default="")
    dispatch.add_argument("--intent-envelope", default="")
    _add_approval_record_argument(dispatch)
    dispatch.add_argument("--runtime-session-id", default="")
    dispatch.add_argument(
        "--request-classified",
        action="store_true",
        help=(
            "Delegated-worker only: reuse request intake from a ready, valid, "
            "matching parent execution capsule."
        ),
    )
    dispatch.add_argument(
        "--classification-evidence",
        default="",
        help="Resolved-scope evidence from that matching parent.",
    )
    dispatch.add_argument("--project", default=".", help="Target project root for the delegated Codex task.")
    dispatch.add_argument("--rules", type=Path, default=argparse.SUPPRESS)
    dispatch.add_argument("--evidence", type=Path)
    dispatch.add_argument("--worker-evidence", type=Path)
    dispatch.add_argument("--worker-reservation-token", default="")
    dispatch.add_argument("--work-kind", choices=_WORK_KINDS, default="auto")
    dispatch.add_argument(
        "--execution-phase", choices=("reasoning", "mechanical"), default="reasoning",
        help="mechanical: already resolved steps only; inherit the parent model with low worker reasoning.",
    )
    dispatch.add_argument("--complexity-evidence", default="")
    dispatch.add_argument("--platform", choices=sorted(PLATFORMS), help="Affected platform.")
    dispatch.add_argument(
        "--concern",
        action="append",
        default=[],
        choices=sorted(set(CONCERNS) | {key[1] for key in PLATFORM_CONCERNS}),
        help="Affected concern. Can be repeated.",
    )
    dispatch.add_argument("--format", choices=("markdown", "json"), default="markdown")
    dispatch.add_argument("--parent-model", default="")
    dispatch.add_argument("--parent-reasoning-effort", default="")
    dispatch.add_argument("--parent-sandbox-mode", default="")
    dispatch.add_argument("--require-isolation", action="store_true")
    dispatch.add_argument(
        "--worker-id",
        default="",
        help=(
            "Delegation-plan worker id. A worker the plan declares worktree-isolated "
            "dispatches isolated even without --require-isolation."
        ),
    )
    dispatch.add_argument(
        "--delegation-plan",
        type=Path,
        default=None,
        help="Delegation plan path (default: <project>/.moru/agent-delegation-plan.json).",
    )
    dispatch.add_argument("--heartbeat-interval-seconds", type=float, default=0)
    dispatch.add_argument("--require-test-selector", action="append", default=[],
                          help="Require an observed unittest selector in this worker's isolated checkout. Repeat up to 64 times.")
    dispatch.add_argument("--worker-test-directory", default=None,
                          help="Directory relative to the worker checkout (default: tests).")
    dispatch.add_argument("--execute", action="store_true")


def _add_dispatch_finalize_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    finalize = subparsers.add_parser(
        "dispatch-finalize",
        help="Verify lead integration and remove a completed worker worktree.",
    )
    finalize.add_argument("--project", default=".", help="Lead checkout root.")
    finalize.add_argument("--worktree", required=True, type=Path)
    finalize.add_argument(
        "--discard-ignored",
        action="store_true",
        help="Explicitly permit removal of ignored files inside the worker tree.",
    )
    finalize.add_argument("--format", choices=("markdown", "json"), default="markdown")


_MAX_CATALOG_ITEMS = 256
_MAX_CATALOG_SLUG = 128


def _bounded_catalog_names(items: list[str]) -> bool:
    return len(items) <= _MAX_CATALOG_ITEMS and all(
        type(item) is str and 0 < len(item) <= _MAX_CATALOG_SLUG
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in item)
        for item in items
    )


def print_supported_values() -> None:
    commands = list(COMMANDS)
    platforms = list(PLATFORMS)
    concerns = list(CONCERNS)
    platform_concerns = [key[1] for key in PLATFORM_CONCERNS]
    if all(_bounded_catalog_names(group) for group in (commands, platforms, concerns, platform_concerns)):
        reply = NativeProbe.request("--workflow-query-probe", "catalog-supported-values", {
            "commands": commands,
            "platforms": platforms,
            "concerns": concerns,
            "platform_concerns": platform_concerns,
        })
        if reply is not None and set(reply) == {"text"} and type(reply["text"]) is str:
            sys.stdout.write(reply["text"])
            return
    print("Commands:")
    for name in sorted(COMMANDS):
        print(f"- {name}")
    print("Platforms:")
    for name in sorted(PLATFORMS):
        print(f"- {name}")
    print("Concerns:")
    for name in sorted(set(CONCERNS) | {key[1] for key in PLATFORM_CONCERNS}):
        print(f"- {name}")


def print_query(args: argparse.Namespace) -> int:
    query_str = " ".join(args.terms)
    rules = Path(getattr(args, "rules", ROOT)).expanduser().resolve()
    outcome = search_docs_outcome(rules, query_str, max_results=args.max_results)
    organization, organization_errors = ([], [])
    if args.project:
        from org_layer import query_organization

        organization, organization_errors = query_organization(
            args.project.resolve(), query_str, args.max_results
        )
    if args.format == "json":
        print(
            json.dumps(
                {
                    "query": query_str,
                    "backend": outcome.backend,
                    "backend_version": outcome.backend_version,
                    "fallback_reason": outcome.fallback_reason,
                    "weak": outcome.weak,
                    "partial": outcome.partial,
                    "fused": outcome.fused,
                    "results": outcome.results,
                    **({"organization_results": organization} if args.project else {}),
                    **({"organization_errors": organization_errors} if organization_errors else {}),
                },
                indent=2,
            )
        )
    else:
        print_query_results(query_str, outcome.results)
        if organization:
            print(f"Organization guide result(s), candidates only ({len(organization)}):")
            for item in organization:
                print(f"- {item['path']}:{item['line']} {item['heading']}")
        for error in organization_errors:
            print(f"Organization guide unavailable: {error}")
    return 0


def print_request_classification(args: argparse.Namespace) -> int:
    result = classify_request(
        args.request,
        continuation_scope=args.continuation_scope,
    )
    envelope = read_intent_envelope(getattr(args, "intent_envelope", ""))
    if envelope is not None:
        # Dual run: the envelope decides and the classifier result is kept only
        # as a comparison. Letting the classifier override on disagreement
        # would keep the natural-language path authoritative, which is what the
        # transition removes.
        decision = dual_run_decision(
            getattr(args, "command", "task") or "task",
            envelope,
            result,
            approval=read_approval_record(getattr(args, "approval_record", "")),
            request_fingerprint=request_fingerprint(request_intake_from_args(args)),
            runtime_session_id=str(getattr(args, "runtime_session_id", "") or ""),
        )
        if decision["failures"]:
            result["intent_envelope"] = decision
        else:
            result = classification_from_envelope(envelope, decision)
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print_classification(result)
    return 0


def _route_flag_error(
    action: str, *, advisory: bool, request_classified: bool, has_evidence: bool,
) -> str:
    must_fail = (action == "route" and advisory and request_classified) or (
        request_classified and not has_evidence
    )
    reply = NativeProbe.request("--completion-probe", "workflow-route-flags", {
        "action": action,
        "advisory": advisory,
        "request_classified": request_classified,
        "has_classification_evidence": has_evidence,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"ok", "error"}
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
    ):
        return reply["error"]
    if action == "route" and advisory and request_classified:
        return (
            "Route --advisory does not assert request intake, so it cannot be combined "
            "with --request-classified. Drop one of the two flags."
        )
    if request_classified and not has_evidence:
        prefix = "Route" if action == "route" else "Dispatch"
        return (
            f"{prefix} --request-classified requires --classification-evidence "
            "so request intake cannot be skipped silently."
        )
    return ""


def print_route(args: argparse.Namespace) -> int:
    advisory = bool(getattr(args, "advisory", False))
    flag_error = _route_flag_error(
        "route", advisory=advisory, request_classified=bool(args.request_classified),
        has_evidence=bool(args.classification_evidence),
    )
    if flag_error:
        print(flag_error, file=sys.stderr)
        return 2
    project_root = Path(args.project).resolve() if args.project else None
    if advisory:
        # An advisory route only lists documents; it never writes label context. It
        # never claims the request was classified, so it must not reach the
        # intake decision at all.
        request_classification = None
    else:
        request_classification, failures = route_intake_decision(
            args.command,
            read_intent_envelope(getattr(args, "intent_envelope", "")),
            approval=read_approval_record(getattr(args, "approval_record", "")),
            request_fingerprint=request_fingerprint(request_intake_from_args(args)),
            runtime_session_id=str(getattr(args, "runtime_session_id", "") or ""),
            project=project_root or ROOT, request_text=str(getattr(args, "request", "") or ""), continuation_scope=str(getattr(args, "continuation_scope", "") or ""),
        )
        if failures:
            for failure in failures:
                print(failure, file=sys.stderr)
            return 2
        if request_classification is None:
            request_classification, block_reason = classified_intake_decision(
                args.command,
                args.request,
                args.request_classified,
                args.classification_evidence or "",
                args.continuation_scope,
                project=project_root,
                rules=getattr(args, "rules", None),
                parent_evidence=parent_evidence_path(
                    project_root, getattr(args, "parent_evidence", None)
                ),
            )
            if block_reason:
                print(block_reason, file=sys.stderr)
                if request_classification:
                    print(
                        f"Classification: {request_classification['clarity']} / "
                        f"response_mode: {request_classification['response_mode']} / "
                        f"grill_me: {str(request_classification['grill_me']).lower()}",
                        file=sys.stderr,
                    )
                return 2

    intent_text = "" if advisory else (args.request or args.classification_evidence or "")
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

    route = resolve_docs(
        args.command,
        args.platform,
        concerns,
        request_classification=request_classification,
        request_classified=args.request_classified,
        classification_evidence=args.classification_evidence or "",
        request_text=intent_text,
        surface_paths=args.surface_path,
        project_root=project_root,
        advisory=advisory,
        inferred_concerns=newly_inferred,
    )
    if advisory:
        route["advisory"] = True
        advice = getattr(args, "_auto_intake_advice", None)
        if advice:
            # Effort is a provisional cost hint, not an answer/ask/work or
            # authorization verdict. Keep this compact on the prompt path.
            route["intake_advice"] = advice
            route["notes"].append(
                f"Effort {advice['effort']} is current-intake-only. "
                "Reassess before substantive analysis or execution."
            )
        notes = route.get("notes")
        if isinstance(notes, list):
            notes.append(
                "Advisory listing only: this route asserted no request intake and "
                "satisfies no downstream gate. Read-only answers need no lifecycle "
                "unless project instructions explicitly require one. For work requiring "
                "a tracked lifecycle, use an authorized start with the current request "
                "before that work; complete its gates before reporting completion."
            )
    if newly_inferred:
        route["inferred_concerns"] = newly_inferred
        notes = route.get("notes")
        if isinstance(notes, list):
            notes.append(inferred_concern_note(newly_inferred))
    if args.format == "json":
        print(json.dumps(route, indent=2, sort_keys=True))
    elif advisory and getattr(args, "hook_stdin", False):
        _print_advisory_once(route, project_root or Path.cwd(), _hook_payload_text(args))
    elif advisory:
        sys.stdout.write(render_advisory_markdown(route))
    else:
        print_markdown(route)
    return 1 if route["missing"] or route.get("blocking") else 0


def _print_advisory_once(route: dict[str, object], root: Path, payload_text: str) -> None:
    """Print the advisory route, unless this session already has this one.

    The prompt hook that calls this runs on every turn and never sees the
    prompt, so it renders the same listing every time; re-injecting it is
    thousands of tokens per turn that tell the model nothing it was not told on
    the turn before. A session is given the route once, and again whenever the
    guidance behind it changes.
    """

    text = render_advisory_markdown(route)
    session_id = hook_session_id(payload_text)
    try:
        # The gate's automatic workflow entry starts from this turn's prompt.
        from claude_pretool_auto_start import record_request

        record_request(payload_text)
    except Exception:  # noqa: BLE001 - the prompt hook must never fail on it
        pass
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    answer_only = False
    if route.get("command") == "triage" and payload_text:
        try:
            payload_obj = json.loads(payload_text)
            raw_prompt = str(payload_obj.get("prompt") or "").strip() if isinstance(payload_obj, dict) else ""
            if raw_prompt:
                answer_only = (
                    classify_request(raw_prompt, continuation_scope="", conversation_first=True).get("response_mode")
                    == "answer_first"
                )
        except Exception:  # noqa: BLE001 - fall back to normal advisory rendering
            answer_only = False
    if answer_only:
        print(
            f"Moru workflow route `triage`: read-only answer_first "
            f"(unchanged; digest {digest[:12]}). No lifecycle needed unless editing."
        )
    elif not session_id or not already_delivered(root, session_id, digest):
        from agent_inprocess import prompt_receipt

        sys.stdout.write(text)
        prompt_receipt(record_delivery, root, session_id, digest)
    elif os.environ.get("MORU_LEAD_GUIDANCE_BY_ADAPTER") == "1":
        # The adapters consume this marker to check for new project-entry guidance.
        print("Moru workflow route unchanged since this session already received it")
    # Per turn, unlike the route: whether the last run is finished changes
    # between turns, and the turn after a finish is when it matters.
    # Read-only answer_first turns need no start, so skip the followup lookup.
    hint = ""
    if not answer_only:
        try:
            from workflow_followup_hint import followup_hint

            hint = followup_hint(session_id, root, runtime=os.environ.get("SPILL_AI_TOOL") or "claude")
        except Exception:  # noqa: BLE001 - an advisory line must never fail the prompt hook
            hint = ""
    if hint:
        print(hint)
    if os.environ.get("MORU_LEAD_GUIDANCE_BY_ADAPTER") != "1":
        try:
            from agent_lead_keyword import deliver_lead_guidance, hook_cwd, hook_prompt

            lead_text = deliver_lead_guidance(hook_cwd(payload_text) or root, session_id, hook_prompt(payload_text))
        except Exception:  # noqa: BLE001 - lead guidance must never fail the prompt hook
            lead_text = ""
        if lead_text:
            print(lead_text)


def _dispatch_request_classification(
    args: argparse.Namespace,
    *,
    project: Path,
    rules: Path,
    evidence_path: Path,
) -> tuple[dict[str, object] | None, str | None]:
    """Resolve dispatch intake without letting the entrypoint own policy details."""

    request_classification, failures = route_intake_decision(
        args.command,
        read_intent_envelope(getattr(args, "intent_envelope", "")),
        approval=read_approval_record(getattr(args, "approval_record", "")),
        request_fingerprint=request_fingerprint(request_intake_from_args(args)),
        runtime_session_id=str(getattr(args, "runtime_session_id", "") or ""),
        project=project,
        request_text=str(getattr(args, "request", "") or ""),
        continuation_scope=str(getattr(args, "continuation_scope", "") or ""),
    )
    if failures:
        return None, "\n".join(failures)
    if request_classification is not None:
        return request_classification, None
    return classified_intake_decision(
        args.command,
        args.request,
        args.request_classified,
        args.classification_evidence,
        args.continuation_scope,
        project=project,
        rules=rules,
        parent_evidence=evidence_path,
    )


def print_dispatch(args: argparse.Namespace) -> int:
    flag_error = _route_flag_error(
        "dispatch", advisory=False, request_classified=bool(args.request_classified),
        has_evidence=bool(args.classification_evidence),
    )
    if flag_error:
        print(flag_error, file=sys.stderr)
        return 2
    project = Path(args.project).resolve()
    rules = args.rules.expanduser().resolve()
    evidence_path = (
        args.evidence.expanduser().resolve()
        if args.evidence
        else project_state_dir_target(project) / "preflight.json"
    )
    request_classification, block_reason = _dispatch_request_classification(
        args,
        project=project,
        rules=rules,
        evidence_path=evidence_path,
    )
    if block_reason:
        print(block_reason, file=sys.stderr)
        return 2

    from workflow_dispatch import build_dispatch_manifest, execute_dispatch_manifest, print_dispatch_manifest
    from workflow_dispatch_cli import dispatch_isolation_required, parent_dispatch_route, preflight_identity_matches

    parent_identity_matches = preflight_identity_matches(
        evidence_path,
        project=project,
        rules=rules,
    )
    parent_route = parent_dispatch_route(
        evidence_path,
        command=args.command,
        request=args.request,
        continuation_scope=args.continuation_scope,
        request_classified=args.request_classified,
        classification_evidence=args.classification_evidence,
        platform=args.platform,
        concerns=args.concern,
        project=project,
        rules=rules,
    )
    if not parent_identity_matches:
        evidence_path = project_state_dir_target(project) / "preflight.json"
    route = parent_route
    if route is None:
        inferred_concerns = infer_concerns_from_request(args.request)
        route = resolve_docs(
            args.command,
            args.platform,
            unique([*args.concern, *inferred_concerns]),
            request_classification=request_classification,
            request_classified=args.request_classified,
            classification_evidence=args.classification_evidence,
            request_text=args.request,
            project_root=project,
            inferred_concerns=[c for c in inferred_concerns if c not in args.concern],
        )
    if route["missing"] or route.get("blocking"):
        print("Dispatch route is blocked:", file=sys.stderr)
        for item in [*route["missing"], *(route.get("blocking") or [])]:
            print(f"- {item}", file=sys.stderr)
        return 1
    try:
        verification = _dispatch_worker_verification(args, route)
        isolation_required = dispatch_isolation_required(args, project)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        manifest = build_dispatch_manifest(
            args.command,
            args.request,
            Path(args.project),
            continuation_scope=args.continuation_scope,
            work_kind=args.work_kind,
            execution_phase=args.execution_phase,
            complexity_evidence=args.complexity_evidence,
            route=route,
            request_classified=args.request_classified,
            classification_evidence=args.classification_evidence,
            request_classification=request_classification,
            parent_model=args.parent_model,
            parent_reasoning_effort=args.parent_reasoning_effort,
            parent_sandbox_mode=args.parent_sandbox_mode,
            isolation_required=isolation_required or bool(verification),
            heartbeat_interval_seconds=args.heartbeat_interval_seconds,
            rules=rules,
            evidence_path=evidence_path,
            worker_evidence_path=args.worker_evidence,
            reserve_worker_evidence=args.execute,
            worker_reservation_token=args.worker_reservation_token,
            parent_context_reusable=parent_route is not None,
            defer_capsule_validation=args.execute,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    if verification:
        manifest["required_verification"] = verification
        manifest["worker_owned_verification"] = True
    if args.execute:
        try:
            return execute_dispatch_manifest(manifest)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
        except (OSError, RuntimeError) as error:
            print(error, file=sys.stderr)
            return 1
    print_dispatch_manifest(manifest, args.format)
    return 0


def _dispatch_worker_verification(args, route):
    selectors = getattr(args, "require_test_selector", [])
    directory = getattr(args, "worker_test_directory", None)
    if not selectors:
        if directory is not None:
            raise ValueError("--worker-test-directory requires --require-test-selector")
        return None
    if "tests" not in route.get("gates", []):
        raise ValueError("--require-test-selector requires a dispatch route with a tests gate")
    if args.worker_evidence or args.worker_reservation_token:
        raise ValueError("Required worker verification reserves evidence in its own checkout")
    from workflow_dispatch_verification import requires_verification

    _, spec = requires_verification(None, required_verification={
        "selectors": selectors, "test_directory": "tests" if directory is None else directory,
    })
    if spec.get("invalid"):
        raise ValueError("Invalid required verification: use up to 64 dotted selectors and a relative test directory")
    return spec


def print_dispatch_finalize(args: argparse.Namespace) -> int:
    from agent_worktree_identity import WorktreeSessionError
    from agent_worktree_integration import finalize_worker_worktree

    project = Path(args.project).expanduser().resolve()
    try:
        result = finalize_worker_worktree(
            project,
            args.worktree,
            discard_ignored=args.discard_ignored,
        )
    except WorktreeSessionError as error:
        print(error, file=sys.stderr)
        return 2
    payload = {
        "discarded_ignored_path_count": result.discarded_ignored_path_count,
        "integrated_path_count": result.integrated_path_count,
        "status": "finalized",
    }
    if args.format == "json":
        print(json.dumps(payload, sort_keys=True))
    else:
        print(
            "Finalized worker worktree "
            f"({result.integrated_path_count} integrated paths, "
            f"{result.discarded_ignored_path_count} explicitly discarded ignored paths)."
        )
    return 0


def _hook_payload_text(args: argparse.Namespace) -> str:
    """Return the runtime hook payload, reading stdin at most once.

    Two callers want something out of the same payload -- the `auto` sentinel
    wants the prompt, and `--hook-stdin` wants the session id -- and stdin can
    only be drained once. Whichever asks first reads it; the other gets the
    same text rather than an empty pipe.
    """

    cached = getattr(args, "_hook_payload_text", None)
    if cached is not None:
        return cached
    text = ""
    try:
        if not sys.stdin.isatty():
            text = sys.stdin.read()
    except Exception:
        text = ""
    args._hook_payload_text = text
    return text


def _resolve_auto_command(args: argparse.Namespace) -> None:
    """Replace the ``auto`` sentinel with the classifier's recommended route.

    Fails open in every direction: an unreadable payload, an unparsable body, a
    missing prompt, or a route the catalog does not know all fall back to
    ``triage``. A hook that runs on every prompt must never be the reason a
    session cannot start.
    """
    # Only the route/dispatch actions carry a command; classify, list, and
    # validate do not, and this runs before the action dispatch.
    if getattr(args, "command", None) != AUTO_COMMAND:
        return
    args.command = "triage"
    # Explicit current intake wins over the hook payload, which can be older.
    prompt = getattr(args, "request", None) or ""
    if not prompt:
        try:
            payload = json.loads(_hook_payload_text(args) or "{}")
            if isinstance(payload, dict):
                candidate = payload.get("prompt") or payload.get("request") or ""
                prompt = candidate if isinstance(candidate, str) else ""
        except Exception:
            return
    if not prompt.strip():
        return
    try:
        # route_shape, not recommended_route: intake must not select a work
        # route, but the prompt hook may pick a manifest by shape.
        classification = classify_request(
            prompt, continuation_scope=getattr(args, "continuation_scope", "") or "",
            conversation_first=True,
        )
        recommended = str(classification.get("route_shape") or "")
        effort = str(classification.get("effort") or "")
        response_mode = str(classification.get("response_mode") or "")
    except Exception:
        return
    explicit_request = str(getattr(args, "request", None) or "")
    valid_commands = sorted(COMMANDS)
    selected = None
    if len(valid_commands) <= _MAX_CATALOG_ITEMS:
        reply = NativeProbe.request("--completion-probe", "workflow-auto-route", {
            "recommended_shape": recommended,
            "response_mode": response_mode,
            "effort": effort,
            "explicit_request": explicit_request,
            "prompt": prompt,
            "valid_commands": valid_commands,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"command", "effort", "effective_request", "set_request"}
            and reply["command"] in (set(valid_commands) | {"triage", "analysis"})
            and type(reply["effort"]) is str and bool(reply["effort"])
            and type(reply["effective_request"]) is str
            and type(reply["set_request"]) is bool
        ):
            selected = reply
    if selected is not None:
        args._auto_intake_advice = {"effort": selected["effort"]}
        args.command = selected["command"]
        if selected["set_request"]:
            args.request = selected["effective_request"]
        return
    args._auto_intake_advice = {"effort": effort or "standard"}
    if recommended in COMMANDS:
        args.command = recommended
    elif response_mode == "answer_first":
        # `route_shape` is "none" for a direct question: intake answers it
        # rather than routing it. The advisory still has to name a command, and
        # falling back to `triage` gave a read-only question the intake
        # procedure and the platform card set. `analysis` is the read-only
        # contract, which is what answering it actually needs.
        args.command = "analysis"
    if args.command != "triage" and not explicit_request:
        args.request = prompt


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _resolve_auto_command(args)
    try:
        if args.action == "list":
            print_supported_values()
            result = 0
        else:
            result = _dispatch_action(args)
        if result == 0 and not getattr(args, "advisory", False):
            task_type, stage = spill_label_for_args(args)
            write_spill_label(
                task_type, stage,
                if_absent=args.action in {"classify", "list", "query", "validate", "org"},
            )
        return result
    except ValueError as error:
        # The bounded continuation-scope contract is enforced by raising, which
        # reached the terminal as a traceback. A caller that violates the bound
        # needs the reason, not a stack, and the run must still fail closed.
        print(f"invalid request input: {error}", file=sys.stderr)
        return 2


def _dispatch_action(args: argparse.Namespace) -> int:
    if args.action == "validate":
        from workflow_validate import validate

        return validate()
    if args.action == "query":
        return print_query(args)
    if args.action == "org":
        from org_cli import run_org

        return run_org(args)
    if args.action == "classify":
        return print_request_classification(args)
    if args.action == "dispatch":
        return print_dispatch(args)
    if args.action == "dispatch-finalize":
        return print_dispatch_finalize(args)
    return print_route(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
