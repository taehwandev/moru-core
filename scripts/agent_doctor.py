#!/usr/bin/env python3
"""Read-only diagnostics for Moru Core projects.

Owner: developer-experience project diagnostics; it never writes project files.
Allowed imports: standard library, support.global_state, support.stable_launcher,
support.project_type_detection, support.native_probe_transport, support.native_cards,
agent_observability, agent_project_memory,
agent_project_memory_consolidate, agent_work_cards.
Forbidden imports: mutating lifecycle hooks, shell execution of arbitrary user code.
Callers/tests: stable launcher `doctor` alias, test_agent_doctor and test_native_completion.
Verification: report parity and independent project and memory read fallbacks.
"""

from __future__ import annotations

import argparse
import json
import locale
import sys
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

from agent_observability import status_snapshot
from agent_project_memory import RECALLABLE_STATUSES, scan_records as project_memory_scan
from agent_project_memory import store_dir as project_memory_store
from agent_project_memory_consolidate import findings as project_memory_findings
from agent_work_cards import list_cards
from support.global_state import global_state_dir, project_state_dir_target
from agent_repository_key import repository_key
from support.native_cards import NativeCards
from support.native_probe_transport import NativeProbe
from support.project_type_detection import detect_project_permissions
from support.stable_launcher import (
    stable_launcher_issue,
    stable_launcher_path,
    stable_root_pointer_path,
)

ROOT = Path(__file__).resolve().parents[1]
MANAGED_BEGIN = "<!-- BEGIN MANAGED MORU CORE ROUTING -->"
MANAGED_END = "<!-- END MANAGED MORU CORE ROUTING -->"


_STACK_ORDER = ("swift", "node", "gradle", "rust", "go", "python")
_ATTENTION_REASONS = (
    "launcher_issue", "missing_agents_md", "missing_managed_routing_block", "project_memory_due",
)


def _project_stack_markers(project: Path) -> dict[str, bool]:
    return {
        "swift": (
            (project / "Package.swift").exists()
            or any(project.glob("*.xcodeproj"))
            or any(project.glob("*.xcworkspace"))
        ),
        "node": (project / "package.json").exists(),
        "gradle": (
            (project / "build.gradle.kts").exists()
            or (project / "build.gradle").exists()
            or (project / "settings.gradle.kts").exists()
        ),
        "rust": (project / "Cargo.toml").exists(),
        "go": (project / "go.mod").exists(),
        "python": (
            (project / "pyproject.toml").exists()
            or (project / "setup.py").exists()
            or (project / "requirements.txt").exists()
            or any(project.glob("*.py"))
            or (project / "scripts").is_dir()
        ),
    }


def _valid_health_classification(native: Any) -> bool:
    keys = {"stacks", "status", "recommendations", "attention_reasons", "needs_routing_block", "healthy"}
    if not isinstance(native, dict) or set(native) != keys:
        return False
    stacks, recs, reasons = native["stacks"], native["recommendations"], native["attention_reasons"]
    return (
        type(stacks) is list and all(type(s) is str and s in _STACK_ORDER for s in stacks)
        and len(set(stacks)) == len(stacks)
        and native["status"] in ("ok", "attention")
        and type(recs) is list and all(type(r) is str for r in recs)
        and type(reasons) is list and all(type(r) is str and r in _ATTENTION_REASONS for r in reasons)
        and len(set(reasons)) == len(reasons)
        and type(native["needs_routing_block"]) is bool
        and type(native["healthy"]) is bool
    )


def _doctor_recommendations(
    launcher_issue: str, agents_md_present: bool, expired_or_due: int,
    moru_launcher: str, project: str, routing_template: str,
) -> list[str]:
    recommendations: list[str] = []
    if launcher_issue:
        recommendations.append(launcher_issue)
    if not agents_md_present:
        recommendations.append(f"No AGENTS.md; add the managed routing block from `{routing_template}`.")
    if expired_or_due > 0:
        recommendations.append(
            f"Project memory has {expired_or_due} record(s) due for review; run "
            f"`{moru_launcher} project-memory consolidate --project {project}`."
        )
    return recommendations


def _classify_health_python(
    stack_markers: dict[str, bool], *, agents_md_present: bool, managed_routing_block: bool,
    launcher_issue: str, moru_launcher: str, project: str, routing_template: str, expired_or_due: int,
) -> dict[str, Any]:
    stacks = [name for name in _STACK_ORDER if stack_markers.get(name)]
    status = "attention" if launcher_issue else "ok"
    recommendations = _doctor_recommendations(
        launcher_issue, agents_md_present, expired_or_due, moru_launcher, project, routing_template,
    )
    attention_reasons = [
        reason for cond, reason in (
            (bool(launcher_issue), "launcher_issue"),
            (not agents_md_present, "missing_agents_md"),
            (agents_md_present and not managed_routing_block, "missing_managed_routing_block"),
            (expired_or_due > 0, "project_memory_due"),
        ) if cond
    ]
    return {
        "stacks": stacks, "status": status, "recommendations": recommendations,
        "attention_reasons": attention_reasons,
        "needs_routing_block": not agents_md_present or not managed_routing_block,
        "healthy": status == "ok" and not recommendations,
    }


def classify_project_diagnostics(
    stack_markers: dict[str, bool], *, agents_md_present: bool, managed_routing_block: bool,
    launcher_issue: str, moru_launcher: str, project: str, routing_template: str, expired_or_due: int,
) -> dict[str, Any]:
    """Classify project stacks, status, recommendations, and attention reasons."""
    payload = {
        "stack_markers": stack_markers, "agents_md_present": agents_md_present,
        "managed_routing_block": managed_routing_block, "launcher_issue": launcher_issue,
        "moru_launcher": moru_launcher, "project": project,
        "routing_template": routing_template, "expired_or_due": expired_or_due,
    }
    native = NativeProbe.request("--completion-probe", "doctor-health-classify", payload)
    if _valid_health_classification(native):
        return native
    return _classify_health_python(
        stack_markers, agents_md_present=agents_md_present,
        managed_routing_block=managed_routing_block, launcher_issue=launcher_issue,
        moru_launcher=moru_launcher, project=project,
        routing_template=routing_template, expired_or_due=expired_or_due,
    )


def detect_project_stacks(project: Path) -> list[str]:
    """Return short stack labels detected in the target repository."""
    return classify_project_diagnostics(
        _project_stack_markers(project), agents_md_present=True, managed_routing_block=True,
        launcher_issue="", moru_launcher="", project=str(project),
        routing_template="", expired_or_due=0,
    )["stacks"]


def _decode_project_files(native: Any) -> tuple[list[str], bool, bool] | None:
    if isinstance(native, dict) and set(native) == {"stacks", "instructions"}:
        stacks = native["stacks"]
        instructions = native["instructions"]
        if (
            isinstance(stacks, list) and all(isinstance(stack, str) for stack in stacks)
            and isinstance(instructions, dict)
            and set(instructions) == {"agents_md_present", "managed_routing_block"}
            and all(type(value) is bool for value in instructions.values())
        ):
            return stacks, instructions["agents_md_present"], instructions["managed_routing_block"]
    return None


def _exact_doctor_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_observation(reply, fallback) else fallback


def evaluate_doctor_remediation_plan(report: dict[str, Any], *, routing_template: str) -> dict[str, Any]:
    """Classify structured remediation findings and overall severity from a doctor report."""
    instr = report["instructions"]
    launchers = report["launchers"]
    mem = report["state"]["project_memory"]
    agents_present = bool(instr["agents_md_present"])
    managed_block = bool(instr["managed_routing_block"])
    launcher_issue = str(launchers["launcher_issue"])
    moru_launcher = str(launchers["moru_launcher"])
    project = str(report["project"])
    expired_or_due = int(mem["expired_or_due"])
    unreadable = int(mem["unreadable"])
    findings: list[dict[str, Any]] = []
    attention_count = advisory_count = 0
    if launcher_issue:
        attention_count += 1
        findings.append({"code": "launcher_issue", "severity": "attention", "summary": launcher_issue, "command": None})
    if not agents_present:
        advisory_count += 1
        findings.append({
            "code": "missing_agents_md", "severity": "advisory",
            "summary": f"No AGENTS.md; add the managed routing block from `{routing_template}`.", "command": None,
        })
    elif not managed_block:
        advisory_count += 1
        findings.append({
            "code": "missing_managed_routing_block", "severity": "advisory",
            "summary": f"AGENTS.md is missing the managed routing block from `{routing_template}`.", "command": None,
        })
    if expired_or_due > 0:
        advisory_count += 1
        cmd = f"{moru_launcher} project-memory consolidate --project {project}"
        findings.append({
            "code": "project_memory_due", "severity": "advisory",
            "summary": f"Project memory has {expired_or_due} record(s) due for review; run `{cmd}`.", "command": cmd,
        })
    if unreadable > 0:
        attention_count += 1
        findings.append({
            "code": "project_memory_unreadable", "severity": "attention",
            "summary": f"Project memory has {unreadable} unreadable record(s) that need inspection.", "command": None,
        })
    severity = "attention" if attention_count > 0 else ("advisory" if advisory_count > 0 else "healthy")
    fallback = {
        "overall_severity": severity, "healthy": not findings,
        "needs_routing_block": not agents_present or not managed_block,
        "finding_count": len(findings), "attention_count": attention_count,
        "advisory_count": advisory_count, "findings": findings,
    }
    return _exact_doctor_policy("doctor-remediation-policy", {
        "mode": "plan_remediation", "routing_template": routing_template, "report": report,
    }, fallback)


def _inspect_project_files(project: Path) -> tuple[list[str], bool, bool]:
    native = _decode_project_files(NativeProbe.request(
        "--completion-probe", "doctor-project", {"project": str(project)},
    ))
    if native is not None:
        return native
    agents_file = project / "AGENTS.md"
    has_agents = agents_file.is_file()
    content: str | None = None
    has_managed_block = False
    if has_agents:
        try:
            content = agents_file.read_text(encoding="utf-8")
            has_managed_block = MANAGED_BEGIN in content and MANAGED_END in content
        except OSError:
            has_managed_block = False
    verdict = _exact_doctor_policy("doctor-validation-policy", {
        "mode": "check_agents_routing_block", "agents_md_present": has_agents, "content": content,
    }, {"agents_md_present": has_agents, "managed_routing_block": has_managed_block})
    return detect_project_stacks(project), verdict["agents_md_present"], verdict["managed_routing_block"]


def inspect_project_health(project: Path, *, rules: Path = ROOT) -> dict[str, Any]:
    """Collect a read-only diagnostic report for the project and user install."""
    report, _ = _project_health_report(project, rules)
    return report


def _permission_count(project: Path) -> int:
    if locale.getpreferredencoding(False).lower() == "utf-8":
        native = NativeProbe.request("--completion-probe", "doctor-permission-count", {"project": str(project)})
        if native is not None and set(native) == {"count"}:
            count = native["count"]
            if type(count) is int and count >= 0:
                return count
    return len(detect_project_permissions(project, native_node_scan=True, native_markers=True))


class _DoctorChecks(NamedTuple):
    facts: dict | None
    memory: dict | None
    today: date
    open_cards: int | None = None
    preview: dict | None = None


def _memory_request(project: Path, today: date) -> dict[str, Any]:
    return {
        "path": str(project_memory_store(project)), "today": today.isoformat(),
        "unicode": unicodedata.unidata_version, "statuses": sorted(RECALLABLE_STATUSES),
    }


def _doctor_checks(project: Path, output: dict[str, Any]) -> _DoctorChecks | None:
    if not NativeProbe.available() or locale.getpreferredencoding(False).lower() != "utf-8":
        return None
    try:
        today = date.today()
        memory = _memory_request(project, today)
    except (OSError, ValueError):
        return None
    payload = {"project": str(project), "memory": memory}
    try:
        payload["repo"] = repository_key(project)
        payload["output"] = output
    except (OSError, ValueError, RuntimeError):
        pass
    native = NativeProbe.request("--completion-probe", "doctor-project-checks", payload)
    return _admit_checks(native, today)


def _admit_checks(native: object, today: date) -> _DoctorChecks | None:
    if not isinstance(native, dict):
        return None
    fields = set(native)
    base = {"facts", "memory"}
    if fields == base:
        return _DoctorChecks(native["facts"], native["memory"], today)
    count = native.get("open_cards")
    valid = type(count) is int and count >= 0
    extended = base | {"open_cards"}
    complete = extended | {"preview"}
    # Preserve single-probe preview dispatch.
    if fields == complete and valid:
        return _DoctorChecks(native["facts"], native["memory"], today, count, native["preview"])
    accepted = fields in (extended, complete)
    expected = {"accept": accepted, "reuse_cards": accepted and valid}
    payload = {
        "fields": sorted(fields & complete),
        "unknown": bool(fields - complete),
        "count": min(count, 2**64 - 1) if valid else None,
    }
    plan = _exact_doctor_policy("doctor-check-admission", payload, expected)
    if not plan["accept"]:
        return None
    return _DoctorChecks(native["facts"], native["memory"], today, count if plan["reuse_cards"] else None)


def _fact_retries(native: dict, files_valid: bool, *, batched: bool) -> list[str]:
    states = {"files": "valid" if files_valid else "invalid"}
    for key in ("permissions", "active_runs"):
        count = native[key]
        states[key] = "valid" if type(count) is int and count >= 0 else "invalid"
    # Only a batched check may explicitly decline individual fields.
    if batched:
        for key in states:
            if native[key] is None:
                states[key] = "missing"
    if "missing" not in states.values():
        return list(states) if "invalid" in states.values() else []
    retry = list(states) if "invalid" in states.values() else [
        key for key, state in states.items() if state == "missing"
    ]
    return _exact_doctor_policy("doctor-fact-recovery", states, {"retry": retry})["retry"]


def _project_facts(
    project: Path, checks: _DoctorChecks | None = None,
) -> tuple[tuple[list[str], bool, bool], int, int]:
    if locale.getpreferredencoding(False).lower() == "utf-8":
        native = checks.facts if checks else NativeProbe.request(
            "--completion-probe", "doctor-project-facts", {"project": str(project)},
        )
        if isinstance(native, dict) and set(native) == {"files", "permissions", "active_runs"}:
            files = _decode_project_files(native["files"])
            permissions, runs = native["permissions"], native["active_runs"]
            retry = _fact_retries(native, files is not None, batched=checks is not None)
            if "files" in retry:
                files = _inspect_project_files(project)
            if "permissions" in retry:
                permissions = _permission_count(project)
            if "active_runs" in retry:
                runs = _active_run_count(project)
            return files, permissions, runs
    return _inspect_project_files(project), _permission_count(project), _active_run_count(project)


def _same_observation(actual: Any, expected: Any) -> bool:
    # JSON booleans compare equal to integers in Python. Preserve that distinction
    # for both count fields and instruction flags when binding a report to reads.
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same_observation(actual[key], value) for key, value in expected.items()
        )
    return actual == expected


def _checked_report(native: Any, facts: dict, output: dict) -> tuple[dict, str | None] | None:
    if not isinstance(native, dict) or set(native) != {"report", "rendered"}:
        return None
    report, rendered = native["report"], native["rendered"]
    if not isinstance(report, dict) or set(report) != {*facts, "status", "recommendations"}:
        return None
    if not all(_same_observation(report[key], value) for key, value in facts.items()):
        return None
    if report["status"] != ("attention" if facts["launchers"]["launcher_issue"] else "ok"):
        return None
    if report["recommendations"] != _recommendations(facts, output["routing_template"]):
        return None
    output_format = output["format"]
    if output_format is None:
        return (report, None) if rendered is None else None
    if not isinstance(rendered, str):
        return None
    if output_format == "json":
        try:
            if not _same_observation(json.loads(rendered), report):
                return None
        except (ValueError, RecursionError):
            return None
    else:
        # Paths and launcher warnings can contain literal newlines too.
        lines = [line for field in _markdown_fields(report) for line in field.split("\n")]
        if rendered.split("\n") != lines:
            return None
    return report, rendered


def _project_health_report(
    project: Path, rules: Path, *, output_format: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    resolved = project.expanduser().resolve()
    launcher_warning = stable_launcher_issue(rules, native_check=True)
    state_dir = project_state_dir_target(resolved)
    template = str(rules / "templates" / "repo-agents-routing.md")
    launchers = {
        "moru_launcher": str(stable_launcher_path()),
        "moru_root_pointer": str(stable_root_pointer_path()),
        "launcher_issue": launcher_warning,
    }
    output = {
        "rules": str(rules.resolve()), "launchers": launchers, "active_state_dir": str(state_dir),
        "routing_template": template, "format": output_format,
    }
    checks = _doctor_checks(resolved, output)
    (stacks, has_agents, has_managed_block), permission_count, active_runs = _project_facts(resolved, checks)
    open_cards = checks.open_cards if checks else None
    if open_cards is None:
        open_cards = NativeCards.count_open(resolved)
    if open_cards is None:
        open_cards = len(list_cards(resolved, include_settled=False))
    memory_stats = _project_memory_stats(resolved, checks)

    facts = {
        "project": str(resolved),
        "rules": output["rules"],
        "stacks": stacks,
        "detected_permission_count": permission_count,
        "instructions": {
            "agents_md_present": has_agents,
            "managed_routing_block": has_managed_block,
        },
        "state": {
            "active_state_dir": str(state_dir),
            "active_runs": active_runs,
            "open_work_cards": open_cards,
            "project_memory": memory_stats,
        },
        "launchers": launchers,
    }
    if checks and checks.memory is memory_stats:
        preview = _checked_report(checks.preview, facts, output)
        if preview is not None:
            return preview
    native = NativeProbe.request("--completion-probe", "doctor-report", {
        "facts": facts, "routing_template": template, "format": output_format,
    })
    standalone = _checked_report(native, facts, output)
    if standalone is not None:
        return standalone
    report = _assemble_report_python(facts, template)
    if output_format == "json":
        return report, json.dumps(report, ensure_ascii=False, sort_keys=True)
    return report, _render_markdown_doctor(report) if output_format == "markdown" else None


def _active_run_count(project: Path) -> int:
    native = NativeProbe.request("--completion-probe", "doctor-active-runs", {"project": str(project)})
    if native is not None and set(native) == {"active_runs"}:
        count = native["active_runs"]
        if type(count) is int and count >= 0:
            return count
    return status_snapshot(project).get("active_runs", 0)


def _project_memory_stats(project: Path, checks: _DoctorChecks | None = None) -> dict[str, int]:
    empty = {"active_records": 0, "expired_or_due": 0, "unreadable": 0}
    try:
        if checks or NativeProbe.available():
            today = checks.today if checks else date.today()
            native = checks.memory if checks else NativeProbe.request(
                "--completion-probe", "doctor-memory", _memory_request(project, today),
            )
            if (
                isinstance(native, dict) and set(native) == set(empty)
                and all(type(count) is int and count >= 0 for count in native.values())
                and date.today() == today
            ):
                return native
        records, unreadable = project_memory_scan(project)
        report = project_memory_findings(records, unreadable, today=date.today())
        return {
            "active_records": len(records),
            "expired_or_due": len(report.get("expired", [])) + len(report.get("due_for_review", [])),
            "unreadable": unreadable,
        }
    except (OSError, ValueError):
        return empty


def _recommendations(facts: dict[str, Any], template: str) -> list[str]:
    return _doctor_recommendations(
        facts["launchers"]["launcher_issue"], facts["instructions"]["agents_md_present"],
        facts["state"]["project_memory"]["expired_or_due"],
        facts["launchers"]["moru_launcher"], facts["project"], template,
    )


def _assemble_report_python(facts: dict[str, Any], template: str) -> dict[str, Any]:
    return {"status": "attention" if facts["launchers"]["launcher_issue"] else "ok",
            **facts, "recommendations": _recommendations(facts, template)}


def _markdown_fields(report: dict[str, Any]) -> list[str]:
    lines = [
        f"Moru Doctor ({report['status'].upper()}): {report['project']}",
        f"- detected stacks: {', '.join(report['stacks']) if report['stacks'] else 'none'} "
        f"(permissions: {report['detected_permission_count']})",
        f"- AGENTS.md: {'present' if report['instructions']['agents_md_present'] else 'missing'} "
        f"(managed block: {'yes' if report['instructions']['managed_routing_block'] else 'no'})",
        f"- state root: {report['state']['active_state_dir']}",
        f"- active runs: {report['state']['active_runs']}, "
        f"open work cards: {report['state']['open_work_cards']}, "
        f"project memory: {report['state']['project_memory']['active_records']} active "
        f"({report['state']['project_memory']['expired_or_due']} due)",
    ]
    if report["recommendations"]:
        lines.append("- recommendations:")
        for item in report["recommendations"]:
            lines.append(f"  * {item}")
    else:
        lines.append("- recommendations: none (healthy)")
    return lines


def _render_markdown_doctor(report: dict[str, Any]) -> str:
    return "\n".join(_markdown_fields(report))


def _parse_cli_args(argv: list[str] | None) -> tuple[Path, str]:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not any(token in ("-h", "--help", "--") for token in raw_argv):
        native = NativeProbe.request("--completion-probe", "doctor-cli-args", {
            "argv": raw_argv, "cwd": str(Path.cwd()),
        })
        if (
            isinstance(native, dict) and set(native) == {"project", "format"}
            and type(native["project"]) is str and native["format"] in ("markdown", "json")
        ):
            return Path(native["project"]), native["format"]
    parser = argparse.ArgumentParser(description="Diagnose a Moru Core project without changing it.")
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    return args.project, args.format


def main(argv: list[str] | None = None) -> int:
    project, output_format = _parse_cli_args(argv)
    _, rendered = _project_health_report(project, ROOT, output_format=output_format)
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
