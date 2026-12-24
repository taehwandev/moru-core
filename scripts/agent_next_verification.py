"""Read-only changed-file test target discovery and bounded verify advice.

Owner: NextVerification; allowed imports: stdlib (pathlib, shlex, typing) and local native probes;
forbidden imports: subprocess execution, lifecycle/ledger writes, test imports;
callers/tests: agent_next_action; test_agent_next_verification, test_agent_next_action;
verification: directory-relative selectors, quoting, 64-selector batching, omissions.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe

RUNNER_SELECTOR_LIMIT = 64
COMPILE_TARGET_LIMIT = 64
MAX_SELECTOR_LENGTH = 240
_PROBE_PATH_LIMIT = 512
_STATUS_BYTE_LIMIT = 65_536

_FRAMEWORK_MARKERS: tuple[tuple[str, str], ...] = (
    ("package.json", "npm test"),
    ("Cargo.toml", "cargo test"),
    ("go.mod", "go test ./..."),
    ("Package.swift", "swift test"),
    ("gradlew", "./gradlew test"),
)


def shell_quote(value: str) -> str:
    """Quote a shell argument safely using POSIX single-quoting."""
    return shlex.quote(value)


def compile_arg_quote(rel_posix: str) -> str:
    """Quote a Python file path for py_compile, shielding leading dashes."""
    safe = f"./{rel_posix}" if rel_posix.startswith("-") else rel_posix
    return shlex.quote(safe)


def _check_selector_eligibility(
    tests_dir: Path, rel_under_tests: tuple[str, ...]
) -> tuple[str | None, str | None]:
    stem = Path(rel_under_tests[-1]).stem
    parts = (*rel_under_tests[:-1], stem)
    selector = ".".join(parts)
    if len(selector) > MAX_SELECTOR_LENGTH or not all(part.isidentifier() for part in parts):
        return None, "invalid_selector_identifier"
    return _bound_test_path(tests_dir, rel_under_tests, selector)


def _bound_test_path(tests_dir: Path, rel_under_tests: tuple[str, ...], selector: str):
    if not tests_dir.is_dir():
        return None, "missing_or_deleted"
    resolved_tests = tests_dir.resolve()
    candidate = tests_dir.joinpath(*rel_under_tests)
    if not candidate.exists():
        return None, "missing_or_deleted"
    if not candidate.is_file() or not candidate.resolve().is_relative_to(resolved_tests):
        return None, "escapes_test_directory"
    for end in range(1, len(rel_under_tests)):
        prefix = tests_dir.joinpath(*rel_under_tests[:end])
        if prefix.exists() and not prefix.resolve().is_relative_to(resolved_tests):
            return None, "escapes_test_directory"
        if prefix.with_suffix(".py").exists():
            return None, "ambiguous_module_package"
    return selector, None


def discover_verification_targets(
    project: Path, paths: list[str], *, porcelain: str | None = None, active: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Map changed paths to directory-relative selectors, commands, and explicit omissions."""
    resolved = project.expanduser().resolve()
    native = _discover_native_targets(resolved, paths, porcelain, active)
    if native is not None:
        return native
    return _with_active_advice(_local_targets(resolved, paths), resolved, active, None)


def _with_active_advice(result, resolved, active, advice):
    if active is not None and result["next_verify_batch"] and not result["remaining_test_selectors"]:
        result = result.copy()
        # An old or declining launcher needs no second request: the same local
        # comparison both checks prepared advice and supplies its fallback.
        apply_active_verify_advice(
            result, project=resolved, launcher=active["launcher"], rules=active["rules"],
            evidence_path=Path(active["evidence_path"]), prepared=advice if type(advice) is dict else {},
        )
    return result


def _local_targets(resolved: Path, paths: list[str]) -> dict[str, Any]:
    tests_dir = resolved / "tests"
    compile_targets: list[str] = []
    selectors: list[str] = []
    matched_modules: list[str] = []
    omissions: list[dict[str, Any]] = []
    seen_omissions: set[tuple[str, str, str]] = set()

    def add_omission(kind: str, path: str, reason: str, **extra: Any) -> None:
        key = (kind, path, reason)
        if key not in seen_omissions:
            seen_omissions.add(key)
            omissions.append({"kind": kind, "path": path, "reason": reason, **extra})

    inferred = {}
    for rel_str in paths:
        rel = Path(rel_str)
        if rel.suffix != ".py":
            continue
        is_file = (resolved / rel).is_file()
        if is_file:
            compile_targets.append(rel.as_posix())
        if rel.parts and rel.parts[0] == "tests" and rel.name.startswith("test_") and len(rel.parts) >= 2:
            selector, reason = _check_selector_eligibility(tests_dir, rel.parts[1:])
            if selector:
                selectors.append(selector)
                matched_modules.append(f"tests.{selector}")
            else:
                add_omission("unsupported_test_file", rel.as_posix(), reason or "unsupported_test_target")
            continue
        stem = rel.stem.replace("-", "_")
        matched_for_file = False
        for cand_name in (f"test_{stem}.py", f"test_support_{stem}.py"):
            if cand_name in inferred:
                matched_for_file |= inferred[cand_name]
                continue
            inferred[cand_name] = False
            cand = tests_dir / cand_name
            if cand.exists() or cand.is_symlink():
                selector, reason = _check_selector_eligibility(tests_dir, (cand_name,))
                if selector:
                    selectors.append(selector)
                    matched_modules.append(f"tests.{selector}")
                    inferred[cand_name] = matched_for_file = True
                else:
                    add_omission("unsupported_test_file", f"tests/{cand_name}", reason or "unsupported_test_target")
        if not matched_for_file and is_file and rel.name != "__init__.py":
            add_omission("unmatched_python_file", rel.as_posix(), "no_matching_test_file")

    compile_targets = sorted(dict.fromkeys(compile_targets))
    selectors = sorted(dict.fromkeys(selectors))
    matched_modules = sorted(dict.fromkeys(matched_modules))
    next_batch = selectors[:RUNNER_SELECTOR_LIMIT]
    remaining_selectors = selectors[RUNNER_SELECTOR_LIMIT:]
    if remaining_selectors:
        add_omission(
            "batch_limit",
            "",
            f"exceeds_runner_{RUNNER_SELECTOR_LIMIT}_selector_limit",
            count=len(remaining_selectors),
        )
    compile_batch = compile_targets[:COMPILE_TARGET_LIMIT]
    if len(compile_targets) > COMPILE_TARGET_LIMIT:
        add_omission(
            "compile_limit",
            "",
            f"exceeds_compile_{COMPILE_TARGET_LIMIT}_target_limit",
            count=len(compile_targets) - COMPILE_TARGET_LIMIT,
        )

    commands = _discovery_commands(resolved, compile_batch, matched_modules)
    if selectors:
        coverage_note = (
            "Selected tests cover only matched Python test targets; "
            "they do not prove full-suite or non-Python coverage."
        )
    elif compile_targets:
        coverage_note = (
            "Changed Python files have no verified full-suite coverage; "
            "inspect unmatched files explicitly."
        )
    else:
        coverage_note = ""

    return {
        "changed_paths": paths,
        "matched_test_modules": matched_modules,
        "test_selectors": selectors,
        "next_verify_batch": next_batch,
        "remaining_test_selectors": remaining_selectors,
        "omissions": omissions,
        "coverage_note": coverage_note,
        "suggested_commands": commands,
    }


def _discovery_commands(resolved: Path, compile_batch: list[str], matched_modules: list[str]) -> list[str]:
    commands: list[str] = []
    if compile_batch:
        quoted = " ".join(compile_arg_quote(target) for target in compile_batch)
        commands.append(f"python3 -B -m py_compile {quoted}")
    if matched_modules:
        for idx in range(0, len(matched_modules), RUNNER_SELECTOR_LIMIT):
            chunk = matched_modules[idx : idx + RUNNER_SELECTOR_LIMIT]
            module_args = " ".join(shell_quote(mod) for mod in chunk)
            commands.append(f"PYTHONPATH=tests:scripts python3 -B -m unittest {module_args}")
    else:
        for marker, cmd in _FRAMEWORK_MARKERS:
            if (resolved / marker).is_file():
                commands.append(cmd)
                break

    return commands


def _discover_native_targets(
    project: Path, paths: list[str], porcelain: str | None, active: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    mixed = len(paths) > _PROBE_PATH_LIMIT
    bounded_status = porcelain and len(porcelain.encode("utf-8", "replace")) <= _STATUS_BYTE_LIMIT
    if mixed and not bounded_status:
        return None
    if any(type(path) is not str for path in paths):
        return None
    python_files = any(path.endswith(".py") for path in paths)
    if not python_files and not mixed:
        native = NativeProbe.request("--completion-probe", "next-verification-advice", {
            "kind": "framework_fallback", "project": str(project), "paths": paths,
        })
        return _validate_discovery_reply(native, paths, project)
    if not all(
        0 < len(path) <= 4096 and all(part not in ("", ".", "..") for part in path.split("/"))
        for path in paths
    ):
        return None
    # Bind the returned inventory to this same status read, including rename
    # destinations. Never run Git again when an older launcher declines.
    if not python_files:
        # A status-derived inventory is sorted and unique. An explicit
        # path list has no snapshot to prove that discovery can be skipped.
        if any(paths[i - 1] >= paths[i] for i in range(1, len(paths))):
            return None
        native = NativeProbe.request("--completion-probe", "next-verification-targets", {
            "project": str(project), "framework_status": porcelain,
        })
        result = _validate_discovery_reply(native, paths, project)
        if result is not None and not result["omissions"] and not result["coverage_note"]:
            return result
        return None
    if mixed:
        # Rust must rederive this exact subset from the same status and
        # return the full inventory. Never trim the validation input.
        targets = [path for path in paths if path.endswith(".py")]
        if len(targets) > _PROBE_PATH_LIMIT:
            return None
        source = {"mixed_status": {"porcelain": porcelain, "python_paths": targets}}
    else:
        source = {"porcelain": porcelain} if bounded_status else {"paths": paths}
    if active is not None:
        source["active"] = {key: active[key] for key in ("launcher", "rules", "evidence_path")}
    native = NativeProbe.request("--completion-probe", "next-verification-targets", {"project": str(project), **source})
    advice = None
    if active is not None and type(native) is dict and "advice" in native:
        native = native.copy()
        advice = native.pop("advice")
    result = _validate_discovery_reply(native, paths, project)
    return _with_active_advice(result, project, active, advice) if result is not None else None


def _validate_discovery_reply(native: Any, paths: list[str], project: Path) -> dict[str, Any] | None:
    string_lists = (
        "matched_test_modules", "test_selectors", "next_verify_batch",
        "remaining_test_selectors", "suggested_commands",
    )
    if (type(native) is not dict
            or native.keys() != {*string_lists, "changed_paths", "coverage_note", "omissions"}
            or native["changed_paths"] != paths or type(native["coverage_note"]) is not str
            or any(type(native[key]) is not list or any(type(item) is not str for item in native[key])
                   for key in string_lists)
            or type(native["omissions"]) is not list
            or any(type(item) is not dict for item in native["omissions"])):
        return None
    selectors = native["test_selectors"]
    if (native["next_verify_batch"] != selectors[:RUNNER_SELECTOR_LIMIT]
            or native["remaining_test_selectors"] != selectors[RUNNER_SELECTOR_LIMIT:]
            or native["matched_test_modules"] != [f"tests.{selector}" for selector in selectors]):
        return None
    if selectors != sorted(set(selectors)):
        return None
    files = {Path(path) for path in paths if Path(path).suffix == ".py"}
    candidates = set()
    for rel in files:
        if rel.parts[0] == "tests" and rel.name.startswith("test_"):
            candidates.add(rel.parts[1:])
        else:
            stem = rel.stem.replace("-", "_")
            candidates.update([(f"test_{stem}.py",), (f"test_support_{stem}.py",)])
    for selector in selectors:
        parts = selector.split(".")
        target = (*parts[:-1], parts[-1] + ".py")
        if (len(selector) > MAX_SELECTOR_LENGTH or not all(part.isidentifier() for part in parts)
                or target not in candidates
                or _bound_test_path(project / "tests", target, selector)[0] != selector):
            return None
        candidates.remove(target)
    # A missing eligible selector could replace targeted tests with a framework command.
    for target in candidates:
        if (project / "tests").joinpath(*target).is_file() and _check_selector_eligibility(
                project / "tests", target)[0]:
            return None
    compile_batch = sorted(rel.as_posix() for rel in files if (project / rel).is_file())[:COMPILE_TARGET_LIMIT]
    if native["suggested_commands"] != _discovery_commands(project, compile_batch, native["matched_test_modules"]):
        return None
    return native


def build_verify_command(
    launcher: str,
    project: Path,
    rules: Path | str,
    evidence_path: Path,
    selectors: list[str],
    *,
    test_directory: str | None = None,
) -> str:
    """Build a shell-quoted `moru-hook verify` command for up to 64 selectors."""
    return _verify_advice(launcher, project, rules, evidence_path, selectors, test_directory)[0]


def _verify_advice(launcher, project, rules, evidence_path, selectors, test_directory=None, *, pending=None):
    reply = None
    if (NativeProbe.available() and type(launcher) is str
            and (test_directory is None or type(test_directory) is str)
            and isinstance(selectors, list) and all(type(s) is str for s in selectors)):
        reply = NativeProbe.request("--completion-probe", "next-verification-advice", {
            "kind": "build_verify_command",
            "launcher": launcher,
            "project": str(project),
            "rules": str(rules),
            "evidence_path": str(evidence_path),
            "selectors": selectors,
            "test_directory": test_directory,
            **({"pending": pending} if pending is not None else {}),
        })
    command = _quoted_verify_command(launcher, project, rules, evidence_path, selectors, test_directory)
    if pending is None:
        if type(reply) is dict and reply == {"command": command}:
            return reply["command"], None
        return command, None
    remaining = pending["remaining"]
    if remaining is not None:
        open_gates = set(remaining) | {"tests"}
        remaining = [gate for gate in pending["route"] if gate in open_gates]
    expected = {"remaining_gates": remaining, "ledger_complete": False, "pending_test_targets": pending["count"]}
    if type(reply) is dict and reply.get("command") == command:
        update = reply.get("progress")
        if (type(update) is dict and update == expected and update["ledger_complete"] is False
                and type(update["pending_test_targets"]) is int):
            return command, update
    return command, expected


def _quoted_verify_command(launcher, project, rules, evidence_path, selectors, test_directory=None):
    parts = [
        shell_quote(launcher),
        "verify",
        "--project",
        shell_quote(str(project)),
        "--rules",
        shell_quote(str(rules)),
        "--evidence",
        shell_quote(str(evidence_path)),
    ]
    if test_directory is not None:
        parts.extend(["--test-directory", shell_quote(test_directory)])
    for selector in selectors[:RUNNER_SELECTOR_LIMIT]:
        parts.extend(["--test-selector", shell_quote(selector)])
    return " ".join(parts)


def reconcile_verify_batches(verification, *, project, rules, evidence_path, launcher=None):
    """Advance large selections from actual current-run execution observations."""
    selectors = verification.get('test_selectors') or []
    if len(selectors) <= RUNNER_SELECTOR_LIMIT:
        return False
    from agent_verification_receipts import ExecutionReceipts, covered_execution_plan
    reader = ExecutionReceipts(project, rules)
    tests_dir = str(Path(project).resolve() / 'tests')
    # Pairing drops starts only when a terminal row in the same directory exists.
    if not any(fact is not None and fact['test_directory'] == tests_dir
               for fact in reader.history(evidence_path, live=False, admitted_newest=True)):
        return False  # Existing manually recorded checks retain their own scope.
    commands = verification['suggested_commands']
    context = None if launcher is None else {
        "launcher": launcher, "project": str(project), "rules": str(rules), "evidence_path": str(evidence_path),
    }
    batch = {"commands": commands, **({"advice": context} if context is not None else {})}
    covered, prepared = covered_execution_plan(
        reader.history(evidence_path, admitted_newest=True), selectors, tests_dir, batch, admitted_newest=True,
    )
    plan = _pending_batches(selectors, covered, commands, context, prepared)
    if plan is None:
        pending = [selector for selector in selectors if selector not in covered]
        remaining = pending[RUNNER_SELECTOR_LIMIT:]
        plan = {
            "next": pending[:RUNNER_SELECTOR_LIMIT], "remaining": remaining, "complete": not pending,
            "limit": {"kind": "batch_limit", "path": "", "reason": "exceeds_runner_64_selector_limit",
                      "count": len(remaining)} if remaining else None,
            "commands": [cmd for cmd in commands
                         if not cmd.startswith("PYTHONPATH=tests:scripts python3 -B -m unittest ")],
        }
    verification['verified_test_selectors'] = sorted(covered)
    verification['next_verify_batch'] = plan['next']
    verification['remaining_test_selectors'] = plan['remaining']
    verification['observed_selection_complete'] = plan['complete']
    verification['omissions'] = [item for item in verification['omissions'] if item['kind'] != 'batch_limit']
    if plan['limit']:
        verification['omissions'].append(plan['limit'])
    verification['suggested_commands'] = plan['commands']
    if context is not None:
        verification.pop("verify_command", None)
        verification.pop("batch_status", None)
        if plan["next"]:
            apply_active_verify_advice(verification, **context, prepared=plan.get("advice"))
    return True


def _pending_batches(selectors, covered, commands, context, prepared):
    if (type(selectors) is not list or type(commands) is not list
            or not all(type(item) is str for item in selectors + commands)):
        return None
    result = prepared if prepared is not None else NativeProbe.request("--completion-probe", "active-verify-batch", {
        "selectors": selectors, "covered": list(covered), "commands": commands,
        **({"advice": context} if context is not None else {}),
    })
    if type(result) is not dict or set(result) - ({"advice"} if context else set()) != {"next", "remaining", "complete", "commands", "limit"}:
        return None
    pending = [item for item in selectors if item not in covered]
    remaining = pending[RUNNER_SELECTOR_LIMIT:]
    if (result["next"] != pending[:RUNNER_SELECTOR_LIMIT] or result["remaining"] != remaining
            or result["complete"] is not (not pending)
            or result["commands"] != [cmd for cmd in commands
                                      if not cmd.startswith("PYTHONPATH=tests:scripts python3 -B -m unittest ")]):
        return None
    limit = result["limit"]
    if remaining:
        if (type(limit) is not dict or type(limit.get("count")) is not int
                or limit != {"kind": "batch_limit", "path": "",
                             "reason": "exceeds_runner_64_selector_limit", "count": len(remaining)}):
            return None
    elif limit is not None:
        return None
    return result


def apply_active_verify_advice(
    verification: dict[str, Any],
    *,
    launcher: str,
    project: Path,
    rules: Path | str,
    evidence_path: Path,
    prepared=None,
) -> str | None:
    """Connect active tests-gate advice to `verify --test-selector` when eligible."""
    next_batch = list(verification.get("next_verify_batch") or [])
    if not next_batch:
        return None
    remaining = list(verification.get("remaining_test_selectors") or [])
    suggested = list(verification.get("suggested_commands") or [])
    total = len(verification.get("test_selectors") or [])
    reply = prepared
    if (reply is None and NativeProbe.available() and type(launcher) is str
            and all(type(s) is str for s in next_batch)
            and all(type(s) is str for s in remaining)
            and all(type(c) is str for c in suggested)):
        reply = NativeProbe.request("--completion-probe", "next-verification-advice", {
            "kind": "apply_active_verify_advice",
            "launcher": launcher,
            "project": str(project),
            "rules": str(rules),
            "evidence_path": str(evidence_path),
            "next_verify_batch": next_batch,
            "remaining_test_selectors": remaining,
            "test_selectors_count": total,
            "suggested_commands": suggested,
        })
    verify_cmd = _quoted_verify_command(launcher, project, rules, evidence_path, next_batch)
    commands = [
        cmd
        for cmd in suggested
        if not cmd.startswith("PYTHONPATH=tests:scripts python3 -B -m unittest ")
    ]
    commands.append(verify_cmd)
    status = None
    if remaining:
        status = (
            f"bounded batch 1 ({len(next_batch)} of {total} selectors); "
            f"{len(remaining)} remaining selectors must also be verified before the tests gate is complete"
        )
    expected = {"suggested_commands": commands, "verify_command": verify_cmd, "batch_status": status}
    advice = reply if type(reply) is dict and reply == expected else expected
    verification.update({key: value for key, value in advice.items() if value is not None})
    return advice["verify_command"]
