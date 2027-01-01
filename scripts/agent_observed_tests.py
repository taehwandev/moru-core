"""Observed shell test-execution tracking and finish-gate enforcement.

Owner: runtime-observed test verification for the `tests` gate.
Allowed imports: stdlib, agent_execution_capsule_state.atomic_write_json, agent_state_lock,
agent_finish_gate_doc_test_validators and guarded local native probes.
Forbidden imports: shell execution of user tests, network access, or mutation
of project source files.
Callers/tests: claude_continuation_hook.post_mutation, agent-finish-check,
tests/test_agent_observed_tests.py.

Runtime coverage: shell PostToolUse/PostToolUseFailure observation covers
Claude Code. agent_shell_run observes direct child exits. `moru-hook verify`
covers execution-attested unittest across runtimes. Codex and AGY do not currently expose a shell PostToolUse hook.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json
from agent_state_lock import state_lock
from support.native_probe_transport import NativeProbe


OBSERVED_TESTS_FILENAME = "observed-tests.json"
OBSERVED_TESTS_SCHEMA_VERSION = 2
MAX_OBSERVED_ENTRIES = 32
TEST_GATE = "tests"

_DIRECT_RUNNERS = frozenset({
    "pytest", "py.test", "vitest", "jest", "mocha", "ava", "tap", "rspec",
    "phpunit", "xcodebuild", "mypy", "flake8", "eslint", "tsc", "detekt", "ktlint",
})
_SUBCOMMAND_RUNNERS: dict[str, frozenset[str]] = {
    "moru-hook": frozenset({"verify"}),
    "ruff": frozenset({"check"}),
    "swift": frozenset({"test", "build"}),
    "cargo": frozenset({"test", "check", "clippy"}),
    "go": frozenset({"test", "vet"}),
    "npx": frozenset({"vitest", "jest", "tsc", "eslint", "playwright"}),
    "make": frozenset({"test", "check", "lint"}),
}
_PKG_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_WRAPPER_PREFIXES = frozenset({"env", "time", "command", "exec"})
_PYTHON_MOD_RUNNERS = frozenset({"unittest", "pytest", "mypy", "flake8"})
_NON_EXECUTING_FLAGS = frozenset({
    "--version", "-V", "--help", "-h", "--collect-only", "--co", "--list-tests", "--dry-run",
})
_NPM_SCRIPT_RE = re.compile(r"^(?:test|lint|build|typecheck|check)[\w:-]*$", re.IGNORECASE)
_GRADLE_TASK_RE = re.compile(r"(?:test|check|compile|assemble|lint)", re.IGNORECASE)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_EXIT_CODE_ERR_RE = re.compile(r"exit\s+code\s+(\d+)", re.IGNORECASE)
# Before 3.12, unittest exits 0 after running nothing; only its summary says so.
_UNITTEST_SUMMARY_RE = re.compile(r"^Ran (\d+) tests? in \d+(?:\.\d+)?s\r?$", re.MULTILINE)
_SKIP_PHRASES = ("skipped", "not run", "unable", "cannot run")
_EXPLAINED_SKIP_PHRASES = (
    "because", "reason", "not applicable", "docs-only", "no useful test",
    "by design", "environment-gated", "environment gated", "intentional",
    "설계", "의도", "환경",
)


def observed_tests_path(evidence_path: Path) -> Path:
    return evidence_path.parent / OBSERVED_TESTS_FILENAME


def _split_shell_segments(command: str) -> list[tuple[list[str], str]] | None:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
        lexer.whitespace = " \t\r"
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[tuple[list[str], str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok in {"&&", "||", ";", "|", "&", "\n"}:
            if tok == "&" and current and current[-1].endswith(">"):
                current.append(tok)
                continue
            segments.append((current, ";" if tok == "\n" else tok))
            current = []
        else:
            current.append(tok)
    if current:
        segments.append((current, ""))
    return segments


def _enables_pipefail(tokens: list[str]) -> bool:
    if not tokens or tokens[0] != "set":
        return False
    return any(
        tok == "pipefail" and tokens[idx - 1].startswith("-") and "o" in tokens[idx - 1]
        for idx, tok in enumerate(tokens[1:], start=1)
    )


def _strip_wrappers(tokens: list[str]) -> list[str]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok) or tok in _WRAPPER_PREFIXES:
            idx += 1
        elif tok == "timeout" and idx + 1 < len(tokens):
            idx += 2
        elif tok in {"uv", "poetry", "pipenv"} and idx + 1 < len(tokens) and tokens[idx + 1] == "run":
            idx += 2
        else:
            break
    return tokens[idx:]


def _python_args(args: list[str]) -> list[str]:
    while args and args[0] in {"-B", "-I", "-E", "-s", "-u", "-O"}:
        args = args[1:]
    return args


def _segment_is_test_command(tokens: list[str]) -> bool:
    if not tokens or tokens[0] == "!":
        return False
    core = _strip_wrappers(tokens)
    if not core:
        return False
    exe, args = os.path.basename(core[0]).lower(), core[1:]
    if any(a in _NON_EXECUTING_FLAGS for a in args):
        return False
    if exe == "swift" and any(a in {"list", "--list-tests", "-l", "--show-codecov-path"} for a in args):
        return False
    if exe in _DIRECT_RUNNERS:
        return True
    if exe in _SUBCOMMAND_RUNNERS:
        return bool(args) and args[0].lower() in _SUBCOMMAND_RUNNERS[exe]
    if exe.startswith("python"):
        if not re.fullmatch(r"python(?:[0-9]+(?:[.][0-9]+)?)?", exe):
            return False
        # A script or -c body can receive arbitrary test-looking arguments.
        args = _python_args(args)
        if not args:
            return False
        if args[0] == "-m" and len(args) >= 2:
            return args[1] in _PYTHON_MOD_RUNNERS or (args[1] == "ruff" and args[2:3] == ["check"])
        return os.path.basename(args[0]) == "workflow.py" and args[1:2] == ["validate"]

    if exe in _PKG_MANAGERS:
        return bool(args) and (
            args[0].lower() == "test"
            or (args[0].lower() == "run" and len(args) > 1 and bool(_NPM_SCRIPT_RE.match(args[1])))
        )
    if exe == "gradlew":
        return any(_GRADLE_TASK_RE.search(a) for a in args)
    if exe == "node":
        return "--test" in args
    if exe == "git":
        return len(args) >= 2 and args[0] == "diff" and "--check" in args[1:]
    return False


def is_direct_test_argv(argv: list[str]) -> bool:
    """A runner invoked directly, without inferring execution from argument text."""
    if not argv or os.path.basename(argv[0]) in _WRAPPER_PREFIXES or _ENV_ASSIGN_RE.match(argv[0]):
        return False
    return _segment_is_test_command(argv)


def is_test_or_check_command(command: str) -> bool:
    """True only when a shell command runs a test/check without masking its exit."""
    segments = _split_shell_segments(command.strip()) if command.strip() else None
    if not segments:
        return False
    # A successful shell result can come from the left side without running
    # the test at all (for example, `true || pytest`).
    if any(operator == "||" for _, operator in segments):
        return False
    if len(segments) <= 128 and NativeProbe.available():
        facts = [
            {"test": _segment_is_test_command(tokens), "pipefail": _enables_pipefail(tokens),
             "nonempty": bool(tokens), "operator": operator}
            for tokens, operator in segments
        ]
        native = NativeProbe.request("--completion-probe", "observed-test-shell-chain", {"segments": facts})
        if native is not None and set(native) == {"eligible"} and type(native["eligible"]) is bool:
            return native["eligible"]
    pipefail = False
    saw_test = False
    for idx, (tokens, op) in enumerate(segments):
        if _enables_pipefail(tokens):
            pipefail = True
        if not _segment_is_test_command(tokens):
            continue
        has_following = any(seg_tokens for seg_tokens, _ in segments[idx + 1:])
        if op in {"||", "&"} or (op == ";" and has_following) or (op == "|" and not pipefail):
            return False
        saw_test = True
    return saw_test


def is_unittest_only_command(command: str) -> bool:
    """True when every test/check segment of the command is `python -m unittest`."""
    checks = [
        _strip_wrappers(tokens) for tokens, _ in _split_shell_segments(command.strip()) or []
        if _segment_is_test_command(tokens)
    ]
    return bool(checks) and all(
        os.path.basename(core[0]).lower().startswith("python") and _python_args(core[1:])[:2] == ["-m", "unittest"]
        for core in checks
    )


def _is_empty_unittest_run(command: str, exit_code: int, output: str) -> bool:
    """A successful exit that executed nothing is not a test execution. Output is never stored."""
    counts = _UNITTEST_SUMMARY_RE.findall(output) if exit_code == 0 else []
    return bool(counts) and not any(int(count) for count in counts) and is_unittest_only_command(command)


def worktree_fingerprint(project: Path) -> str:
    """Deterministic digest of tracked/untracked project files; empty string on failure."""
    digest = hashlib.sha256()
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(project), capture_output=True, text=True, timeout=5, check=False
        )
        status = subprocess.run(
            ["git", "-c", "core.quotePath=false", "status", "--porcelain=v1", "-z", "-uall"],
            cwd=str(project), capture_output=True, timeout=5, check=False,
        )
        if head.returncode != 0 or status.returncode != 0:
            return ""
        digest.update(head.stdout.strip().encode("utf-8") + b"\0")
        raw_parts, records, idx = status.stdout.split(b"\0"), [], 0
        while idx < len(raw_parts):
            entry = raw_parts[idx]
            idx += 1
            if len(entry) < 4:
                continue
            code = entry[:2].decode("utf-8", errors="replace")
            rel = entry[3:].decode("utf-8", errors="surrogateescape")
            if ("R" in code or "C" in code) and idx < len(raw_parts):
                idx += 1
            if rel and rel != ".moru" and not rel.startswith(".moru/"):
                records.append((code, rel))
        for code, rel in sorted(records):
            digest.update(code.encode("utf-8") + rel.encode("utf-8", errors="surrogateescape") + b"\0")
            target = project / rel
            if target.is_file():
                digest.update(hashlib.sha256(target.read_bytes()).digest())
        return digest.hexdigest()
    except (OSError, subprocess.SubprocessError):
        return ""


def record_observed_shell_result(
    evidence_path: Path, command: str, exit_code: int, *, project: Path, source: str = "post_tool",
    output: str = "",
) -> None:
    """Persist observed test command results without letting non-test calls evict them."""
    cmd = command.strip()
    if not cmd:
        return
    _persist_observed_entry(
        evidence_path,
        command_truncated=cmd[:500],
        exit_code=int(exit_code),
        is_test=is_test_or_check_command(cmd) and not _is_empty_unittest_run(cmd, int(exit_code), output),
        project=project,
        source=source,
    )


def _claude_exit_code(payload: dict[str, Any]) -> int:
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict) and tool_input.get("run_in_background") is True:
        return 1
    if payload.get("is_interrupt") is True:
        return 130
    response = payload.get("tool_response")
    if str(payload.get("hook_event_name") or "") == "PostToolUseFailure":
        if isinstance(response, dict):
            code = response.get("exit_code")
            if isinstance(code, int) and not isinstance(code, bool) and code != 0:
                return code
        err = payload.get("error")
        match = _EXIT_CODE_ERR_RE.search(err) if isinstance(err, str) else None
        return int(match.group(1)) if match and int(match.group(1)) != 0 else 1
    if isinstance(response, dict):
        if response.get("interrupted") is True:
            return 130
        if response.get("is_error") is True:
            return 1
        code = response.get("exit_code")
        if isinstance(code, int) and not isinstance(code, bool):
            return code
    return 0


def _claude_output(payload: dict[str, Any]) -> str:
    response = payload.get("tool_response")
    if isinstance(response, str):
        return response
    if not isinstance(response, dict):
        return ""
    return "\n".join(text for key in ("stdout", "stderr", "output") if isinstance(text := response.get(key), str))


def record_child_exit(
    evidence: Path, argv: list[str], exit_code: int, *, project: Path, fingerprint: str, output: str = "",
) -> None:
    """Record the supervisor's result only against the bytes present at launch."""
    if not is_direct_test_argv(argv):
        return
    if _is_empty_unittest_run(shlex.join(argv), exit_code, output):
        # Still mark the observer active, so a claimed pass needs a real execution.
        _persist_observed_entry(
            evidence, command_truncated="", exit_code=exit_code, is_test=False,
            project=project, source="agent_shell_run",
        )
        return
    _persist_observed_entry(
        evidence, command_truncated=shlex.join(argv)[:500], exit_code=exit_code, is_test=True,
        project=project, source="agent_shell_run", expected_fingerprint=fingerprint,
    )


def _persist_observed_entry(
    evidence_path: Path, *, command_truncated: str, exit_code: int, is_test: bool, project: Path, source: str,
    expected_fingerprint: str | None = None,
) -> None:
    if not evidence_path.parent.is_dir():
        return
    path = observed_tests_path(evidence_path)
    fingerprint = worktree_fingerprint(project) if is_test else ""
    if expected_fingerprint is not None and (not fingerprint or fingerprint != expected_fingerprint):
        return
    with state_lock(path):
        entries: list[dict[str, Any]] = []
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("entries"), list):
                    entries = [i for i in loaded["entries"] if isinstance(i, dict) and i.get("is_test_command")]
            except (OSError, json.JSONDecodeError):
                entries = []
        if is_test:
            entries.append({
                "command": command_truncated,
                "exit_code": int(exit_code),
                "is_test_command": True,
                "worktree_fingerprint": fingerprint,
                "source": source,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            })
        atomic_write_json(path, {
            "schema_version": OBSERVED_TESTS_SCHEMA_VERSION,
            "observer_active": True,
            "entries": entries[-MAX_OBSERVED_ENTRIES:],
        })


def record_claude_post_tool(payload: dict[str, Any], *, root: Path, evidence: Path) -> None:
    """Observe Bash tool completions from Claude Code PostToolUse/PostToolUseFailure."""
    if NativeProbe.available() and isinstance(payload, dict):
        reply = NativeProbe.request("--completion-probe", "observed-test-claude-record", {"payload": payload})
        if isinstance(reply, dict):
            if reply == {"record": False}:
                return
            if (set(reply) == {"record", "command", "command_truncated", "exit_code", "is_test_command"}
                    and reply["record"] is True and type(reply["command_truncated"]) is str
                    and type(reply["exit_code"]) is int and type(reply["is_test_command"]) is bool):
                _persist_observed_entry(
                    evidence,
                    command_truncated=reply["command_truncated"],
                    exit_code=reply["exit_code"],
                    is_test=reply["is_test_command"] and not _is_empty_unittest_run(
                        str(reply["command"]), reply["exit_code"], _claude_output(payload)
                    ),
                    project=root,
                    source="claude_post_tool",
                )
                return
    if payload.get("tool_name") != "Bash":
        return
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, str) and command.strip():
        record_observed_shell_result(
            evidence, command, _claude_exit_code(payload), project=root, source="claude_post_tool",
            output=_claude_output(payload),
        )


def _has_result_signal(text: str) -> bool:
    # Only finish interprets claims. PostToolUse records the observed exit.
    from agent_finish_gate_doc_test_validators import TEST_PASSED_PHRASES, _has_falsifiable_result

    return any(phrase in text for phrase in TEST_PASSED_PHRASES) or _has_falsifiable_result(text)


def _is_explained_skip(test_evidence: str) -> bool:
    text = test_evidence.lower()
    if _has_result_signal(text):
        return False
    if "not applicable" in text:
        return True
    return any(p in text for p in _SKIP_PHRASES) and any(p in text for p in _EXPLAINED_SKIP_PHRASES)


def _observation_probe(operation: str, entries: list[dict], fingerprint: str):
    # The probe sees comparison results only, never commands or fingerprints.
    if len(entries) > MAX_OBSERVED_ENTRIES or not NativeProbe.available():
        return None, []
    rows = [[entry.get("worktree_fingerprint") == fingerprint, entry.get("exit_code") == 0]
            for entry in entries]
    return NativeProbe.request("--completion-probe", operation, {"rows": rows}), rows


def _current_index(index, rows: list[list[bool]]) -> bool:
    return (type(index) is int and 0 <= index < len(rows) and rows[index][0]
            and not any(current for current, _ in rows[index + 1:]))


def validate_observed_test_execution(
    evidence_path: Path, project: Path, test_evidence: str, *, ledger_source: str = ""
) -> list[str]:
    """Verify claimed passing tests against runtime-observed shell executions."""
    if ledger_source == "execution" or _is_explained_skip(test_evidence):
        return []
    path = observed_tests_path(evidence_path)
    if not path.is_file():
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ["tests gate observed-tests record is unreadable or malformed; rerun tests before finish"]
    entries = loaded.get("entries") if isinstance(loaded, dict) else None
    if not isinstance(loaded, dict) or not isinstance(entries, list):
        return ["tests gate observed-tests record is malformed; rerun tests before finish"]
    if not loaded.get("observer_active") and not entries:
        return []
    test_entries = [i for i in entries if isinstance(i, dict) and i.get("is_test_command")]
    if not test_entries:
        return ["tests gate claims passing tests, but no test or check command execution was observed in this run; run the verification command before finish"]
    current_fp = worktree_fingerprint(project)
    if not current_fp:
        return ["tests gate could not compute a git worktree fingerprint; verify git status and rerun tests before finish"]
    status, latest = _observed_diagnostic(test_entries, current_fp)
    if status == "stale":
        return ["tests gate is stale: project files changed after the last observed passing test run; rerun tests on the final worktree before finish"]
    if status == "all_failed":
        return ["tests gate claims passing tests, but every observed test command failed (no exit code 0); fix and rerun tests before finish"]
    if status == "failed":
        return [f"tests gate claims passing tests, but the latest observed test command failed (exit code {latest.get('exit_code')}); fix and rerun tests before finish"]
    return []


def _observed_diagnostic(entries: list[dict], fingerprint: str) -> tuple[str, dict]:
    native, rows = _observation_probe("observed-test-diagnostic", entries, fingerprint)
    if native is not None and set(native) == {"status", "index"}:
        status, index = native["status"], native["index"]
        if status in ("passed", "failed") and _current_index(index, rows) and rows[index][1] == (status == "passed"):
            return status, entries[index]
        if index is None and status in ("stale", "all_failed"):
            return status, {}
    current = [entry for entry in entries if entry.get("worktree_fingerprint") == fingerprint]
    if not current:
        return ("stale" if any(entry.get("exit_code") == 0 for entry in entries) else "all_failed"), {}
    latest = current[-1]
    return ("passed" if latest.get("exit_code") == 0 else "failed"), latest


def promote_observed_test_evidence(evidence_path: Path, project: Path) -> tuple[str | None, list[str]]:
    """Auto-promote a fresh observed passing test so agents need no manual gate-batch."""
    path = observed_tests_path(evidence_path)
    if not path.is_file():
        return None, []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, ["tests gate observed-tests record is unreadable or malformed; rerun tests before finish"]
    entries = loaded.get("entries") if isinstance(loaded, dict) else None
    if not isinstance(loaded, dict) or not isinstance(entries, list):
        return None, ["tests gate observed-tests record is malformed; rerun tests before finish"]
    test_entries = [i for i in entries if isinstance(i, dict) and i.get("is_test_command")]
    if not test_entries:
        return None, []
    current_fp = worktree_fingerprint(project)
    if not current_fp:
        return None, []
    native, rows = _observation_probe("observed-test-promotion", test_entries, current_fp)
    if native is not None and set(native) == {"index"}:
        index = native["index"]
        if index is None:
            return None, []
        if _current_index(index, rows) and rows[index][1]:
            return _promotion_text(test_entries[index]), []
    current_entries = [i for i in test_entries if i.get("worktree_fingerprint") == current_fp]
    if not current_entries:
        return None, []
    latest = current_entries[-1]
    if latest.get("exit_code") != 0:
        return None, []
    return _promotion_text(latest), []


def _promotion_text(entry: dict) -> str:
    cmd = str(entry.get("command") or "observed test").strip()
    return f"{cmd}: exit 0 (observed on current worktree)"


def _confirmed_observation(path, fingerprint, promoted=None):
    """Bind positive native verdicts to the last test in the current local record."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entries = record.get("entries") if type(record) is dict else None
    if type(entries) is not list:
        return False
    if promoted is None and not entries and not record.get("observer_active"):
        return True
    if not fingerprint:
        return False
    for entry in reversed(entries):
        if (type(entry) is dict and entry.get("is_test_command")
                and entry.get("worktree_fingerprint") == fingerprint):
            return entry.get("exit_code") == 0 and (promoted is None or promoted == _promotion_text(entry))
    return False


def _native_enforce_plan(
    *, has_test_gate: bool, has_gate_evidence: bool, skip_promotion: bool,
    ledger_source: str, test_evidence: str, evidence_path: Path, project: Path,
) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    path = observed_tests_path(evidence_path)
    text_low = test_evidence.lower() if type(test_evidence) is str else ""
    has_signal = _has_result_signal(text_low)
    current_fp = worktree_fingerprint(project) if (has_test_gate and path.is_file()) else ""
    reply = NativeProbe.request("--completion-probe", "observed-test-enforce-plan", {
        "has_test_gate": has_test_gate,
        "has_gate_evidence": has_gate_evidence,
        "skip_promotion": skip_promotion,
        "ledger_source": ledger_source,
        "test_evidence": test_evidence,
        "has_falsifiable_or_passed": has_signal,
        "observed_path": str(path),
        "current_fp": current_fp,
    })
    if not isinstance(reply, dict) or type(reply.get("action")) is not str:
        return None
    action = reply["action"]
    if action == "noop" and not has_gate_evidence and set(reply) == {"action"}:
        return reply
    if (action == "promote" and set(reply) == {"action", "promoted_text", "failures"}
            and not has_gate_evidence and not skip_promotion and reply["failures"] == []
            and type(reply["promoted_text"]) is str and reply["promoted_text"]
            and _confirmed_observation(path, current_fp, reply["promoted_text"])):
        return reply
    if (action == "valid" and has_gate_evidence and reply.get("failures") == []
            and (ledger_source == "execution" or _is_explained_skip(test_evidence)
                 or not path.is_file() or _confirmed_observation(path, current_fp))):
        return reply
    if (action == "reject" and isinstance(reply.get("failures"), list) and reply["failures"]
            and all(type(f) is str and f for f in reply["failures"])):
        return reply
    return None


def enforce_observed_test_execution(
    *,
    route: dict[str, Any],
    project: Path,
    evidence_path: Path,
    gate_evidence: dict[str, str],
    gate_evidence_ledger: dict[str, Any],
    failures: list[str],
) -> None:
    """Auto-promote fresh observed passes and reject contradictory self-reported tests."""
    has_test_gate = TEST_GATE in (route.get("gates") or [])
    if not has_test_gate:
        return
    has_gate_evidence = TEST_GATE in gate_evidence
    skip_promotion = bool(gate_evidence_ledger.get("has_observed_test_attempt")) or any(
        TEST_GATE in (gate_evidence_ledger.get(field) or {})
        for field in ("failed_gates", "invalid_statuses", "missing_fields")
    )
    source = (gate_evidence_ledger.get("sources") or {}).get(TEST_GATE, "")
    native = _native_enforce_plan(
        has_test_gate=has_test_gate,
        has_gate_evidence=has_gate_evidence,
        skip_promotion=skip_promotion,
        ledger_source=source,
        test_evidence=gate_evidence.get(TEST_GATE, ""),
        evidence_path=evidence_path,
        project=project,
    )
    if native is not None:
        action = native["action"]
        if action == "noop":
            return
        if action == "promote":
            gate_evidence[TEST_GATE] = native["promoted_text"]
            gate_evidence_ledger.setdefault("sources", {})[TEST_GATE] = "observed"
            gate_evidence_ledger["observed_tests"] = {"valid": True, "promoted": True, "failures": []}
            return
        if action == "valid":
            gate_evidence_ledger["observed_tests"] = {"valid": True, "failures": []}
            return
        if not has_gate_evidence:
            gate_evidence_ledger["observed_tests"] = {"valid": False, "promoted": False, "failures": native["failures"]}
        else:
            gate_evidence_ledger["observed_tests"] = {"valid": False, "failures": native["failures"]}
            gate_evidence.pop(TEST_GATE, None)
        failures.extend(native["failures"])
        return
    if not has_gate_evidence:
        if skip_promotion:
            return
        promoted, promote_failures = promote_observed_test_evidence(evidence_path, project)
        if promoted:
            gate_evidence[TEST_GATE] = promoted
            gate_evidence_ledger.setdefault("sources", {})[TEST_GATE] = "observed"
            gate_evidence_ledger["observed_tests"] = {"valid": True, "promoted": True, "failures": []}
            return
        if promote_failures:
            gate_evidence_ledger["observed_tests"] = {"valid": False, "promoted": False, "failures": promote_failures}
            failures.extend(promote_failures)
        return
    observed_failures = validate_observed_test_execution(
        evidence_path, project, gate_evidence.get(TEST_GATE, ""), ledger_source=source
    )
    gate_evidence_ledger["observed_tests"] = {"valid": not observed_failures, "failures": observed_failures}
    if observed_failures:
        gate_evidence.pop(TEST_GATE, None)
        failures.extend(observed_failures)
