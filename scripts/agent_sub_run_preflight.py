"""Prepare a session-bound Moru Core run for an HQ sub run before the worker starts.

Owner: pre-start session-bound Moru preflight helper for HQ sub runs.
Allowed imports: Python standard library and read-only checkout policy.
Forbidden imports: claude_pretool_*, finish/gate validators, provider runtimes.
Callers/tests: scripts/agent_sub_run.py, Moru Control sub-run launcher;
tests/test_agent_sub_run_preflight.py.
Verification: PYTHONPATH=tests:scripts python3 -m unittest tests/test_agent_sub_run_preflight.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from agent_live_verification import LiveVerification

EFFECTS = ("read", "local_write", "git_write", "external_write", "destructive")
EFFECT_RANK = {name: idx for idx, name in enumerate(EFFECTS)}
APPROVAL_REQUIRED_FROM = "git_write"
ISOLATIONS = ("worktree", "readonly", "shared")
DEFAULT_START_TIMEOUT_SECONDS = 180
_START_TIMEOUT_ENV = "MORU_SUB_RUN_START_TIMEOUT_SECONDS"
_MAX_START_TIMEOUT_SECONDS = 600
READONLY_ROUTES = frozenset({"review", "triage", "analysis"})
RUNTIME_MAP = {"claude": "claude", "codex": "codex", "agy": "antigravity", "antigravity": "antigravity", "grok": "grok"}
RUNTIME_SESSION_ENV = {
    "claude": "CLAUDE_CODE_SESSION_ID",
    "codex": "CODEX_THREAD_ID",
    "antigravity": "ANTIGRAVITY_CONVERSATION_ID",
    "grok": "GROK_SESSION_ID",
}
_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:-]{0,127}$")
_SLUG_BAD_RE = re.compile(r"[^a-z0-9-]+")
_INHERITED_ENV_KEYS = (
    "MORU_AI_TOOL", "MORU_SESSION_ID", "MORU_RUN_ID", "MORU_WORKER_EVIDENCE",
    "MORU_HQ_RUN_ID", "MORU_HQ_ATTEMPT_RUN_ID", "MORU_HQ_SUB_REQUEST_ID",
    "MORU_WORKER_RESERVATION_TOKEN", "MORU_PARENT_EVIDENCE_READONLY",
    "MORU_CAPABILITY_ENFORCEMENT", "MORU_SUB_RUN_EVIDENCE", "MORU_CORE_RUN_ID",
    "MORU_HQ_APPROVED_EFFECT", "MORU_RAW_AGENTS_GRANT", "CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID",
    "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID", "AGY_CONVERSATION_ID",
    "GROK_SESSION_ID", "GEMINI_SESSION_ID",
)


class StartTimeout(RuntimeError):
    """Temporary launcher failure, distinct from an admission refusal."""


def _safe_intent(req_id: str, explicit: str | None = None) -> str:
    slug = _SLUG_BAD_RE.sub("-", (explicit or f"hq-{req_id}").strip().lower()).strip("-")[:48]
    return slug if len(slug) >= 3 else "hq-sub-run"


def _resolve_effects(
    isolation: str, requested_effect: str | None, approved_effect: str | None, command: str | None,
) -> tuple[str, str, str]:
    """Validate and resolve (route_command, requested_effect, approved_effect) without widening."""
    if isolation not in ISOLATIONS:
        raise ValueError(f"isolation must be one of {', '.join(ISOLATIONS)}")
    if requested_effect is not None and requested_effect not in EFFECT_RANK:
        raise ValueError(f"unsupported requested_effect: {requested_effect}")
    if approved_effect is not None and approved_effect not in EFFECT_RANK:
        raise ValueError(f"unsupported approved_effect: {approved_effect}")
    if isolation == "readonly":
        if requested_effect is not None and requested_effect != "read":
            raise ValueError(f"readonly sub run cannot request effect `{requested_effect}`")
        if approved_effect is not None and approved_effect != "read":
            raise ValueError(f"readonly sub run cannot approve effect `{approved_effect}`")
        route = command or "review"
        if route not in READONLY_ROUTES:
            raise ValueError(f"readonly sub run cannot use writable route `{route}`")
        return route, "read", "read"
    req_eff = requested_effect or "local_write"
    if approved_effect is not None and EFFECT_RANK[approved_effect] > EFFECT_RANK[req_eff]:
        raise ValueError(f"approved_effect `{approved_effect}` cannot widen requested_effect `{req_eff}`")
    if EFFECT_RANK[req_eff] >= EFFECT_RANK[APPROVAL_REQUIRED_FROM]:
        if approved_effect is None or EFFECT_RANK[approved_effect] < EFFECT_RANK[req_eff]:
            raise ValueError(f"effect `{req_eff}` requires explicit approval in the current request")
        app_eff = approved_effect
    else:
        app_eff = approved_effect or req_eff
    # A deletion the owner approved (destructive) is cleanup work, and a read-only request is analysis: neither route
    # has a tests gate, which a run that only removes worktrees or only investigates could never pass under `feature`.
    default = {"destructive": "cleanup", "read": "analysis"}.get(req_eff, "feature")
    return (command or default), req_eff, app_eff


def _verify_target_and_workdir(
    target_repo: Path, work_dir: Path, isolation: str, req_id: str | None
) -> tuple[Path, Path]:
    resolved_target = target_repo.expanduser().resolve()
    resolved_work = work_dir.expanduser().resolve()
    if not resolved_target.is_dir():
        raise ValueError(f"target_repo does not exist: {resolved_target}")
    if not resolved_work.is_dir():
        raise ValueError(f"work_dir does not exist: {resolved_work}")
    if isolation == "worktree":
        from agent_linked_checkout import registered_task, require_owned
        try:
            if target_repo.expanduser() != resolved_target or work_dir.expanduser() != resolved_work:
                raise ValueError("noncanonical path")
            name, _ = registered_task(resolved_target, resolved_work)
            if req_id and resolved_work.name != f"hq-{req_id}":
                raise ValueError("request mismatch")
            if resolved_work.parent != resolved_target / ".moru/worktrees":
                require_owned(resolved_target, name)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise ValueError(f"work_dir ({resolved_work}) disagrees with target worktree ({resolved_target})") from error
        from agent_checkout_judgment import default_integration_ref, protected_branch

        if name.startswith("release/") or (name and protected_branch(
                resolved_target, name, default_integration_ref(resolved_target))):
            raise ValueError("HQ worktrees require a task branch outside reserved branch names")
    elif resolved_work != resolved_target:
        raise ValueError(f"work_dir ({resolved_work}) disagrees with target_repo ({resolved_target})")
    return resolved_target, resolved_work


def _clean_start_env(
    moru_runtime: str, session_id: str, hq_run_id: str | None, req_id: str | None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    for key in _INHERITED_ENV_KEYS:
        env.pop(key, None)
    # Declare the child sub run's own runtime and session so parent ancestry never leaks in.
    env["MORU_AI_TOOL"] = moru_runtime
    if moru_runtime in RUNTIME_SESSION_ENV:
        env[RUNTIME_SESSION_ENV[moru_runtime]] = session_id
    if hq_run_id:
        env["MORU_HQ_ATTEMPT_RUN_ID"] = hq_run_id
    if req_id:
        env["MORU_HQ_SUB_REQUEST_ID"] = req_id
    return env


def _parse_start_output(stdout: str) -> tuple[str | None, Path | None]:
    run_id: str | None = None
    evidence: Path | None = None
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("- run id:"):
            run_id = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("- evidence:"):
            evidence = Path(stripped.split(":", 1)[1].strip())
    return run_id, evidence


def format_worker_prompt(prompt: str, handoff: dict[str, Any]) -> str:
    """Prepend the bound Moru preflight context so the worker uses this exact run."""
    lines = [
        "[Moru Sub-Run Preflight]",
        f"- Target repo: {handoff['targetRepo']}",
        "- cwd: target repo" if handoff['workDir'] == handoff['targetRepo'] else f"- cwd: {handoff['workDir']}",
        f"- Run: {handoff['coreRunId']}",
        f"- Evidence: {handoff['evidencePath']}",
        f"- Session: {handoff['sessionId']}" + (
            " (placeholder; first hook binds your session)" if handoff.get("rebind") else ""),
        f"- Approved effect: {handoff['approvedEffect']} (no escalation without approval)",
    ]
    if handoff.get("allowRawAgents"):
        lines.append("- Raw agent CLIs: allowed for this run (owner-approved)")
    if handoff["approvedEffect"] == "read":
        lines.extend([
            "Already started. Keep the project read-only. Even with no diff, follow the bound route's required "
            "gates, review if required, and finish. The hooks may record only this run's Moru evidence.",
            "If plan mode or permissions prevent closeout, report findings and the blocked step once. "
            "Keep restrictions in place, do not request write access or claim verification.",
        ])
    else:
        lines.append("Already started. Use this run for review and finish before reporting completion.")
        if handoff["workDir"] == handoff["targetRepo"] and handoff.get("route") in ("test", "cleanup"):
            lines.append("Operate in this existing checkout. Do not create a worktree or branch or edit source. "
                         "If code changes are needed, return that scope to the lead for a separate implementation run.")
    if handoff["approvedEffect"] in {"git_write", "external_write"} and handoff.get("route") != "cleanup":
        lines.append("For approved commits, stage named files and check the staged diff before committing. "
                     "Preserve unrelated edits and existing staged work.")
    if handoff["approvedEffect"] == "git_write" and handoff["workDir"] != handoff["targetRepo"]:
        lines.extend([
            "Only for owner-approved local main integration, review the entire main..HEAD range and pending edits.",
            "Run your own checks, review and finish here, then commit any approved edits. Never reuse another receipt.",
            "Verify a clean target on main, ancestry and exact reviewed HEAD. In this session run",
            f'git -C {shlex.quote(handoff["targetRepo"])} merge --ff-only <full-reviewed-SHA>',
            "Verify main afterwards. A commit alone does not authorize merging. No push or deployment.",
        ])
    if handoff.get("approvedDiscardWorktrees"):
        lines.append("The owner approved discarding these worktrees with their uncommitted work. For each, "
                     "issue these literal commands separately, then verify both listings:")
        for path, bound in handoff["approvedDiscardWorktrees"].items():
            lines.extend([f'git worktree remove --force "{path}"', f'git branch -D "{bound["branch"]}"'])
        lines.append("A refusal means the worktree is in use, changed since approval, or its branch has "
                     "unmerged commits. Keep it, continue with the others and report it.")
    elif handoff.get("approvedDiscard"):
        lines.extend(["Use only the bound discard paths, one literal command at a time from this worker.",
                      'git worktree remove --force "<absolute approved path>"',
                      "Keep branches and stashes. Finish checks the archive and worktree listing."])
    elif handoff.get("approvedPath"):
        target = Path(handoff["approvedPath"])
        verb = "rm" if target.is_file() else "rm -r"
        lines.extend(["Confirm the owner's exact cleanup scope and native permission. Only this target is bound:",
                      f"{verb} -- {shlex.quote(str(target))}",
                      "Verify its absence. If blocked, preserve it and report the reason. Never broaden the path."])
    elif handoff.get("route") == "cleanup" and handoff["approvedEffect"] == "destructive":
        lines.extend([
            "For each authorized, clean, settled and integrated Git-registered linked checkout, "
            "issue separate literal commands from this worker. Never use a shell loop, chain or substitution.",
            'git -C "<target repo>" worktree remove "<absolute registered path>"',
            'git -C "<target repo>" branch -d "<verified branch>"',
            "If a settled sibling holds only uncommitted copies already in the integration branch, discard them first:",
            'git -C "<absolute registered path>" restore --staged --worktree -- .',
            'git -C "<absolute registered path>" clean -fd -- .',
            "Substitute actual values before calling. Recheck the branch tip after successful removal. "
            "Preserve dirty, active, locked or unverified work and required recovery evidence. "
            "Continue independent targets and verify both listings.",
        ])
    if handoff["approvedEffect"] == "external_write" and handoff.get("route") in {"release", "ship"}:
        lines.append("Use only this bound release workflow. Verify current owner approval for the exact repo, "
                     "app, destination and build. Check the revision and artifact provenance in this isolated "
                     "checkout and follow release gates and target readback. Stop on mismatch or missing approval. "
                     "Preserve prior artifacts and worktrees. Never reuse a commit receipt for upload.")
    elif handoff["approvedEffect"] == "external_write":
        from agent_pending_publication import PUSH_CLOSEOUT_GUIDANCE

        lines.extend(PUSH_CLOSEOUT_GUIDANCE)
        lines.append("The commit continuation covers approved Git publication only. For an upload or deployment "
                     "outside this route, preserve artifacts and the worktree and return the pending step to "
                     "the HQ lead for a separate authorized release run. Never restart this checkout for upload.")
    if handoff.get("liveVerification"):
        lines.append(LiveVerification.instruction(handoff["liveVerification"]))
    lines.extend(["", prompt])
    return "\n".join(lines)


def _resolve_start_timeout(
    explicit: float | None, base_env: dict[str, str] | None,
) -> float:
    if explicit is not None:
        return max(1.0, min(float(explicit), float(_MAX_START_TIMEOUT_SECONDS)))
    raw = (base_env if base_env is not None else os.environ).get(_START_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            parsed = float(raw)
        except ValueError:
            parsed = 0.0
        if parsed >= 1.0:
            return min(parsed, float(_MAX_START_TIMEOUT_SECONDS))
    return float(DEFAULT_START_TIMEOUT_SECONDS)


def _start_bound_run(argv, resolved_work, moru_runtime, bound_session_id, hq_run_id, req_id,
                     base_env, start_timeout_seconds):
    start_timeout = _resolve_start_timeout(start_timeout_seconds, base_env)
    try:
        done = subprocess.run(
            argv, cwd=resolved_work,
            env=_clean_start_env(moru_runtime, bound_session_id, hq_run_id, req_id, base_env),
            capture_output=True, text=True, timeout=start_timeout,
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.stderr if isinstance(exc.stderr, str) and exc.stderr.strip() else exc.stdout
        detail = output.strip()[:200] if isinstance(output, str) else ""
        suffix = f": {detail}" if detail else ""
        raise StartTimeout(f"MORU_START_TIMEOUT retryable=true Moru sub-run start timed out after {start_timeout:g}s{suffix}") from exc
    if done.returncode != 0:
        raise RuntimeError(f"Moru sub-run start failed (exit {done.returncode}): {(done.stderr or done.stdout or 'unknown').strip()[:400]}")

    core_run_id, evidence_path = _parse_start_output(done.stdout)
    if not core_run_id or evidence_path is None or not evidence_path.is_file():
        raise RuntimeError("Moru sub-run start did not emit a valid bound preflight evidence path")
    resolved_evidence = evidence_path.resolve()
    if (resolved_work / ".moru" / "runs").resolve() not in resolved_evidence.parents:
        raise RuntimeError(f"preflight evidence ({resolved_evidence}) is outside work_dir ({resolved_work})")
    payload = json.loads(resolved_evidence.read_text(encoding="utf-8"))
    stamped = payload.get("runtime_session") if isinstance(payload, dict) else None
    if not isinstance(stamped, dict) or stamped.get("session_id") != bound_session_id:
        raise RuntimeError("preflight evidence session binding does not match requested session_id")
    if Path(str(payload.get("project") or "")).resolve() != resolved_work:
        raise RuntimeError("preflight evidence project does not match work_dir")

    return core_run_id, resolved_evidence


def _requested_discard(requesting_project: Path, req_id: str | None) -> list[str]:
    """The worktrees named in the lead's own request file; Moru Control does not pass this field on."""
    if not req_id or not _ID_RE.fullmatch(req_id):
        return []
    path = requesting_project / ".moru" / "hq" / "sub-requests" / f"{req_id}.json"
    if not path.exists() and not path.is_symlink():
        return []
    if path.is_symlink():
        raise ValueError("sub-request file must not be a symlink")
    request = json.loads(path.read_text(encoding="utf-8"))
    values = request.get("approvedDiscard") if isinstance(request, dict) else None
    if values is None:
        return []
    if request.get("reqId") != req_id or not isinstance(values, list) or not all(
            isinstance(value, str) for value in values):
        raise ValueError("sub-request approvedDiscard is malformed")
    return values


def _bind_discard(marker: Path, run_id: str, worktrees: dict[str, Any]) -> None:
    from agent_approved_recovery import GRANT_KEY

    binding = json.loads(marker.read_text(encoding="utf-8"))
    binding.update({"coreRunId": run_id, GRANT_KEY: worktrees})
    marker.write_text(json.dumps(binding), encoding="utf-8")


def _request_excerpt(prompt: str) -> str:
    prompt = LiveVerification.carry(prompt)
    # The extra character detects truncation, including a CRLF straddling the limit.
    request = "".join(prompt[:401].splitlines(keepends=True)[:3])
    # A truncated line must not look like a complete discard directive.
    return request[:398] + " …" if len(request) > 400 else request


def _worker_brief(prompt: str, handoff: dict[str, Any], directory: Path) -> tuple[str, dict[str, int]]:
    from agent_context_budget import BRIEF_BYTES, bounded_context_with_usage

    bounded, usage = bounded_context_with_usage(prompt, directory, BRIEF_BYTES)
    header = format_worker_prompt("", handoff)
    header_bytes = len(header.encode("utf-8"))
    return header + bounded, {key: size + header_bytes for key, size in usage.items()}


# Readonly did not recover the launcher cost. Keep its probe available for parity tests.
_NATIVE_ISOLATIONS = {"worktree"}
_GIT_READ_ENV = {
    "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS", "GIT_ASKPASS",
}


def _native_preflight(payload):
    # Only an explicit, silent pre-effect decline can transfer ownership back.
    from support.native_probe_transport import NativeProbe
    if not NativeProbe.available():
        return None
    entry = Path.home() / ".moru/bin/moru-hook"
    raw = json.dumps(payload, ensure_ascii=True).encode()
    if len(raw) > 1024 * 1024 or any(isinstance(v, str) and "\0" in v for v in payload.values()):
        return None
    try:
        done = subprocess.run([str(entry.with_name("moru-hook-native")), str(entry),
                               "--completion-probe", "hq-sub-preflight"], input=raw, capture_output=True)
    except FileNotFoundError:
        return None
    if (done.returncode, done.stdout, done.stderr) == (125, b"", b""):
        return None
    result = NativeProbe._result(done.stdout) if not done.returncode and not done.stderr else None
    if not result:
        raise RuntimeError("native sub-run preflight outcome unknown")
    if "timeout" in result:
        raise StartTimeout(result["timeout"])
    if "invalid_json" in result:
        json.loads(result["invalid_json"])  # Preserve the reference decoder diagnostic.
        raise RuntimeError("unsupported preflight evidence")
    if "error" in result:
        raise RuntimeError(result["error"])
    return result["handoff"]


def prepare_sub_run_preflight(
    *, requesting_project: Path, target_repo: Path, work_dir: Path, rules: Path, runtime: str,
    prompt: str, isolation: str = "worktree", req_id: str | None = None, hq_run_id: str | None = None,
    session_id: str | None = None, requested_effect: str | None = None, approved_effect: str | None = None,
    command: str | None = None, intent: str | None = None, target_summary: str | None = None,
    base_env: dict[str, str] | None = None, rebind_to_runtime_session: bool = False,
    allow_raw_agents: bool = False, raw_agents_ttl_seconds: int | None = None,
    start_timeout_seconds: float | None = None,
    approved_path: str | None = None, approved_discard: list[list[str]] | None = None,
) -> dict[str, Any]:
    """Start a session-bound Moru run for an HQ sub run and return worker env + prompt.

    ``rebind_to_runtime_session``: ``session_id`` is a placeholder because the runtime picks its own id at start
    (fresh Codex/Antigravity/Grok). The evidence then carries a binding marker so the worker's first hook rebinds it
    to the reported session once (agent_sub_run_rebind.py).
    """
    moru_runtime = RUNTIME_MAP.get(runtime.strip().lower())
    if not moru_runtime:
        raise ValueError(f"unsupported runtime: {runtime}")
    if not prompt or prompt.isspace():
        raise ValueError("prompt must be non-empty")
    resolved_req_project = requesting_project.expanduser().resolve()
    if (isolation in _NATIVE_ISOLATIONS and base_env is None and approved_path is None and approved_discard is None
            and not any(k.startswith("GIT_") and k not in _GIT_READ_ENV for k in os.environ)
            and (isolation != "worktree" or (work_dir.parent == target_repo / ".moru/worktrees"
                                             and work_dir.name == f"hq-{req_id}"))
            and requested_effect in (None, "read", "local_write", "git_write") and not allow_raw_agents and raw_agents_ttl_seconds is None
            and target_repo == target_repo.resolve() and work_dir == work_dir.resolve() and rules == rules.resolve()
            and requesting_project == resolved_req_project and rules == Path(__file__).resolve().parents[1]
            and (rules / "scripts/agent-hook.py").is_file() and not LiveVerification.targets(prompt)):
        timeout = _resolve_start_timeout(start_timeout_seconds, None)
        bound = session_id.strip() if session_id else str(uuid.uuid4())
        try:
            effects = _resolve_effects(isolation, requested_effect, approved_effect, command)
            discard = _requested_discard(resolved_req_project, req_id)
        except (OSError, ValueError):
            effects = None  # Preserve the original order of validation failures.
        if effects and not discard and timeout.is_integer() and _ID_RE.fullmatch(bound):
            route_cmd, req_eff, app_eff = effects
            result = _native_preflight(dict(
                python=sys.executable, rules=str(rules), project=str(resolved_req_project),
                target=str(target_repo), work=str(work_dir), runtime=moru_runtime, prompt=prompt,
                isolation=isolation, req=req_id, hq=hq_run_id, session=bound, route=route_cmd,
                requested=req_eff, approved=app_eff, rebind=bool(rebind_to_runtime_session),
                intent=_safe_intent(req_id or "sub-run", intent), timeout=int(timeout),
                summary=(target_summary or f"{target_repo.name} ({isolation})").strip()[:120]))
            if result is not None:
                return result

    resolved_target, resolved_work = _verify_target_and_workdir(target_repo, work_dir, isolation, req_id)
    resolved_rules = rules.expanduser().resolve()
    hook_script = resolved_rules / "scripts" / "agent-hook.py"
    if not hook_script.is_file():
        raise ValueError(f"agent-hook.py not found under rules root: {resolved_rules}")
    route_cmd, req_eff, app_eff = _resolve_effects(isolation, requested_effect, approved_effect, command)
    from agent_cleanup_path import validate_path
    validate_path(approved_path, app_eff, route_cmd, isolation)
    if approved_discard:
        from agent_checkout_discard import targets, bind
        if approved_path or allow_raw_agents:
            raise ValueError("discard requires a separate destructive cleanup")
        paths = targets(approved_discard, app_eff, route_cmd, isolation)
        if any(Path(path).parent != resolved_work.parent or Path(path) == resolved_work for path in paths):
            raise ValueError("discard requires sibling worktrees")
    worktrees: dict[str, Any] = {}
    if named := _requested_discard(resolved_req_project, req_id):
        from agent_approved_recovery import approved_worktrees
        if approved_path or approved_discard or allow_raw_agents:
            raise ValueError("--approved-discard needs its own cleanup run")
        worktrees = approved_worktrees(named, resolved_target, app_eff, route_cmd, isolation, resolved_work)
    if not (approved_path or approved_discard or worktrees or allow_raw_agents):
        from agent_approved_recovery import GRANT_KEY
        from agent_cleanup_followup import inherited_grant
        grant = inherited_grant(resolved_req_project, resolved_target, resolved_work, req_id,
                                app_eff, route_cmd, isolation, GRANT_KEY)
        approved_path, worktrees = grant.get("approvedPath"), grant.get(GRANT_KEY, {})
    bound_session_id = session_id.strip() if session_id else str(uuid.uuid4())
    if not _ID_RE.fullmatch(bound_session_id):
        raise ValueError("invalid session_id")

    argv = [
        sys.executable, str(hook_script), "start",
        "--project", str(resolved_work), "--rules", str(resolved_rules), "--command", route_cmd,
        "--request", _request_excerpt(prompt),
        "--intent", _safe_intent(req_id or "sub-run", intent),
        "--target-summary", (target_summary or f"{resolved_target.name} ({isolation})").strip()[:120],
        "--requested-effect", req_eff, "--runtime", moru_runtime, "--runtime-session-id", bound_session_id,
    ]
    if isolation == "readonly":
        argv.append("--read-only")
    if EFFECT_RANK[req_eff] >= EFFECT_RANK[APPROVAL_REQUIRED_FROM]:
        argv.extend(["--approved-effect", app_eff])

    core_run_id, resolved_evidence = _start_bound_run(
        argv, resolved_work, moru_runtime, bound_session_id, hq_run_id, req_id, base_env, start_timeout_seconds)
    from agent_sub_run_rebind import write_binding_marker

    marker = write_binding_marker(resolved_evidence, placeholder=bound_session_id, work_dir=resolved_work,
                                  runtime=moru_runtime, rebind=bool(rebind_to_runtime_session),
                                  approved_path=approved_path)
    if worktrees:
        _bind_discard(marker, core_run_id, worktrees)
    grant_info: dict[str, Any] | None = None
    if allow_raw_agents:
        if not hq_run_id:
            raise ValueError("allow_raw_agents requires --hq-run-id")
        from agent_raw_agents_grant import DEFAULT_TTL_SECONDS, write_raw_agents_grant

        ttl = DEFAULT_TTL_SECONDS if raw_agents_ttl_seconds is None else raw_agents_ttl_seconds
        grant_info = write_raw_agents_grant(
            requesting_project=resolved_req_project,
            hq_run_id=hq_run_id,
            core_run_id=core_run_id,
            work_dir=resolved_work,
            runtime=moru_runtime,
            session_id=bound_session_id,
            rebind=bool(rebind_to_runtime_session),
            ttl_seconds=ttl,
        )
    worker_env = {
        "MORU_SUB_RUN_EVIDENCE": str(resolved_evidence),
        "MORU_CORE_RUN_ID": core_run_id,
        "MORU_SUB_RUN_SESSION_ID": bound_session_id,
        "MORU_HQ_REQUESTING_PROJECT": str(resolved_req_project),
        "MORU_HQ_TARGET_REPO": str(resolved_target),
        "MORU_HQ_APPROVED_EFFECT": app_eff,
    }
    if hq_run_id:
        worker_env["MORU_HQ_ATTEMPT_RUN_ID"] = hq_run_id
    handoff: dict[str, Any] = {
        "rebind": bool(rebind_to_runtime_session),
        "coreRunId": core_run_id, "evidencePath": str(resolved_evidence),
        "sessionId": bound_session_id, "runtime": moru_runtime,
        "requestingProject": str(resolved_req_project), "targetRepo": str(resolved_target),
        "workDir": str(resolved_work), "route": route_cmd,
        "requestedEffect": req_eff, "approvedEffect": app_eff,
        "env": worker_env,
    }
    if approved_path:
        handoff["approvedPath"] = approved_path
    if approved_discard:
        bind(handoff, paths)
    if worktrees:
        handoff["approvedDiscardWorktrees"] = worktrees
    if grant_info:
        handoff["allowRawAgents"] = True
        handoff["rawAgentsGrantPath"] = grant_info["grantPath"]
        handoff["rawAgentsGrantTokenFile"] = grant_info["tokenPath"]
        handoff["rawAgentsGrantExpiresAt"] = grant_info["expiresAt"]
    if app_eff != "read" and (targets := LiveVerification.targets(prompt)):
        handoff["liveVerification"] = targets
    handoff["prompt"], handoff["contextUsage"] = _worker_brief(prompt, handoff, resolved_evidence.parent / "context")
    return handoff


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare session-bound Moru preflight for an HQ sub run.")
    for flag, kw in (
        ("--requesting-project", {"type": Path, "required": True}),
        ("--target", {"type": Path, "required": True}), ("--work-dir", {"type": Path, "required": True}),
        ("--rules", {"type": Path, "required": True}), ("--runtime", {"required": True, "choices": tuple(RUNTIME_MAP)}),
        ("--isolation", {"choices": ISOLATIONS, "default": "worktree"}),
        ("--req-id", {}), ("--hq-run-id", {}), ("--session-id", {}),
        ("--requested-effect", {"choices": EFFECTS}), ("--approved-effect", {"choices": EFFECTS}),
        ("--approved-path", {}),
        ("--approved-discard", {"action": "append", "nargs": 2, "metavar": ("ABS_PATH", "OWNER_RUN")}),
        ("--command", {}), ("--intent", {}), ("--target-summary", {}),
        ("--brief-file", {"required": True, "help": "brief file, or - for stdin"}),
        ("--rebind-to-runtime-session", {"action": "store_true",
                                         "help": "--session-id is a placeholder; the worker's first hook rebinds once"}),
        ("--allow-raw-agents", {"action": "store_true",
                                "help": "bind an owner-approved per-request raw-agent CLI grant to this sub run"}),
        ("--raw-agents-ttl-seconds", {"type": int,
                                      "help": "bounded TTL in seconds for --allow-raw-agents (default 14400, max 86400)"}),
    ):
        parser.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        prompt = sys.stdin.read() if args.brief_file == "-" else Path(args.brief_file).read_text(encoding="utf-8")
        result = prepare_sub_run_preflight(
            requesting_project=args.requesting_project, target_repo=args.target, work_dir=args.work_dir,
            rules=args.rules, runtime=args.runtime, prompt=prompt, isolation=args.isolation,
            req_id=args.req_id, hq_run_id=args.hq_run_id, session_id=args.session_id,
            requested_effect=args.requested_effect, approved_effect=args.approved_effect,
            approved_path=args.approved_path, approved_discard=args.approved_discard,
            command=args.command, intent=args.intent, target_summary=args.target_summary,
            rebind_to_runtime_session=args.rebind_to_runtime_session,
            allow_raw_agents=args.allow_raw_agents,
            raw_agents_ttl_seconds=args.raw_agents_ttl_seconds,
        )
    except StartTimeout as error:
        print(str(error), file=sys.stderr)
        return os.EX_TEMPFAIL
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"sub-run preflight failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
