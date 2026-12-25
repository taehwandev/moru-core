"""Resolve runtime-neutral task stages into Codex worker profiles."""

from __future__ import annotations

from typing import Any, Mapping

from support.native_probe_transport import NativeProbe
from workflow_request import CODEX_MODEL_BY_TIER, requires_code_authoring


WORK_KINDS = (
    "auto",
    "prd_design",
    "research",
    "analysis",
    "implementation",
    "complex_implementation",
    "repetitive",
    "final_review",
)

ORCHESTRATOR_PROFILE = {
    "role": "orchestrator",
    "model_tier": "frontier",
    "codex_model": CODEX_MODEL_BY_TIER["frontier"],
    "reasoning_effort": "medium",
}

WORK_PROFILES = {
    "prd_design": {"model_tier": "frontier", "reasoning_effort": "high"},
    "research": {"model_tier": "balanced", "reasoning_effort": "low"},
    "analysis": {"model_tier": "balanced", "reasoning_effort": "medium"},
    "implementation": {"model_tier": "balanced", "reasoning_effort": "medium"},
    "complex_implementation": {"model_tier": "frontier", "reasoning_effort": "high"},
    "repetitive": {"model_tier": "fast", "reasoning_effort": "low"},
    "final_review": {"model_tier": "frontier", "reasoning_effort": "xhigh"},
}

AUTO_WORK_KINDS = {
    "analysis": "analysis",
    "prd": "prd_design",
    "spec": "prd_design",
    "plan": "research",
    "planning": "research",
    "task": "analysis",
    "review": "final_review",
    "docs-review": "final_review",
}

IMPLEMENTATION_COMMANDS = {
    "build",
    "bugfix",
    "code-simplify",
    "docs",
    "editorial",
    "feature",
    "refactor",
    "workflow-setup",
    "writing",
}

NON_AUTHORING_REPETITIVE_COMMANDS = {"test"}


def _same_profile_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_profile_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_profile_json(a, b) for a, b in zip(left, right))
    return left == right


def select_work_kind(
    command: str,
    classification: Mapping[str, object],
    requested_kind: str,
    complexity_evidence: str = "",
) -> tuple[str, str]:
    effort = str(classification.get("effort", ""))
    authoring = _requires_code_authoring(command, classification)
    error: str | None = None
    selected: str | None = None
    selection_reason: str | None = None
    if requested_kind != "auto":
        if requested_kind == "complex_implementation":
            if effort not in {"deep", "specialist"} and not complexity_evidence.strip():
                error = (
                    "Complex implementation requires deep/specialist classification or "
                    "--complexity-evidence from local inspection."
                )
            else:
                reason = complexity_evidence.strip() or f"{effort} effort is explicit complexity evidence"
                selected, selection_reason = requested_kind, f"complex implementation evidence: {reason}"
        elif requested_kind == "repetitive":
            if authoring:
                error = "Luna cannot write or modify code; select the Terra implementation profile instead."
            elif command not in NON_AUTHORING_REPETITIVE_COMMANDS:
                error = "Luna is limited to read-only non-authoring repetitive work."
            else:
                selected, selection_reason = requested_kind, "explicit work kind `repetitive`"
        else:
            selected, selection_reason = requested_kind, f"explicit work kind `{requested_kind}`"
    else:
        auto_work_kind = AUTO_WORK_KINDS.get(command)
        if auto_work_kind:
            selected, selection_reason = auto_work_kind, f"route `{command}` selects `{auto_work_kind}`"
        elif command == "test" and effort == "quick" and not authoring:
            selected, selection_reason = "repetitive", "quick non-authoring test route selects the read-only Luna profile"
        elif command in IMPLEMENTATION_COMMANDS and effort in {"deep", "specialist"}:
            selected, selection_reason = "complex_implementation", f"{effort} effort is explicit complexity evidence"
        else:
            selected, selection_reason = "implementation", "normal implementation defaults to Terra medium"

    if error is None and selected in WORK_PROFILES:
        fallback: dict[str, Any] = {
            "ok": True, "work_kind": selected, "selection_reason": selection_reason,
            "profile": profile_for_work_kind(selected), "error": None,
        }
    else:
        fallback = {
            "ok": False, "work_kind": None, "selection_reason": None, "profile": None,
            "error": error or f"Unsupported work kind `{selected}`",
        }
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "dispatch-select-work-kind", {
            "command": command, "effort": effort, "requested_kind": requested_kind,
            "complexity_evidence": complexity_evidence, "requires_code_authoring": authoring,
            "codex_models": dict(CODEX_MODEL_BY_TIER),
        })
        if isinstance(reply, dict) and _same_profile_json(reply, fallback):
            fallback = reply
    if not fallback["ok"]:
        raise ValueError(str(fallback["error"]))
    return str(fallback["work_kind"]), str(fallback["selection_reason"])


def _requires_code_authoring(command: str, classification: Mapping[str, object]) -> bool:
    if command in IMPLEMENTATION_COMMANDS:
        return True
    return requires_code_authoring(str(classification.get("request") or ""))


def profile_for_work_kind(work_kind: str) -> dict[str, str]:
    try:
        profile = WORK_PROFILES[work_kind]
    except KeyError as error:
        raise ValueError(f"Unsupported work kind `{work_kind}`") from error
    model_tier = profile["model_tier"]
    return {
        "work_kind": work_kind,
        "model_tier": model_tier,
        "codex_model": CODEX_MODEL_BY_TIER[model_tier],
        "reasoning_effort": profile["reasoning_effort"],
    }
