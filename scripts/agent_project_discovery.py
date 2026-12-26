"""Project discovery orchestration for user-level Moru Core bridges."""

from __future__ import annotations

from pathlib import Path
from shlex import quote
from typing import Sequence

from agent_project_search import (
    build_and_add_candidate,
    default_search_roots,
    env_search_roots,
    explicit_request_paths,
    find_project_root,
    load_registry,
    registry_project_path,
    registry_search_roots,
    request_has_explicit_project_slug,
    request_name_matches,
    safe_resolve,
    scan_project_records,
    usable_directory,
)
from agent_project_types import (
    DiscoveryResult,
    ProjectCandidate,
    format_discovery_text,
    format_entry_text,
)
from agent_workspace_scope import (
    add_workspace_group_candidates,
    resolve_entry_target_scope,
    workspace_scope_manifest,
)
from support.native_probe_transport import NativeProbe
from support.project_discovery_native import native_discovery
from workflow_common import ROOT, unique


def discover_projects(
    request: str,
    cwd: Path,
    *,
    search_roots: Sequence[Path] = (),
    registry_path: Path | None = None,
    max_depth: int = 2,
    include_default_search_roots: bool = False,
) -> DiscoveryResult:
    """Find the target project for a runtime bridge without editing anything."""
    cwd = safe_resolve(cwd.expanduser())
    registry = load_registry(registry_path)
    result, _ = _discover_projects(request, cwd, registry, search_roots=search_roots,
                                   max_depth=max_depth,
                                   include_default_search_roots=include_default_search_roots)
    return result


def _source_plan(*, has_cwd: bool, explicit_slug: bool, cwd_matches: bool) -> dict:
    admit = has_cwd and (not explicit_slug or cwd_matches)
    expected = {
        "request_path": [130, "explicit path in request"],
        "registry": [120, "registry alias or project name matched request"],
        "cwd": [65, "current working directory is inside a project"] if admit else None,
        "marker": [35, "project marker found under configured search root"],
        "name": [100, "project name matched request under configured search root"],
    }
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "agent-entry-source-plan", {
            "has_cwd": has_cwd, "explicit_slug": explicit_slug, "cwd_matches": cwd_matches,
        })
        if (type(reply) is dict and reply == expected
                and all(row is None or type(row[0]) is int for row in reply.values())):
            return reply
    return expected


def _discover_projects(
    request: str, cwd: Path, registry: dict[str, object], *,
    search_roots: Sequence[Path], max_depth: int, include_default_search_roots: bool,
    entry_runtime: str | None = None,
) -> tuple[DiscoveryResult, dict[str, object] | None]:
    """Use this invocation's normalized cwd and registry snapshot only."""
    native = native_discovery(request, cwd, search_roots=search_roots,
                              registry_snapshot=registry, max_depth=max_depth,
                              include_default_search_roots=include_default_search_roots,
                              entry_runtime=entry_runtime)
    if native is not None:
        return (native, None) if entry_runtime is None else native
    candidates: dict[Path, ProjectCandidate] = {}
    request_lc = request.lower()
    cwd_root = find_project_root(cwd)
    slug = request_has_explicit_project_slug(request_lc)
    plan = _source_plan(has_cwd=bool(cwd_root), explicit_slug=slug,
                        cwd_matches=bool(cwd_root and slug and request_name_matches(cwd_root.name, request_lc)))

    for path in explicit_request_paths(request, cwd):
        root = find_project_root(path) or usable_directory(path)
        if root:
            build_and_add_candidate(candidates, root, *plan["request_path"], "request_path")

    for entry in registry.get("projects", []):
        path = registry_project_path(entry)
        if not path or not path.exists():
            continue
        root = find_project_root(path) or usable_directory(path)
        if not root or not isinstance(entry, dict):
            continue
        aliases = [alias for alias in entry.get("aliases", []) if isinstance(alias, str)]
        matched_aliases = any(
            request_name_matches(alias, request_lc, allow_generic=alias.strip().lower() == request_lc.strip())
            for alias in aliases
        )
        if matched_aliases or request_name_matches(root.name, request_lc):
            build_and_add_candidate(candidates, root, *plan["registry"], "registry", aliases=aliases)

    if cwd_root and plan["cwd"] is not None:
        build_and_add_candidate(candidates, cwd_root, *plan["cwd"], "cwd")

    add_workspace_group_candidates(candidates, registry, request_lc)

    scan_roots = _scan_roots(registry, search_roots, include_default_search_roots)
    for scan_root in scan_roots:
        if not scan_root.exists() or not scan_root.is_dir():
            continue
        for root, facts in scan_project_records(scan_root, max_depth=max(0, max_depth)):
            source = "name" if request_name_matches(root.name, request_lc) else "marker"
            build_and_add_candidate(candidates, root, *plan[source], "search_root", facts=facts)

    return _rank_candidates(candidates, request_lc), None


def build_entry_manifest(
    request: str,
    cwd: Path,
    *,
    runtime: str,
    command: str = "task",
    search_roots: Sequence[Path] = (),
    registry_path: Path | None = None,
    max_depth: int = 2,
    include_default_search_roots: bool = False,
) -> dict[str, object]:
    registry = load_registry(registry_path)
    resolved_cwd = safe_resolve(cwd.expanduser())
    result, projection = _discover_projects(
        request,
        resolved_cwd,
        registry,
        search_roots=search_roots,
        max_depth=max_depth,
        include_default_search_roots=include_default_search_roots,
        entry_runtime=runtime,
    )
    # Task guidance follows the request, not the project: a new or empty
    # workspace has no discoverable project yet but still needs its domain cards.
    from workflow_route import resolve_docs

    routed = resolve_docs(command, None, [], request_text=request, request_classified=True, advisory=True)
    workspace_scope = (
        resolve_entry_target_scope(registry, request.lower(), result.selected)
        if result.selected
        else (resolve_entry_target_scope(registry, request.lower(), None) if result.status == "ambiguous" else None)
    )
    discovery_dict = result.to_dict()
    launcher_path = str(Path.home() / ".moru" / "bin" / "moru-hook")
    expected = _build_entry_manifest_local(
        discovery_dict, result.selected, resolved_cwd, runtime=runtime, command=command,
        routed=routed, workspace_scope=workspace_scope, projection=projection, launcher_path=launcher_path,
    )
    expected_code = {"selected": 0, "ambiguous": 2}.get(result.status, 3)
    native = NativeProbe.request("--completion-probe", "agent-entry-manifest-assemble", {
        "discovery": discovery_dict, "runtime": runtime, "cwd": str(resolved_cwd), "command": command,
        "moru_root": str(ROOT), "launcher_path": launcher_path,
        "routed": {"required_docs": routed["required_docs"], "missing": routed["missing"]},
        "workspace_scope": workspace_scope,
        "precomputed_moru": projection["moru"] if projection is not None else None,
        "precomputed_launch": projection["runtime_launch"] if projection is not None else None,
    })
    if (isinstance(native, dict) and set(native) == {"manifest", "exit_code"}
            and type(native["exit_code"]) is int and native["exit_code"] == expected_code
            and native["manifest"] == expected):
        return native["manifest"]
    return expected


def _build_entry_manifest_local(
    discovery_dict: dict[str, object], selected: ProjectCandidate | None, resolved_cwd: Path, *,
    runtime: str, command: str, routed: dict[str, object], workspace_scope: dict[str, object] | None,
    projection: dict[str, object] | None, launcher_path: str,
) -> dict[str, object]:
    manifest: dict[str, object] = {
        **discovery_dict, "runtime": runtime, "cwd": str(resolved_cwd),
        "moru": projection["moru"] if projection is not None else {
            "root": str(ROOT), "agent_instructions": str(ROOT / "AGENTS.md"),
            "index": str(ROOT / "index.md"), "workflow": str(ROOT / "scripts" / "workflow.py"),
            "preflight": str(ROOT / "scripts" / "agent-preflight.py"),
            "finish_check": str(ROOT / "scripts" / "agent-finish-check.py"),
        },
        "next_steps": [],
        "guidance": {"advisory": True, "required_docs": routed["required_docs"],
                     "missing": routed["missing"], "authority": "navigation_only"},
    }
    if selected:
        if workspace_scope:
            manifest["workspace_scope"] = workspace_scope
        manifest["runtime_launch"] = (
            projection["runtime_launch"] if projection is not None
            else _runtime_launch_local(selected, runtime)
        )
        manifest["next_steps"] = [
            "Open the selected project's runtime instruction files before project work.",
            "Treat the selected project as primary; stop for a workspace scope checkpoint before writing to a secondary repo.",
            "When starting a new runtime session, use the launch guidance so the selected project is the primary workspace.",
            "Run Moru Core workflow routing with the current request before editing.",
            "Run preflight before edits and finish check before final report, commit, release, or handoff.",
        ]
        manifest["workflow_command"] = f"python3 {ROOT / 'scripts' / 'workflow.py'} route {command} --request \"<USER_REQUEST>\""
    elif discovery_dict["status"] == "ambiguous":
        if workspace_scope:
            manifest["workspace_scope"] = workspace_scope
        manifest["next_steps"] = [
            "Ask the user to choose one candidate before reading project docs or editing.",
            "If this is a workspace group request, choose the primary repo or declare a multi-session plan before edits.",
            "Optionally add a stable alias to ~/.moru/projects.json.",
        ]
    else:
        manifest["next_steps"] = [
            "A request that creates a new project in the current or a named empty directory needs no discovered target; read the guidance above before implementing.",
            f"Then start tracked work: {launcher_path} start --project <ABS_DIR> --rules {ROOT} "
            "--command build --request \"<REQUEST>\" --intent <SAFE_SLUG> --target-summary \"<SUMMARY>\" "
            "(build creates or changes code; feature, bugfix, refactor, review, docs and test also exist).",
            "Otherwise ask the user for the target project path before project work.",
            "Optionally register known projects in ~/.moru/projects.json.",
        ]
    return manifest


def _runtime_launch_local(selected: ProjectCandidate, runtime: str) -> dict[str, object]:
    project = selected.path
    guidance: dict[str, object] = {
        "primary_workspace": str(project), "moru_root": str(ROOT),
        "policy": (
            "Start the runtime with the selected target project as the primary workspace. "
            "Add Moru Core as an extra workspace only when the task may read, run, or edit shared Moru Core files."
        ),
        "notes": [
            "Repo instruction files choose behavior; runtime launch options choose filesystem scope.",
            "Prefer the selected project as the primary workspace instead of a broad parent folder.",
            "Do not use unrestricted filesystem modes as the default fix for missing workspace roots.",
        ],
    }
    if runtime == "codex":
        commands = [{"label": "target project only", "command": f"cd {quote(str(project))} && moru codex"}]
        if project != ROOT:
            commands.append({"label": "target project plus Moru Core",
                             "command": f"cd {quote(str(project))} && moru codex -- --add-dir {quote(str(ROOT))}"})
        guidance["commands"] = commands
        guidance["notes"] = [
            *guidance["notes"],
            "For Codex, pass --add-dir after `--` only for additional directories that must be in the session workspace.",
            "If using moru codex --harness -- exec outside a git repo, add --skip-git-repo-check only after confirming that directory is an intentional workspace router.",
        ]
        if project == ROOT:
            guidance["notes"].append("The selected project is Moru Core itself, so an extra --add-dir for the same root is unnecessary.")
    else:
        guidance["notes"] = [
            *guidance["notes"],
            "For non-Codex runtimes, use the runtime's equivalent workspace or project-root launch option when available.",
        ]
    return guidance


def _runtime_launch_guidance(selected: ProjectCandidate, runtime: str) -> dict[str, object]:
    guidance = _runtime_launch_local(selected, runtime)
    native = NativeProbe.request("--completion-probe", "agent-entry-runtime-launch", {
        "project_path": str(selected.path), "moru_root": str(ROOT), "runtime": runtime,
    })
    if isinstance(native, dict) and set(native) == {"runtime_launch"} and native["runtime_launch"] == guidance:
        return native["runtime_launch"]
    return guidance


def _scan_roots(
    registry: dict[str, object],
    search_roots: Sequence[Path],
    include_default_search_roots: bool,
) -> list[Path]:
    reg_roots = registry_search_roots(registry)
    e_roots = env_search_roots()
    defaults = default_search_roots() if include_default_search_roots else []
    ordered = unique([*reg_roots, *e_roots, *search_roots, *defaults])
    expected_strs = [str(item) for item in ordered]
    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "agent-entry-discovery-policy", {
            "mode": "plan_scan_roots",
            "registry_roots": [str(item) for item in reg_roots],
            "env_roots": [str(item) for item in e_roots],
            "explicit_roots": [str(item) for item in search_roots],
            "default_roots": [str(item) for item in defaults],
            "include_defaults": bool(include_default_search_roots),
        })
        if isinstance(reply, dict) and set(reply) == {"scan_roots"} and reply["scan_roots"] == expected_strs:
            return [Path(item) for item in reply["scan_roots"]]
    return ordered


def _rank_candidates(candidates: dict[Path, ProjectCandidate], request_lc: str) -> DiscoveryResult:
    serialized = [candidate.to_dict() for candidate in candidates.values()]
    reply = NativeProbe.request("--completion-probe", "project-discover-rank-candidates", {
        "candidates": serialized, "request_lc": request_lc,
    })
    if (
        isinstance(reply, dict) and set(reply) == {"status", "selected_project", "candidates"}
        and reply["status"] in {"selected", "ambiguous", "not_found"}
        and isinstance(reply["candidates"], list) and len(reply["candidates"]) == len(serialized)
    ):
        raw_ranked = reply["candidates"]
        if (
            all(
                isinstance(item, dict)
                and set(item) == {"path", "confidence", "reasons", "instruction_files", "markers", "sources", "aliases"}
                and type(item["path"]) is str and type(item["confidence"]) is int
                for item in raw_ranked
            )
            and {item["path"] for item in raw_ranked} == {item["path"] for item in serialized}
            and raw_ranked == sorted(raw_ranked, key=lambda item: (-item["confidence"], item["path"]))
        ):
            expected_status = (
                "not_found" if not raw_ranked
                else "selected" if (len(raw_ranked) == 1 or raw_ranked[0]["confidence"] - raw_ranked[1]["confidence"] >= 20)
                else "ambiguous"
            )
            if reply["status"] == expected_status and (
                (expected_status == "selected" and reply["selected_project"] == raw_ranked[0])
                or (expected_status != "selected" and reply["selected_project"] is None)
            ):
                ranked_objs = [
                    ProjectCandidate(
                        path=Path(item["path"]), confidence=item["confidence"],
                        reasons=list(item["reasons"]), instruction_files=list(item["instruction_files"]),
                        markers=list(item["markers"]), sources=list(item["sources"]), aliases=list(item["aliases"]),
                    )
                    for item in raw_ranked
                ]
                return DiscoveryResult(
                    status=expected_status,
                    selected=ranked_objs[0] if expected_status == "selected" else None,
                    candidates=ranked_objs,
                )
    ranked = sorted(
        (_rescore_for_request(candidate, request_lc) for candidate in candidates.values()),
        key=lambda candidate: (-candidate.confidence, str(candidate.path)),
    )
    if not ranked:
        return DiscoveryResult(status="not_found", candidates=[])
    if len(ranked) == 1 or ranked[0].confidence - ranked[1].confidence >= 20:
        return DiscoveryResult(status="selected", selected=ranked[0], candidates=ranked)
    return DiscoveryResult(status="ambiguous", candidates=ranked)


def _rescore_for_request(candidate: ProjectCandidate, request_lc: str) -> ProjectCandidate:
    if request_name_matches(candidate.path.name, request_lc) or any(
        request_name_matches(alias, request_lc, allow_generic=True)
        for alias in candidate.aliases
    ):
        candidate.confidence += 12
        candidate.reasons = unique([*candidate.reasons, "candidate name appeared in request"])
    return candidate
