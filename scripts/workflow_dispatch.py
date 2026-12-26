"""Build safe Codex subtask handoffs from workflow execution profiles."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Mapping

from workflow_dispatch_evidence import (
    execution_capsule_state as _execution_capsule_state,
    isolated_worker_evidence as _isolated_worker_evidence,
)
from workflow_dispatch_handoff import (
    build_handoff_state,
    build_handoff_prompt,
    codex_argv as _codex_argv,
    execution_policy as _execution_policy,
    native_worker_dispatch as _native_worker_dispatch,
)
from workflow_dispatch_launch import (
    execute_dispatch_manifest as _execute_dispatch_manifest,
    print_dispatch_manifest as _print_dispatch_manifest,
)
from workflow_dispatch_profiles import (
    ORCHESTRATOR_PROFILE,
    WORK_KINDS,
    profile_for_work_kind,
    select_work_kind,
)
from agent_capability_policy import READ_ONLY_WORK_KINDS, capability_profile, validate_capability_profile
from agent_worktree_identity import new_worktree_path as _new_worktree_path
from agent_os_api import api_contract_manifest, runtime_adapter_contract, validate_runtime_adapter_contract
from workflow_classified_exemption import (
    parent_capsule_exemption,
    parent_evidence_path,
)
from workflow_request import (
    classified_route_block_reason,
    classify_request,
    route_block_reason,
)
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from workflow_dispatch_retry import DEFAULT_MAX_RETRIES, WorkerOutcome


def _validated_capability(
    selected_kind: str, *, isolation_required: bool
) -> tuple[dict[str, object], dict[str, object]]:
    """The worker's capability profile and runtime contract, both proven valid.

    Both are validated here rather than at use because an invalid profile must
    stop the dispatch, not reach a launcher that would read it as permission.
    """

    capability = capability_profile(selected_kind, isolation_required=isolation_required)
    capability_failures = validate_capability_profile(capability)
    if capability_failures:
        raise ValueError("invalid capability profile: " + "; ".join(capability_failures))
    runtime_contract = runtime_adapter_contract(
        "codex",
        capabilities={
            "read_only": capability["sandbox_mode"] == "read-only",
            "workspace_write": capability["sandbox_mode"] == "workspace-write",
            "isolated_write": capability.get("isolation_mode") == "isolated-write",
        },
        enforcement=str(capability["enforcement"]),
    )
    runtime_failures = validate_runtime_adapter_contract(runtime_contract)
    if runtime_failures:
        raise ValueError("invalid runtime adapter contract: " + "; ".join(runtime_failures))
    return capability, runtime_contract


def _worker_invocation(
    *,
    command: str,
    request: str,
    selected_kind: str,
    handoff_state: Mapping[str, object],
    continuation_scope: str,
    capability: Mapping[str, object],
    project: Path,
    profile: Mapping[str, str],
    sandbox_mode: str,
) -> tuple[str, list[str]]:
    """Where the worker runs and the argv that starts it there.

    The two are decided together because the working directory is an argument
    of the command: a capability that asks for an isolated worktree has to name
    that path in the argv, and deciding them apart is how they drift.
    """

    handoff_prompt = build_handoff_prompt(
        command,
        request,
        selected_kind,
        handoff_state,
        non_authoring=selected_kind in READ_ONLY_WORK_KINDS,
        continuation_scope=continuation_scope,
    )
    isolated_worktree = capability.get("working_dir_kind") == "worktree"
    worktree_path = str(_new_worktree_path(project)) if isolated_worktree else ""
    working_dir = Path(worktree_path) if worktree_path else project
    output_paths = handoff_state.get("worker_output_paths")
    last_message = (
        Path(str(output_paths["last_message_path"]))
        if isinstance(output_paths, Mapping) and output_paths.get("last_message_path")
        else None
    )
    prefix = _manifest_argv_prefix(project, profile, sandbox_mode, working_dir, isolated_worktree, last_message)
    if prefix is not None:
        return worktree_path, [*prefix, handoff_prompt]
    return worktree_path, _codex_argv(
        project,
        profile,
        sandbox_mode,
        handoff_prompt,
        working_dir,
        output_last_message=last_message,
    )


def _manifest_argv_prefix(project, profile, sandbox, working_dir, isolated, last_message):
    """Keep the prompt local and reject any change to the selected worker boundary."""
    if type(profile) is not dict or not NativeProbe.available():
        return None
    model, effort = profile.get("codex_model"), profile.get("reasoning_effort")
    if not all(type(field) is str for field in (model, effort, sandbox)):
        return None
    output = str(last_message.expanduser()) if last_message is not None else None
    reply = NativeProbe.request("--completion-probe", "dispatch-manifest-argv", {
        "model": model, "effort": effort, "sandbox": sandbox,
        "project": str(project), "worktree": str(working_dir) if isolated else None,
        "output": output,
    })
    if type(reply) is not dict or reply.keys() != {"argv"}:
        return None
    argv = reply["argv"]
    if (type(argv) is list and argv[:4] == ["codex", "exec", "--model", model]
            and argv[4:6] == ["--config", f'model_reasoning_effort="{effort}"']
            and argv[6:10] == ["--sandbox", sandbox, "--cd", str(working_dir)]
            and argv[10:] == (["-o", output] if output is not None else [])):
        return argv
    return None


def build_dispatch_manifest(
    command: str,
    request: str,
    project: Path,
    *,
    continuation_scope: str = "",
    work_kind: str = "auto",
    execution_phase: str = "reasoning",
    complexity_evidence: str = "",
    route: Mapping[str, object] | None = None,
    request_classified: bool = False,
    classification_evidence: str = "",
    request_classification: Mapping[str, object] | None = None,
    parent_model: str = "",
    parent_reasoning_effort: str = "",
    parent_sandbox_mode: str = "",
    isolation_required: bool = False,
    heartbeat_interval_seconds: float = 0,
    partial_result_id: str = "",
    rules: Path | None = None,
    evidence_path: Path | None = None,
    worker_evidence_path: Path | None = None,
    parent_context_reusable: bool = True,
    reserve_worker_evidence: bool = False,
    worker_reservation_token: str = "",
    defer_capsule_validation: bool = False,
) -> dict[str, object]:
    """Create an inspectable dispatch decision for one bounded task stage."""
    classification = dict(
        request_classification
        or classify_request(request, continuation_scope=continuation_scope)
    )
    lexical_project = project.expanduser().absolute()
    project = project.expanduser().resolve()
    rules = (rules or Path(__file__).resolve().parents[1]).expanduser().resolve()
    parent_evidence = _parent_evidence_path(project, evidence_path)
    _raise_if_request_is_blocked(
        command,
        request,
        classification,
        continuation_scope=continuation_scope,
        request_classified=request_classified,
        classification_evidence=classification_evidence,
        project=project,
        rules=rules,
        evidence_path=parent_evidence,
    )
    selected_kind, profile, sandbox_mode, execution_mode, same_profile, selection_reason = (
        _select_execution_context(
            command,
            classification,
            work_kind=work_kind,
            execution_phase=execution_phase,
            complexity_evidence=complexity_evidence,
            parent_model=parent_model,
            parent_reasoning_effort=parent_reasoning_effort,
            parent_sandbox_mode=parent_sandbox_mode,
            isolation_required=isolation_required,
        )
    )
    handoff_state = build_handoff_state(
        command=command,
        project=project,
        lexical_project=lexical_project,
        rules=rules,
        route=route,
        parent_evidence=parent_evidence,
        parent_context_reusable=parent_context_reusable,
        worker_evidence_path=worker_evidence_path,
        execution_mode=execution_mode,
        reserve_worker_evidence=reserve_worker_evidence,
        worker_reservation_token=worker_reservation_token,
        defer_capsule_validation=defer_capsule_validation,
        execution_capsule_state=_execution_capsule_state,
        isolated_worker_evidence=_isolated_worker_evidence,
    )
    capability, runtime_contract = _validated_capability(
        selected_kind, isolation_required=isolation_required
    )
    worktree_path, argv = _worker_invocation(
        command=command,
        request=request,
        selected_kind=selected_kind,
        handoff_state=handoff_state,
        continuation_scope=continuation_scope,
        capability=capability,
        project=project,
        profile=profile,
        sandbox_mode=sandbox_mode,
    )
    execution_mode, native_worker = _native_worker_dispatch(
        execution_mode,
        profile,
        argv[-1],
        handoff_state,
        sandbox_mode=sandbox_mode,
        parent_sandbox_mode=parent_sandbox_mode,
    )
    manifest = {
        "schema_version": 1,
        "project": str(project),
        "command": command,
        "request": request,
        "continuation_scope": continuation_scope,
        "request_classification": classification,
        "orchestrator_profile": ORCHESTRATOR_PROFILE,
        "work_profile": profile,
        "work_kind": selected_kind,
        "authoring_policy": capability["authoring_policy"],
        "sandbox_mode": capability["sandbox_mode"],
        "capability_profile": capability,
        "api_contract": api_contract_manifest(),
        "runtime_adapter": runtime_contract,
        "selection_reason": selection_reason,
        "execution_mode": execution_mode,
        "native_worker": native_worker,
        "profile_matches_parent": same_profile,
        "isolation_required": isolation_required,
        "worktree_path": worktree_path or None,
        "heartbeat_interval_seconds": max(0.0, float(heartbeat_interval_seconds)),
        "max_retries": DEFAULT_MAX_RETRIES,
        "partial_result_id": str(partial_result_id or ""),
        "handoff_state": handoff_state,
        # Kept for programmatic callers. Human-facing output always redacts it:
        # launch revalidates and rebuilds this argv immediately before execution.
        "codex_exec_argv": argv,
        "execution_policy": _execution_policy(execution_mode),
    }
    verdict = validate_dispatch_manifest(manifest)
    if not verdict["valid"]:
        raise ValueError("invalid dispatch manifest: " + "; ".join(verdict["failures"]))
    return manifest


def validate_dispatch_manifest(manifest: Mapping[str, object]) -> dict[str, object]:
    """Fail-closed invariant validation for an assembled dispatch manifest."""
    failures: list[str] = []
    if type(manifest.get("schema_version")) is not int or manifest.get("schema_version") != 1:
        failures.append("dispatch manifest has unsupported schema_version")
    exec_mode = manifest.get("execution_mode")
    if exec_mode not in ("inline", "native", "child"):
        failures.append("dispatch manifest has invalid execution_mode")
    sandbox = manifest.get("sandbox_mode")
    if sandbox not in ("read-only", "workspace-write", "isolated-write"):
        failures.append("dispatch manifest has invalid sandbox_mode")
    isolated = manifest.get("isolation_required")
    if type(isolated) is not bool:
        failures.append("dispatch manifest isolation_required must be boolean")
    elif isolated:
        if exec_mode != "child":
            failures.append("isolated dispatch requires child execution_mode")
        wt = manifest.get("worktree_path")
        if sandbox != "read-only" and (type(wt) is not str or not wt):
            failures.append("isolated writable dispatch requires a worktree_path")
    hb = manifest.get("heartbeat_interval_seconds")
    if type(hb) not in (int, float) or hb < 0.0:
        failures.append("dispatch manifest heartbeat_interval_seconds must be non-negative")
    retries = manifest.get("max_retries")
    if type(retries) is not int or retries < 0:
        failures.append("dispatch manifest max_retries must be a non-negative integer")
    argv = manifest.get("codex_exec_argv")
    if type(argv) is not list or not argv or not all(type(item) is str for item in argv):
        failures.append("dispatch manifest codex_exec_argv must be a non-empty string list")
    fallback = {"valid": not failures, "failures": failures}
    if NativeProbe.available():
        projected = {
            k: manifest.get(k) for k in (
                "schema_version", "execution_mode", "sandbox_mode", "isolation_required",
                "worktree_path", "heartbeat_interval_seconds", "max_retries", "codex_exec_argv",
            )
        }
        reply = NativeProbe.request("--completion-probe", "dispatch-manifest-validate", {"manifest": projected})
        if (isinstance(reply, dict) and set(reply) == {"valid", "failures"}
                and type(reply["valid"]) is bool and reply == fallback):
            return reply
    return fallback


def _raise_if_request_is_blocked(
    command: str,
    request: str,
    classification: Mapping[str, object],
    *,
    continuation_scope: str = "",
    request_classified: bool,
    classification_evidence: str,
    project: Path | None = None,
    rules: Path | None = None,
    evidence_path: Path | None = None,
) -> None:
    """Block a dispatch whose request was never actually resolved.

    ``--request-classified`` used to replace the classifier's verdict with a
    regex over free text the caller wrote about itself. Dispatch always has the
    real request in hand, so the classifier's verdict is dropped only when a
    ready and valid parent capsule proves a parent already resolved it.
    """

    exempt = False
    if request_classified:
        exempt, _reason = parent_capsule_exemption(
            project,
            rules,
            parent_evidence_path(project, evidence_path),
            command=command,
            request=request,
            continuation_scope=continuation_scope,
        )
    reason = route_block_reason(command, None if exempt else classification)
    if not reason and request_classified:
        reason = classified_route_block_reason(command, classification_evidence)
    if reason:
        raise ValueError(reason)


def _select_execution_context(
    command: str,
    classification: Mapping[str, object],
    *,
    work_kind: str,
    execution_phase: str,
    complexity_evidence: str,
    parent_model: str,
    parent_reasoning_effort: str,
    parent_sandbox_mode: str,
    isolation_required: bool,
) -> tuple[str, Mapping[str, str], str, str, bool, str]:
    selected_kind, selection_reason = select_work_kind(
        command, classification, work_kind, complexity_evidence
    )
    profile = profile_for_work_kind(selected_kind)
    sandbox_mode = (
        "read-only" if selected_kind in READ_ONLY_WORK_KINDS else "workspace-write"
    )
    parent_fields = (parent_model, parent_reasoning_effort, parent_sandbox_mode)
    if execution_phase not in {"reasoning", "mechanical"}:
        raise ValueError("Unsupported execution phase")
    mechanical = execution_phase == "mechanical"
    if mechanical and not all(parent_fields):
        raise ValueError("Mechanical dispatch needs the current parent model, effort and sandbox; do not guess them.")
    target = (profile["codex_model"], profile["reasoning_effort"], sandbox_mode)
    same_profile = (parent_fields[1:] == ("low", sandbox_mode) if mechanical else parent_fields == target)
    mode = "child" if isolation_required else ("native" if mechanical and not same_profile else "inline")
    if mechanical:
        profile = dict(profile, codex_model=parent_model, model_tier="inherited", reasoning_effort="low")
    # Keep isolation and profile constraints local even when the probe supplies the decision.
    if all(type(field) is str for field in parent_fields) and type(isolation_required) is bool:
        result = NativeProbe.request("--dispatch-context-probe", "select", {
            "phase": execution_phase, "parent": parent_fields, "target": list(target),
            "isolated": isolation_required,
        })
        value = result["value"] if type(result) is dict and set(result) == {"value"} else None
        if (type(value) is list and len(value) == 3 and value[0] == mode
                and value[1] is same_profile and type(value[2]) is str and value[2]):
            reason = value[2] if mechanical else f"{selection_reason}; {value[2]}"
            return selected_kind, profile, sandbox_mode, value[0], value[1], reason
    if mechanical:
        return selected_kind, profile, sandbox_mode, mode, same_profile, "resolved mechanical phase inherits the current model with low worker reasoning"
    # Dispatch is an execution-boundary decision, not a model-switching
    # mechanism. Keep any profile mismatch inspectable, but stay in the
    # parent session unless the caller explicitly requires isolation.
    if isolation_required:
        execution_reason = "explicit isolation requires a child process"
    elif not all(parent_fields):
        execution_reason = "parent profile is incomplete; continue inline"
    elif same_profile:
        execution_reason = "parent profile matches; continue inline"
    else:
        execution_reason = "parent profile differs; continue inline without a nested Codex process"
    return (
        selected_kind,
        profile,
        sandbox_mode,
        mode,
        same_profile,
        f"{selection_reason}; {execution_reason}",
    )


def _parent_evidence_path(project: Path, evidence_path: Path | None) -> Path:
    return evidence_path.expanduser().resolve() if evidence_path else project_state_dir_target(project) / "preflight.json"


def execute_dispatch_manifest(
    manifest: Mapping[str, object],
    *,
    runner: Callable[[list[str]], int | WorkerOutcome] | None = None,
) -> int:
    return _execute_dispatch_manifest(
        manifest,
        runner=runner,
        execution_capsule_state=_execution_capsule_state,
        isolated_worker_evidence=_isolated_worker_evidence,
        codex_argv=_codex_argv,
        build_handoff_prompt=build_handoff_prompt,
    )


def print_dispatch_manifest(manifest: Mapping[str, object], output_format: str) -> None:
    _print_dispatch_manifest(manifest, output_format)
