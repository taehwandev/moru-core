#!/usr/bin/env python3
"""Read-only next-action advisor and target test discovery for active Moru Core runs.

Owner: developer-experience next-step guidance and changed-file test discovery.
Allowed imports: standard library, agent_finish_gate_learning_validators,
agent_gate_evidence, agent_gate_record_template, agent_next_verification,
agent_review_hook, agent_route_state, agent_runtime_session,
agent_skill_catalog, agent_start_guidance, support.bounded_git, support.stable_launcher.
Forbidden imports: mutating lifecycle writers or test execution side effects.
Callers: stable launcher `next` alias; tests: test_agent_next_action.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from agent_next_verification import (
    apply_active_verify_advice,
    discover_verification_targets,
    reconcile_verify_batches,
    shell_quote,
)
from agent_runtime_session import resolve_runtime_evidence, runtime_session
from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe
from support.stable_launcher import stable_launcher_path

ROOT = Path(__file__).resolve().parents[1]


def _exact_next_reply(reply: object, expected: dict[str, Any]) -> dict[str, Any]:
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[k]) is type(expected[k]) for k in expected)
    ):
        return reply
    return expected


def discover_changed_paths(project: Path) -> list[str]:
    """Return repository-relative changed or untracked paths from git status."""
    output = _read_status(project)
    paths = _status_paths(output)
    verdict = _exact_next_reply(
        NativeProbe.request("--completion-probe", "next-action-porcelain-paths", {"output": output}),
        {"paths": paths},
    )
    return verdict["paths"]


def _read_status(project: Path) -> str:
    result = run_git(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else ""


def _status_paths(output: str) -> list[str]:
    paths: list[str] = []
    for raw_line in output.splitlines():
        if len(raw_line) < 4:
            continue
        candidate = raw_line[3:].strip()
        if " -> " in candidate:
            candidate = candidate.split(" -> ", 1)[1].strip()
        candidate = candidate.strip('"')
        if candidate and not candidate.startswith(".moru/"):
            paths.append(candidate)
    return sorted(dict.fromkeys(paths))


def suggest_verification_targets(
    project: Path, changed_paths: list[str] | None = None, *, active: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Map changed files to the nearest unit test selectors and fast verification commands."""
    resolved = project.expanduser().resolve()
    if changed_paths is not None:
        return discover_verification_targets(resolved, changed_paths, active=active)
    status = _read_status(resolved)
    return discover_verification_targets(resolved, _status_paths(status), porcelain=status, active=active)


def pending_observed_batch(project: Path, rules: Path, evidence_path: Path) -> tuple[int, list[str]]:
    """Return the outstanding count and the next selectable batch, if any."""
    verification = suggest_verification_targets(project)
    if not reconcile_verify_batches(verification, project=project, rules=rules, evidence_path=evidence_path):
        return 0, []
    batch = verification["next_verify_batch"]
    return len(batch) + len(verification["remaining_test_selectors"]), batch


def _find_active_preflight(project: Path, explicit_evidence: Path | None = None) -> Path | None:
    if explicit_evidence is not None and explicit_evidence.is_file():
        return explicit_evidence.resolve()
    session = runtime_session()
    if session:
        resolved = resolve_runtime_evidence(project, session)
        if resolved is not None and resolved.is_file():
            return resolved
    return None


def _build_gate_batch_command(
    launcher: str,
    project: Path,
    evidence_path: Path,
    gates: list[str],
    loaded_skills: list[str],
) -> str:
    from agent_finish_gate_learning_validators import CAUSAL_RETROSPECTIVE_FIELDS
    from agent_gate_evidence import FIELD_REQUIREMENTS, gate_field_enums
    from agent_gate_record_template import _placeholder

    records: list[dict[str, Any]] = []
    for gate in gates:
        causal = CAUSAL_RETROSPECTIVE_FIELDS if gate == "retrospective check" else ()
        names = list(dict.fromkeys([*FIELD_REQUIREMENTS.get(gate, ()), *causal]))
        enums = gate_field_enums(gate)
        fields = {name: _placeholder(gate, name, enums) for name in names}
        if gate == "retrospective check" and loaded_skills:
            # Name the loaded skills only; the outcome must come from the agent's own check.
            fields["skills_checked"] = ", ".join(loaded_skills)
        records.append({"gate": gate, "status": "<SUCCESS or FAIL>", "fields": fields})
    serialized = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    return (
        f"{shell_quote(launcher)} gate-batch --project {shell_quote(str(project))} "
        f"--evidence {shell_quote(str(evidence_path))} "
        f"--gate-record '{serialized}'"
    )


def _no_active_advice(launcher, resolved, verification):
    expected = {
        "status": "no_active_run", "project": str(resolved), "next_step": "start",
        "copyable_command": (
            f"{shell_quote(launcher)} start --project {shell_quote(str(resolved))} "
            f"--rules {shell_quote(str(ROOT))} --command <route> "
            '--request "<USER_REQUEST>" --intent <safe_slug> '
            '--target-summary "<bounded target>"'),
    }
    verdict = _exact_next_reply(
        NativeProbe.request("--completion-probe", "next-action-no-active", {
            "launcher": launcher, "project": str(resolved), "rules_root": str(ROOT),
        }),
        expected,
    )
    return {**verdict, "verification": verification}


def inspect_next_action(project: Path, *, evidence: Path | None = None) -> dict[str, Any]:
    """Compute the exact next lifecycle step and copyable command for a project."""
    resolved = project.expanduser().resolve()
    launcher = str(stable_launcher_path())
    preflight_path = _find_active_preflight(resolved, evidence)
    if preflight_path is None:
        return _no_active_advice(launcher, resolved, suggest_verification_targets(resolved))

    try:
        preflight = json.loads(preflight_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {
            "status": "unreadable_preflight",
            "project": str(resolved),
            "evidence": str(preflight_path),
            "error": str(error),
        }

    # Active-run contracts are not needed for help, no-run or unreadable input.
    from agent_gate_evidence import merge_gate_evidence_from_ledger
    from agent_gate_record_template import remaining_gate_template_lines
    from agent_review_hook import required_review_evidence_flags
    from agent_route_state import required_docs_for_route
    from agent_skill_catalog import skill_ids_from_doc_paths
    from agent_start_guidance import review_shape_line

    route = preflight.get("route") or {}
    gates = [g for g in (route.get("gates") or []) if isinstance(g, str)]
    recorded, _diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=preflight_path)
    remaining = [gate for gate in gates if not recorded.get(gate)]
    loaded_skills = sorted(skill_ids_from_doc_paths(required_docs_for_route(route) or []))
    rules_root = str(preflight.get("rules") or ROOT)
    active = None
    if "tests" in remaining:
        active = {"launcher": launcher, "rules": rules_root, "evidence_path": str(preflight_path)}
    verification = suggest_verification_targets(resolved, active=active)
    reconciled = reconcile_verify_batches(verification, project=resolved, rules=rules_root,
                                         evidence_path=preflight_path,
                                         launcher=launcher if "tests" in gates else None)
    if reconciled and not verification['observed_selection_complete'] and 'tests' in gates:
        remaining = [gate for gate in gates if gate == 'tests' or gate not in recorded]
    verify_cmd = None
    if "tests" in remaining:
        verify_cmd = verification.get("verify_command")
        if not reconciled and verification["remaining_test_selectors"]:
            verify_cmd = apply_active_verify_advice(
                verification, launcher=launcher, project=resolved, rules=rules_root, evidence_path=preflight_path,
            )

    review_flags = required_review_evidence_flags(gates) if "review hook" in gates else []
    target_gates: list[str] = []
    if not remaining:
        next_step = "finish"
        copyable: str | None = (
            f"{shell_quote(launcher)} finish --project {shell_quote(str(resolved))} "
            f"--evidence {shell_quote(str(preflight_path))}"
        )
    elif "review hook" in remaining:
        idx = remaining.index("review hook")
        pre_review = [g for g in remaining[:idx] if g not in ("review hook", "commit readiness")]
        other_pre = [g for g in pre_review if not (verify_cmd and g == "tests")]
        if verify_cmd and "tests" in pre_review and not other_pre:
            next_step, copyable = "verify", verify_cmd
        elif other_pre:
            next_step, target_gates, copyable = "record_pre_review_gates", other_pre, None
        else:
            next_step = "review"
            flag_str = " ".join(f'{flag} "<observed evidence>"' for flag in review_flags)
            copyable = (
                f"{shell_quote(launcher)} review --project {shell_quote(str(resolved))} "
                f"--evidence {shell_quote(str(preflight_path))} "
                f"--review-outcome <pass|findings> {flag_str}"
            )
    else:
        manual_remaining = [g for g in remaining if g not in ("review hook", "commit readiness")]
        if verify_cmd and "tests" in manual_remaining:
            next_step, copyable = "verify", verify_cmd
        elif manual_remaining:
            next_step, target_gates, copyable = "record_closeout_gates", manual_remaining, None
        else:
            next_step = "finish"
            copyable = (
                f"{shell_quote(launcher)} finish --project {shell_quote(str(resolved))} "
                f"--evidence {shell_quote(str(preflight_path))}"
            )
    step_verdict = _exact_next_reply(
        NativeProbe.request("--completion-probe", "next-action-step-decision", {
            "remaining": remaining, "verify_cmd": verify_cmd, "launcher": launcher,
            "project": str(resolved), "evidence": str(preflight_path), "review_flags": review_flags,
        }),
        {"next_step": next_step, "target_gates": target_gates, "copyable_command": copyable},
    )
    next_step = step_verdict["next_step"]
    copyable = (
        step_verdict["copyable_command"]
        if step_verdict["copyable_command"] is not None
        else _build_gate_batch_command(launcher, resolved, preflight_path, step_verdict["target_gates"], loaded_skills)
    )

    template_lines = remaining_gate_template_lines(remaining, loaded_skills)
    if verification.get("batch_status"):
        template_lines = [*template_lines, f"Bounded verification batch: {verification['batch_status']}"]

    return {
        "status": "active_run",
        "project": str(resolved),
        "run_id": str(preflight.get("agent_run_id") or preflight_path.parent.name),
        "work_id": str((preflight.get("work") or {}).get("id") or ""),
        "command": str(route.get("command") or ""),
        "evidence": str(preflight_path),
        "remaining_gates": remaining,
        "loaded_skills": loaded_skills,
        "next_step": next_step,
        "copyable_command": copyable,
        "template_lines": template_lines,
        "review_shape": review_shape_line(required_review_evidence_flags(gates)) if "review hook" in gates else "",
        "verification": verification,
    }


def render_next_markdown(info: dict[str, Any]) -> str:
    if info.get("status") != "active_run":
        lines = [
            f"SUCCESS next ({info.get('status')})",
            f"- project: {info.get('project')}",
            f"- next step: {info.get('next_step', 'start')}",
            f"- copyable command: {info.get('copyable_command', '')}",
        ]
    else:
        lines = [
            "SUCCESS next",
            f"- run id: {info['run_id']} (route: {info['command']})",
            f"- evidence: {info['evidence']}",
            f"- remaining gates: {info['remaining_gates']}",
            f"- next step: {info['next_step']}",
            f"- copyable command: {info['copyable_command']}",
        ]
        for line in info.get("template_lines", [])[1:]:
            lines.append(f"- {line}")
    ver = info.get("verification") or {}
    if ver.get("suggested_commands"):
        lines.append("- suggested fast verification for changed files:")
        for cmd in ver["suggested_commands"]:
            lines.append(f"  * {cmd}")
    if ver.get("remaining_test_selectors"):
        rem = ver["remaining_test_selectors"]
        lines.append(
            f"- remaining test selectors beyond 64-selector batch ({len(rem)}): "
            + ", ".join(rem)
        )
    if ver.get("omissions"):
        lines.append("- verification omissions:")
        for item in ver["omissions"]:
            target = item.get("path") or f"{item.get('count', '')} items"
            lines.append(f"  * [{item.get('kind')}] {target}: {item.get('reason')}")
    if ver.get("coverage_note"):
        lines.append(f"- verification scope note: {ver['coverage_note']}")
    rendered = "\n".join(lines)
    omissions_payload = [
        {"kind": str(item.get("kind") or ""), "target": str(item.get("path") or f"{item.get('count', '')} items"),
         "reason": str(item.get("reason") or "")}
        for item in (ver.get("omissions") or []) if isinstance(item, dict)
    ]
    verdict = _exact_next_reply(
        NativeProbe.request("--completion-probe", "next-action-render-markdown", {
            "status": str(info.get("status") or ""), "project": str(info.get("project") or ""),
            "run_id": str(info.get("run_id") or ""), "command": str(info.get("command") or ""),
            "evidence": str(info.get("evidence") or ""),
            "remaining_gates": [str(g) for g in (info.get("remaining_gates") or [])],
            "next_step": str(info.get("next_step", "start")),
            "copyable_command": str(info.get("copyable_command", "")),
            "extra_template_lines": [str(x) for x in (info.get("template_lines") or [])[1:]],
            "suggested_commands": [str(c) for c in (ver.get("suggested_commands") or [])],
            "remaining_test_selectors": [str(s) for s in (ver.get("remaining_test_selectors") or [])],
            "omissions": omissions_payload, "coverage_note": str(ver.get("coverage_note") or ""),
        }),
        {"text": rendered},
    )
    return verdict["text"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show the exact next lifecycle step and copyable command.")
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--evidence", type=Path, help="Explicit preflight.json path.")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    info = inspect_next_action(args.project, evidence=args.evidence)
    if args.format == "json":
        print(json.dumps(info, ensure_ascii=False, sort_keys=True))
    else:
        print(render_next_markdown(info))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
