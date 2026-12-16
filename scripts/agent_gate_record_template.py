"""Fill-in templates for gate records the gate hooks rejected.

Measured across real sessions, most failed gate-batch calls were argument
mistakes: a tests record without `check`/`result`, a tests result that named no
count or command, a retrospective record whose fields did not pair. The
rejection named the rule and left the agent to compose a valid record from
scratch, so the next call was often wrong again.

Everything here changes messages only. The templates are derived from the
validator's own schema (`FIELD_REQUIREMENTS`, `gate_field_enums`) so they cannot
advertise a field the check does not ask for, and nothing here decides whether a
record is accepted.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from agent_gate_evidence import FIELD_REQUIREMENTS, gate_field_enums
from support.native_probe_transport import NativeProbe


class GateRecordRejected(ValueError):
    """A pre-write rejection carrying copyable repair lines for the caller."""

    def __init__(self, message: str, hints: list[str]) -> None:
        super().__init__(message)
        self.hints = hints


_PLACEHOLDERS = {
    ("tests", "check"): "<command run>",
    ("tests", "result"): "<observed result>",
    ("retrospective check", "skills_checked"): "<canonical skill slugs this run loaded>",
    ("retrospective check", "alignment_evidence"): "<agreed baseline, revisions/interventions, ticket and artifact/check references>",
    ("retrospective check", "causal_assessment"): "<why aligned or first drift and missed detection; correction versus authorized evolution>",
    ("retrospective check", "learning_decision"): "<actual repair artifact/check result or grounded no-change>",
    ("retrospective check", "memory_decision"): "<stored|not_needed>",
    ("retrospective check", "memory_reason"): "<verified reusable lesson or evidence-based reason no capture is needed>",
    ("retrospective check", "memory_record"): "<id>:<digest>",
}


def _retrospective_extra_fields() -> list[str]:
    from agent_finish_gate_learning_validators import CAUSAL_RETROSPECTIVE_FIELDS, MEMORY_DECISION_FIELDS

    return [*CAUSAL_RETROSPECTIVE_FIELDS, *MEMORY_DECISION_FIELDS[:2]]


def _schema_for_gates(gates: Iterable[str]) -> tuple[dict[str, list[str]], dict[str, dict[str, list[str]]]]:
    gate_fields: dict[str, list[str]] = {}
    gate_enums: dict[str, dict[str, list[str]]] = {}
    for gate in dict.fromkeys(gates):
        gate_fields[gate] = list(FIELD_REQUIREMENTS.get(gate, ()))
        gate_enums[gate] = {name: list(vals) for name, vals in gate_field_enums(gate).items()}
    return gate_fields, gate_enums


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def gate_record_template(gate: str, *, hook: str = "gate-batch", extra_fields: Iterable[str] = ()) -> str:
    """Return one copyable record for exactly this gate, every required field a placeholder."""

    from agent_collaboration_plan_records import CollaborationPlanRecords

    extra_list = list(extra_fields)
    is_collab = gate in CollaborationPlanRecords.GATES
    retro_extra = _retrospective_extra_fields()
    enums = gate_field_enums(gate)
    reply = NativeProbe.request("--completion-probe", "gate-record-template", {
        "kind": "record_template",
        "gate": gate,
        "hook": hook,
        "extra_fields": extra_list,
        "is_collaboration_gate": is_collab,
        "field_names": list(FIELD_REQUIREMENTS.get(gate, ())),
        "retrospective_extra_fields": retro_extra,
        "enums": {name: list(vals) for name, vals in enums.items()},
    })
    if isinstance(reply, dict) and set(reply) == {"line"} and isinstance(reply["line"], str):
        return reply["line"]

    if is_collab:
        return (f"fill-in template for {gate}: gate-batch --from-plan "
                "validates the existing delegation plan and records its remaining role/scope/brief metadata; "
                "prepare the plan first. Worker delivery and execution require their own evidence.")

    causal = tuple(retro_extra) if gate == "retrospective check" else ()
    names = list(dict.fromkeys([*FIELD_REQUIREMENTS.get(gate, ()), *causal, *extra_list]))
    fields = {name: _placeholder(gate, name, enums) for name in names}
    if hook == "gate":
        flags = " ".join(f'--field "{name}={value}"' for name, value in fields.items())
        return f'fill-in template for {gate}: --gate-name "{gate}" {flags}'.rstrip()
    record = {"gate": gate, "status": "SUCCESS", "fields": fields}
    return f"fill-in template for {gate}: " + json.dumps(record, ensure_ascii=False, separators=(",", ":"))


_NOT_RECORDED = {
    "review hook": "review hook: the review hook records it; run review once after the gates before it",
    "commit readiness": "commit readiness: finish derives it from the current review "
                        "while reviewed bytes are unchanged; record nothing",
}


def remaining_gate_requirement_lines(remaining: list[str], loaded_skills: Iterable[str]) -> list[str]:
    """Summarize each remaining gate's required fields, loaded slugs, and enums."""

    loaded_list = sorted(loaded_skills)
    retro_extra = _retrospective_extra_fields()
    gate_fields, gate_enums = _schema_for_gates(remaining)
    reply = NativeProbe.request("--completion-probe", "gate-record-template", {
        "kind": "remaining_requirements",
        "remaining": list(remaining),
        "loaded_skills": loaded_list,
        "retrospective_extra_fields": retro_extra,
        "gate_fields": gate_fields,
        "gate_enums": gate_enums,
    })
    if isinstance(reply, dict) and set(reply) == {"lines"} and _is_str_list(reply["lines"]):
        return reply["lines"]

    lines = [f"Remaining route gates: {remaining}"]
    for gate in remaining:
        if gate in _NOT_RECORDED:
            lines.append(_NOT_RECORDED[gate])
            continue
        extra = tuple(retro_extra) if gate == "retrospective check" else ()
        names = list(dict.fromkeys([*FIELD_REQUIREMENTS.get(gate, ()), *extra]))
        if not names:
            continue
        enums = gate_field_enums(gate)
        rendered_fields: list[str] = []
        for name in names:
            if name in enums:
                rendered_fields.append(f"{name} ({'|'.join(enums[name])})")
            elif gate == "retrospective check" and name == "skills_checked" and loaded_list:
                rendered_fields.append(f"skills_checked (loaded: {', '.join(loaded_list)})")
            elif gate == "retrospective check" and name == "memory_decision":
                rendered_fields.append("memory_decision (stored|not_needed)")
            else:
                rendered_fields.append(name)
        suffix = (
            " (or structured counts: executed, passed, failed, skipped, exit_code; "
            "passed>0, failed=0, exit_code=0 passes with some skipped)"
            if gate == "tests"
            else ""
        )
        lines.append(f"Required fields for {gate}: {', '.join(rendered_fields)}{suffix}")
    return lines


def remaining_gate_template_lines(remaining: list[str], loaded_skills: Iterable[str]) -> list[str]:
    """One copyable record per remaining gate, plus the gates nobody records by hand."""

    from agent_collaboration_plan_records import CollaborationPlanRecords

    loaded_list = sorted(loaded_skills)
    gate_fields, gate_enums = _schema_for_gates(remaining)
    reply = NativeProbe.request("--completion-probe", "gate-record-template", {
        "kind": "remaining_templates",
        "remaining": list(remaining),
        "loaded_skills": loaded_list,
        "collaboration_gates": list(CollaborationPlanRecords.GATES),
        "retrospective_extra_fields": _retrospective_extra_fields(),
        "gate_fields": gate_fields,
        "gate_enums": gate_enums,
    })
    if isinstance(reply, dict) and set(reply) == {"lines"} and _is_str_list(reply["lines"]):
        return reply["lines"]

    lines = [f"Remaining route gates: {remaining}"]
    plan_hint_shown = False
    for gate in remaining:
        if gate in CollaborationPlanRecords.GATES:
            if not plan_hint_shown:
                lines.append(gate_record_template(gate))
                plan_hint_shown = True
            continue
        if gate in _NOT_RECORDED:
            lines.append(_NOT_RECORDED[gate])
            continue
        lines.append(gate_record_template(gate))
        if gate == "tests":
            lines.append(
                "tests: structured count fields executed, passed, failed, skipped, exit_code are "
                "accepted instead of or alongside result (passed>0, failed=0, exit_code=0 passes "
                "even with skipped>0; all skipped, failed>0, or nonzero exit_code fails)"
            )
        if gate == "retrospective check" and loaded_list:
            lines.append("retrospective check: skills_checked takes this run's loaded skills: "
                         + ", ".join(loaded_list))
    return lines


def _placeholder(gate: str, name: str, enums: dict[str, tuple[str, ...]]) -> str:
    if name in enums:
        return "<" + "|".join(enums[name]) + ">"
    return _PLACEHOLDERS.get((gate, name), f"<{name.replace('_', ' ')}>")


def gate_value_hints(gate: str, failures: list[str], loaded_skills: Iterable[str] = ()) -> list[str]:
    """Name the exact field a content rule rejected and one valid value shape."""

    loaded_list = sorted(loaded_skills)
    reply = NativeProbe.request("--completion-probe", "gate-record-template", {
        "kind": "value_hints",
        "gate": gate,
        "failures": list(failures),
        "loaded_skills": loaded_list,
    })
    if isinstance(reply, dict) and set(reply) == {"hints"} and _is_str_list(reply["hints"]):
        return reply["hints"]

    text = " ".join(failures).lower()
    if gate == "tests":
        return [
            'tests: put the falsifiable part in fields.result -- a count or exit status such as '
            '"result":"1163 tests passed, 0 failures" -- or pass structured counts '
            'executed/passed/failed/skipped/exit_code (passed>0, failed=0, exit_code=0), '
            'or the exact command in fields.check such as "check":"python3 -m unittest discover -s tests"'
        ]
    if gate != "retrospective check":
        return []
    hints: list[str] = []
    if "skill" in text:
        skills = ", ".join(loaded_list) or "agent_operating_skill"
        hints.append(
            "retrospective check: fields.skills_checked takes canonical slugs this run loaded, "
            f'not paths, such as "skills_checked":"{skills}"'
        )
    if "outcome" in text or "observation" in text:
        hints.append(
            "retrospective check: fields.outcome and fields.observation pair as "
            '"no_reusable_gap" + "not_needed", "no_skill_used" + "not_needed" '
            '(with "skills_checked":"none"), or "reusable_gap" + "recorded"'
        )
    if "learning decision" in text:
        hints.append(
            'retrospective check: fields.learning_decision must name the specific existing check/rule/owner '
            'kept (e.g. "Keep existing <check/rule>; no reusable gap"). A gap repaired in a hook, validator, '
            'test or code is "no_reusable_gap" + "not_needed" with the repaired owner and its test named '
            '(e.g. "Repaired <owner> with <test>; no reusable skill gap"). Use "outcome":"reusable_gap", '
            '"observation":"recorded" only when a skill document must change, with the repair summary'
        )
    if "efficiency" in text:
        hints.append(
            'retrospective check: fields.efficiency is "no_waste", "unmeasured" or '
            '"improvement_needed" and needs fields.efficiency_evidence such as '
            '"efficiency_evidence":"<what was measured>"; improvement_needed also needs '
            "efficiency_cause, efficiency_reduction and efficiency_verification"
        )
    return hints


def content_rejection_hints(
    by_gate: dict[str, list[str]], loaded_skills: Iterable[str], hook: str,
) -> list[str]:
    """Batch value hints and repair templates for every rejected gate."""

    from agent_collaboration_plan_records import CollaborationPlanRecords

    loaded_list = sorted(loaded_skills)
    gate_fields, gate_enums = _schema_for_gates(by_gate.keys())
    reply = NativeProbe.request("--completion-probe", "gate-record-template", {
        "kind": "content_rejection_hints",
        "by_gate": [[gate, list(failures)] for gate, failures in by_gate.items()],
        "loaded_skills": loaded_list,
        "hook": hook,
        "collaboration_gates": list(CollaborationPlanRecords.GATES),
        "retrospective_extra_fields": _retrospective_extra_fields(),
        "gate_fields": gate_fields,
        "gate_enums": gate_enums,
    })
    if isinstance(reply, dict) and set(reply) == {"hints"} and _is_str_list(reply["hints"]):
        return reply["hints"]

    hints: list[str] = []
    for gate, gate_failures in by_gate.items():
        if gate_failures:
            hints.extend(gate_value_hints(gate, gate_failures, loaded_list))
            extra: tuple[str, ...] = ()
            if gate == "retrospective check" and any("efficiency" in text for text in gate_failures):
                extra = ("efficiency", "efficiency_evidence", *(
                    name for name in ("efficiency_cause", "efficiency_reduction", "efficiency_verification")
                    if any(name.replace("_", " ") in text for text in gate_failures)))
            if gate == "retrospective check" and any("memory_record" in text for text in gate_failures):
                if "memory_record must be absent for not_needed" in gate_failures:
                    hints.append("retrospective check: remove fields.memory_record for not_needed; keep memory_reason")
                else:
                    extra = (*extra, "memory_record")
            hints.append(gate_record_template(gate, hook=hook, extra_fields=extra))
    return hints
