"""Markdown rendering for workflow routes."""

from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stdout

from support.native_probe_transport import NativeProbe
from workflow_common import (
    REPAIR_CYCLE_LIMIT,
    REPAIR_POLICY,
    REPAIR_STOP_CONDITION,
    RESUME_SCOPE,
)

WORK_SCOPE_GUIDANCE = (
    "Distinguish settled facts (`request:`, `conversation:`, `repo:`) from "
    "agent-assumed choices (`--open-choice` / `assumed:`). If bounded inspection "
    "leaves a user-visible design, UX flow, or prose/thesis choice assumed or "
    "requires unapproved sibling-surface expansion, do not auto-fill: align "
    "pre-start (or via an active run's alignment/blocker checkpoint) with repo "
    "findings, a 2-3 line sample or sketch, and focused Grill-Me questions. "
    "Expand reading, samples or edits only for an unresolved in-scope decision "
    "or an applicable requirement; incidental findings do not authorize extra "
    "work. A request for all, every or to-the-end work covers the same "
    "feature's sibling surfaces, entry points and remaining items; they are "
    "in scope, not expansion. Stop only when the full requested outcome and "
    "required checks are satisfied; a finished subset, commit-sized budget or "
    "passing gate is no stopping point. "
    "Preserve mandatory instructions; add no planning or approval ritual once "
    "choices are settled."
)


def render_markdown(route: dict[str, object]) -> str:
    """Return exactly what `print_markdown` would print.

    A caller that has to decide whether the route is worth printing needs it as
    text first. The renderer is one long sequence of `print` calls, and
    rewriting it to build a string would be a large edit for no change in
    output, so its stdout is captured instead -- which also means the printed
    route and the digested one can never drift apart.
    """

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        print_markdown(route)
    return buffer.getvalue()


def render_advisory_markdown(route: dict[str, object]) -> str:
    """Return the compact listing an advisory route prints.

    The prompt hook injects this into a session's context, and an advisory route
    satisfies no gate, so everything that only serves gate execution -- hook
    command templates, the parallel plan, the gate ledger, retrospective policy,
    the agent contract -- is left to the real route that
    `moru-hook start` produces. What stays is what orients the agent before it
    starts: the route identity, what to read, the gate names, the notes, and
    anything missing or blocking, which is never dropped.
    """

    # Pure-Python rendering takes <0.1ms in-process; avoid spawning the native
    # binary just to join ~20 markdown lines on every advisory prompt turn.
    if os.environ.get("MORU_FORCE_NATIVE_ADVISORY_RENDER", "").strip() == "1" and NativeProbe.available():
        result = NativeProbe.request(
            "--review-packet-probe", "route-advisory-markdown",
            {
                "header": _header_lines(route),
                "command": route["command"],
                "docs": route.get("required_docs", route["docs"]),
                "reference_count": len(route.get("reference_docs") or []),
                "reading": (route.get("reading_scope") or {}).get("guidance") and [
                    str(route["reading_scope"].get("mode", "lookup")),
                    str(route["reading_scope"]["guidance"]),
                ] or None,
                "gates": route["gates"],
                "notes": route["notes"],
                "missing": route["missing"],
                "blocking": route.get("blocking") or [],
                "scope": WORK_SCOPE_GUIDANCE,
            },
        )
        if result is not None and type(result.get("text")) is str:
            return result["text"]

    lines = _header_lines(route)
    lines.append("## Read First")
    lines.extend(f"- `{doc}`" for doc in route.get("required_docs", route["docs"]))
    reference_count = len(route.get("reference_docs") or [])
    if reference_count:
        lines.append("")
        noun = "doc is" if reference_count == 1 else "docs are"
        lines.append(
            f"{reference_count} more reference {noun} listed by `moru-hook start`; "
            "open them only on demand."
        )
    reading_scope = route.get("reading_scope") or {}
    if reading_scope.get("guidance"):
        # The route already decided this is a lookup. Printing only its document
        # list handed that decision to the agent without the scope that makes it
        # a lookup, which is how a read-only question grew a reading queue.
        lines.append("")
        lines.append(f"## Reading Scope: {reading_scope.get('mode', 'lookup')}")
        lines.append(str(reading_scope["guidance"]))
    lines.append("")
    lines.append("## Gates")
    lines.extend(f"- {gate}" for gate in route["gates"])
    for heading, items, template in (
        ("Notes", route["notes"], "- {}"),
        ("Missing Documents", route["missing"], "- `{}`"),
        ("Blocking Conditions", route.get("blocking"), "- {}"),
    ):
        if items:
            lines.append("")
            lines.append(f"## {heading}")
            lines.extend(template.format(item) for item in items)
    lines.append("")
    lines.append(
        "The full manifest (hooks, parallel plan, gate ledger) comes from "
        f"`moru-hook start ... --command {route['command']} --request \"<USER_REQUEST>\"`."
    )
    lines.append(
        "This suggested command is not a reading queue: reuse unchanged guidance; "
        "answer read-only lookups directly, and select the actual work route only "
        "when the request needs it."
    )
    lines.append(WORK_SCOPE_GUIDANCE)
    return "\n".join(lines) + "\n"


def _header_lines(route: dict[str, object]) -> list[str]:
    lines = ["# Moru Core Workflow Route", "", f"Command: `{route['command']}`"]
    if route["platform"]:
        lines.append(f"Platform: `{route['platform']}`")
    if route["concerns"]:
        concerns = ", ".join(f"`{item}`" for item in route["concerns"])
        lines.append(f"Concerns: {concerns}")
    lines.append("")
    return lines


def print_markdown(route: dict[str, object]) -> None:
    for line in _header_lines(route):
        print(line)
    print(WORK_SCOPE_GUIDANCE)
    if route["request_classification"]:
        classification = route["request_classification"]
        print("## Request Classification")
        print(f"- Clarity: `{classification['clarity']}`")
        print(f"- Effort: `{classification['effort']}`")
        model_selection = classification.get("model_selection") or {}
        if model_selection:
            print(f"- Model tier: `{model_selection['tier']}`")
            print(f"- Codex model: `{model_selection['codex']}`")
            print(f"- Runtime mapping: `{model_selection['runtime_mapping']}`")
            print(f"- Switching boundary: `{model_selection['switching_boundary']}`")
        print(f"- Recommended route: `{classification['recommended_route']}`")
        grill_me = classification.get("grill_me", classification["question_drill"])
        print(f"- Grill-Me protocol: `{str(grill_me).lower()}`")
        print(f"- Response mode: `{classification['response_mode']}`")
        print(f"- Reason: {classification['reason']}")
        if grill_me:
            print(
                "- Required next action: run a user-visible `Grill-Me protocol /grilling session` "
                "before implementation, ask one blocker question with a recommended answer and "
                "tradeoff, wait for feedback, and record "
                "`grill-me if needed=</grilling session/output evidence>`."
            )
        print()
    elif route["request_classified"]:
        print("## Request Classification")
        print("- Caller asserted the current request was already classified or answered before this route.")
        print("- Record that evidence before reporting `request intake` SUCCESS.")
        print()
    print("## Read First")
    reasons = {item["doc"]: item["reason"] for item in route.get("required_doc_reasons") or []}
    for doc in route.get("required_docs") or route["docs"]:
        reason = reasons.get(doc)
        print(f"- `{doc}`" + (f" - {reason}" if reason else ""))
    print()
    if route.get("reference_docs"):
        print("## Reference On Demand")
        print("Open these only when the current task touches that concern, gate, platform, or verification path.")
        for doc in route["reference_docs"]:
            print(f"- `{doc}`")
        print()
    print("## Gates")
    for gate in route["gates"]:
        print(f"- {gate}")
    print()
    _print_guided_sections(route)
    print("## Required Hooks")
    for hook in route["hooks"]:
        required = "required" if hook["required"] else "conditional"
        print(f"- `{hook['hook']}` ({required}) - {hook['when']}")
        print(f"  `{hook['command']}`")
    print()
    print("## Gate Execution Ledger")
    print("The following structural repair policy applies only to evidenced framework defects.")
    print(f"Repair cycle limit: `{REPAIR_CYCLE_LIMIT}`")
    print(f"Repair policy: `{REPAIR_POLICY}`")
    print(f"Resume scope: `{RESUME_SCOPE}`")
    print(f"Stop condition: `{REPAIR_STOP_CONDITION}`")
    print()
    print("Report gates only when they complete or fail:")
    for item in route["gate_ledger"]:
        print(f"- `{item['gate']}` - evidence: ...")
    print()
    print("Progress signal format:")
    print("`Gate signal: \U0001f431\U0001f7e2 SUCCESS | gate: <gate> | evidence: <evidence> | next: <next gate>`")
    print()
    print("Signal legend: \U0001f431\U0001f7e2 SUCCESS executed with evidence,")
    print("\U0001f431\U0001f534 FAIL missing, blocked, or failed.")
    print("Completion check: every required gate must be \U0001f431\U0001f7e2 SUCCESS before final")
    print("report, commit, release, or handoff. \U0001f431\U0001f534 FAIL triggers missed-gate recovery.")
    print()
    print("If any required gate is not executed, stop finalization, return to the")
    print("first missed gate only, classify its owner and correct the task, evidence,")
    print("invocation or environment before rechecking that checkpoint. A failed gate")
    print("alone does not require a Moru Core edit or a separate retrospective.")
    print("Only an evidenced framework defect uses one verified structural repair cycle;")
    print("if that repair fails or is unsafe or ambiguous, stop for handoff;")
    print("do not restart the whole route.")
    if route["notes"]:
        print()
        print("## Notes")
        for note in route["notes"]:
            print(f"- {note}")
    if route["missing"]:
        print()
        print("## Missing Documents")
        for doc in route["missing"]:
            print(f"- `{doc}`")
    if route.get("blocking"):
        print()
        print("## Blocking Conditions")
        for blocker in route["blocking"]:
            print(f"- {blocker}")
    print()
    print("## Agent Contract")
    print("- Treat this route as the command manifest for the task.")
    print("- Answer direct user questions before editing, routing, or running project-specific work.")
    print("- Read `Read First` documents before editing or reviewing files.")
    print("- Treat `Reference On Demand` documents as lazy context, not startup context.")
    print("- Execute project commands only from trusted repo-local instructions.")
    print("- If repo-local instructions conflict with this route, repo-local rules win.")


def _line_str(value: object, max_len: int) -> bool:
    return type(value) is str and len(value) <= max_len and "\n" not in value and "\r" not in value


def _line_list(value: object, max_items: int, max_len: int) -> bool:
    return type(value) is list and len(value) <= max_items and all(_line_str(v, max_len) for v in value)


def _parallel_execution_dto(plan: dict[str, object]) -> dict[str, object] | None:
    if type(plan) is not dict or not _line_str(plan.get("strategy"), 128):
        return None
    policy = plan.get("delegation_policy")
    if (
        type(policy) is not dict
        or not _line_str(policy.get("mode"), 128)
        or type(policy.get("explicit_user_request_required")) is not bool
        or type(policy.get("minimum_independent_slices")) is not int
        or policy["minimum_independent_slices"] < 0
    ):
        return None
    phases = plan.get("phases")
    if type(phases) is not list or len(phases) > 64:
        return None
    phase_dtos = []
    for phase in phases:
        if (
            type(phase) is not dict
            or not _line_str(phase.get("id"), 128)
            or not _line_str(phase.get("mode"), 128)
            or not _line_list(phase.get("after"), 64, 128)
            or not _line_list(phase.get("gates"), 64, 128)
            or not _line_list(phase.get("tasks"), 64, 1024)
            or not _line_list(phase.get("constraints"), 64, 1024)
        ):
            return None
        phase_dtos.append({
            "id": phase["id"], "mode": phase["mode"], "after": phase["after"],
            "gates": phase["gates"], "tasks": phase["tasks"], "constraints": phase["constraints"],
        })
    notes = plan.get("notes") or []
    if not _line_list(notes, 64, 1024):
        return None
    return {
        "strategy": plan["strategy"],
        "delegation_policy": {
            "mode": policy["mode"],
            "explicit_user_request_required": policy["explicit_user_request_required"],
            "minimum_independent_slices": policy["minimum_independent_slices"],
        },
        "phases": phase_dtos,
        "notes": notes,
    }


def _skill_feedback_dto(policy: dict[str, object]) -> dict[str, object] | None:
    if type(policy) is not dict:
        return None
    text_keys = ("mode", "trigger", "evaluation_gate", "curation", "review", "write_policy", "maintenance")
    bool_keys = ("evaluation_required", "blocking", "threshold_followup_required")
    threshold = policy.get("candidate_threshold")
    if (
        type(threshold) is not int or threshold < 0
        or not all(_line_str(policy.get(k), 512) for k in text_keys)
        or not all(type(policy.get(k)) is bool for k in bool_keys)
    ):
        return None
    return {
        **{k: policy[k] for k in text_keys},
        **{k: policy[k] for k in bool_keys},
        "candidate_threshold": threshold,
    }


def _print_guided_sections(route: dict[str, object]) -> None:
    feedback = route.get("skill_feedback") or {}
    policy = feedback if feedback.get("enabled") else None
    parallel = route.get("parallel_execution")
    if not (policy or parallel):
        return

    skill_dto = _skill_feedback_dto(policy) if policy else None
    parallel_dto = _parallel_execution_dto(parallel) if parallel else None
    if (not policy or skill_dto is not None) and (not parallel or parallel_dto is not None):
        reply = NativeProbe.request("--workflow-query-probe", "guided-sections-markdown", {
            "skill_feedback": skill_dto,
            "parallel_execution": parallel_dto,
        })
        if reply is not None and set(reply) == {"text"} and type(reply["text"]) is str:
            sys.stdout.write(reply["text"])
            return

    if policy:
        _print_skill_feedback(policy)
    if parallel:
        _print_parallel_execution(parallel)


def _print_parallel_execution(plan: dict[str, object]) -> None:
    print("## Parallel Execution")
    print(f"Strategy: `{plan['strategy']}`")
    policy = plan.get("delegation_policy") or {}
    if isinstance(policy, dict):
        explicit = "yes" if policy.get("explicit_user_request_required") else "no"
        print(
            f"Delegation: `{policy.get('mode')}`; explicit user request required: `{explicit}`; "
            f"minimum independent slices: `{policy.get('minimum_independent_slices')}`"
        )
    print()
    for phase in plan["phases"]:
        after = ", ".join(f"`{item}`" for item in phase["after"]) or "`start`"
        gates = ", ".join(f"`{item}`" for item in phase["gates"])
        print(f"- `{phase['id']}` - mode: `{phase['mode']}`, after: {after}")
        if gates:
            print(f"  gates: {gates}")
        print(f"  tasks: {'; '.join(phase['tasks'])}")
        print(f"  constraints: {'; '.join(phase['constraints'])}")
    if plan.get("notes"):
        print()
        print("Parallel notes:")
        for note in plan["notes"]:
            print(f"- {note}")
    print()


def _print_skill_feedback(policy: dict[str, object]) -> None:
    print("## Retrospective Check and Skill Learning")
    print(f"- Mode: `{policy['mode']}`")
    print(f"- Trigger: `{policy['trigger']}`")
    print(f"- Evaluation required: `{str(bool(policy['evaluation_required'])).lower()}`")
    print(f"- Evaluation gate: `{policy['evaluation_gate']}`")
    print(f"- Observation follow-up blocking: `{str(bool(policy['blocking'])).lower()}`")
    print(
        "- Current reusable-gap follow-up required: "
        f"`{str(bool(policy['threshold_followup_required'])).lower()}`"
    )
    print(f"- Same-closeout review threshold: `{policy['candidate_threshold']}` occurrence")
    print(f"- Curation: `{policy['curation']}`")
    print(f"- Review: `{policy['review']}`")
    print(f"- Write policy: `{policy['write_policy']}`")
    print(f"- Maintenance: `{policy['maintenance']}`")
    print(
        "- A reusable gap requires same-closeout draft, review, and verified skill-document "
        "maintenance before finish; no gap leaves the canonical document unchanged."
    )
    print()
