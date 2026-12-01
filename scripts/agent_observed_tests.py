"""Observed shell test-execution tracking and finish-gate enforcement.

Owner: runtime-observed test verification for the `tests` gate.
Allowed imports: stdlib, agent_execution_capsule_state.atomic_write_json,
agent_finish_gate_doc_test_validators._claims_a_run.
Forbidden imports: shell execution of user tests, network access, or mutation
of project source files.
Callers/tests: claude_continuation_hook.post_mutation, agent-finish-check,
tests/test_agent_observed_tests.py.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import atomic_write_json


OBSERVED_TESTS_FILENAME = "observed-tests.json"
OBSERVED_TESTS_SCHEMA_VERSION = 1
MAX_OBSERVED_ENTRIES = 32
TEST_GATE = "tests"

_WRAPPER_ONLY_RE = re.compile(
    r"^\s*(?:cd\s+\S+\s*&&\s*)?(?:\S*/)?moru-hook\s+(?:start|review|finish|gate-batch|checkpoint|handoff)\b",
    re.IGNORECASE,
)
_TEST_OR_CHECK_RE = re.compile(
    r"\b(?:"
    r"pytest|unittest|vitest|jest|mocha|ava|tap|rspec|phpunit|"
    r"swift\s+(?:test|build)|cargo\s+(?:test|check|clippy)|go\s+test|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:test|run\s+(?:test|lint|build|typecheck|check)[\w:-]*)|"
    r"npx\s+(?:vitest|jest|tsc|eslint|playwright)|"
    r"(?:\./)?gradlew\s+\S*(?:test|check|compile|assemble|lint)\S*|"
    r"xcodebuild\b|node\s+(?:--import\s+\S+\s+)?--test\b|"
    r"git\s+diff\s+--check\b|workflow\.py\s+validate\b|moru-hook\s+verify\b|"
    r"mypy\b|ruff\s+check\b|flake8\b|eslint\b|tsc\b"
    r")",
    re.IGNORECASE,
)
_SKIP_PHRASES = ("skipped", "not run", "unable", "cannot run")
_EXPLAINED_SKIP_PHRASES = (
    "because", "reason", "not applicable", "docs-only", "no useful test",
    "by design", "environment-gated", "environment gated", "intentional",
    "설계", "의도", "환경",
)


def observed_tests_path(evidence_path: Path) -> Path:
    return evidence_path.parent / OBSERVED_TESTS_FILENAME


def is_test_or_check_command(command: str) -> bool:
    text = command.strip()
    if not text or _WRAPPER_ONLY_RE.match(text):
        return False
    return bool(_TEST_OR_CHECK_RE.search(text))


def worktree_fingerprint(project: Path) -> str:
    """Fast deterministic digest of current tracked/untracked project files."""
    digest = hashlib.sha256()
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(project),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        status = subprocess.run(
            ["git", "status", "--porcelain=v1"],
            cwd=str(project),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if head.returncode == 0 and status.returncode == 0:
            digest.update(head.stdout.strip().encode("utf-8"))
            digest.update(b"\0")
            for line in sorted(status.stdout.splitlines()):
                digest.update(line.encode("utf-8"))
                digest.update(b"\n")
                rel = line[3:].split(" -> ")[-1].strip().strip('"')
                if not rel or rel.startswith(".moru/") or rel == ".moru":
                    continue
                target = project / rel
                if target.is_file():
                    try:
                        digest.update(hashlib.sha256(target.read_bytes()).digest())
                    except OSError:
                        pass
            return digest.hexdigest()
    except (OSError, subprocess.SubprocessError):
        pass
    digest.update(str(project.resolve()).encode("utf-8"))
    return digest.hexdigest()


def record_observed_shell_result(
    evidence_path: Path,
    command: str,
    exit_code: int,
    *,
    project: Path,
    source: str = "post_tool",
) -> None:
    """Persist one observed shell command result under the active run directory."""
    cmd = command.strip()
    if not cmd or not evidence_path.parent.is_dir():
        return
    path = observed_tests_path(evidence_path)
    entries: list[dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("entries"), list):
                entries = [item for item in loaded["entries"] if isinstance(item, dict)]
        except (OSError, json.JSONDecodeError):
            entries = []
    entries.append(
        {
            "command": cmd[:500],
            "exit_code": int(exit_code),
            "is_test_command": is_test_or_check_command(cmd),
            "worktree_fingerprint": worktree_fingerprint(project),
            "source": source,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    payload = {
        "schema_version": OBSERVED_TESTS_SCHEMA_VERSION,
        "entries": entries[-MAX_OBSERVED_ENTRIES:],
    }
    atomic_write_json(path, payload)


def _claude_exit_code(payload: dict[str, Any]) -> int:
    if str(payload.get("hook_event_name") or "") == "PostToolUseFailure":
        response = payload.get("tool_response")
        if isinstance(response, dict) and isinstance(response.get("exit_code"), int) and response["exit_code"] != 0:
            return response["exit_code"]
        return 1
    response = payload.get("tool_response")
    if isinstance(response, dict):
        if isinstance(response.get("exit_code"), int):
            return response["exit_code"]
        if response.get("is_error") is True:
            return 1
    return 0


def record_claude_post_tool(payload: dict[str, Any], *, root: Path, evidence: Path) -> None:
    """Observe Bash tool completions from Claude Code PostToolUse/PostToolUseFailure."""
    if payload.get("tool_name") != "Bash":
        return
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return
    record_observed_shell_result(
        evidence,
        command,
        _claude_exit_code(payload),
        project=root,
        source="claude_post_tool",
    )


def _is_explained_skip(test_evidence: str) -> bool:
    text = test_evidence.lower()
    if "not applicable" in text:
        return True
    skipped = any(phrase in text for phrase in _SKIP_PHRASES)
    explained = any(phrase in text for phrase in _EXPLAINED_SKIP_PHRASES)
    return skipped and explained


def validate_observed_test_execution(
    evidence_path: Path,
    project: Path,
    test_evidence: str,
    *,
    ledger_source: str = "",
) -> list[str]:
    """Verify claimed passing tests against runtime-observed shell executions."""
    if ledger_source == "execution" or _is_explained_skip(test_evidence):
        return []
    path = observed_tests_path(evidence_path)
    if not path.is_file():
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = loaded.get("entries") if isinstance(loaded, dict) else None
    if not isinstance(entries, list) or not entries:
        return []

    test_entries = [item for item in entries if isinstance(item, dict) and item.get("is_test_command")]
    if not test_entries:
        return [
            "tests gate claims passing tests, but no test or check command execution "
            "was observed in this run; run the verification command before finish"
        ]
    passing = [item for item in test_entries if item.get("exit_code") == 0]
    if not passing:
        return [
            "tests gate claims passing tests, but every observed test command failed "
            "(no exit code 0); fix and rerun tests before finish"
        ]
    current_fp = worktree_fingerprint(project)
    if not any(item.get("worktree_fingerprint") == current_fp for item in passing):
        return [
            "tests gate is stale: project files changed after the last observed passing "
            "test run; rerun tests on the final worktree before finish"
        ]
    return []


def enforce_observed_test_execution(
    *,
    route: dict[str, Any],
    project: Path,
    evidence_path: Path,
    gate_evidence: dict[str, str],
    gate_evidence_ledger: dict[str, Any],
    failures: list[str],
) -> None:
    """Reject self-reported tests success when observed shell records contradict it."""
    if TEST_GATE not in (route.get("gates") or []):
        return
    if TEST_GATE not in gate_evidence:
        return
    source = (gate_evidence_ledger.get("sources") or {}).get(TEST_GATE, "")
    observed_failures = validate_observed_test_execution(
        evidence_path,
        project,
        gate_evidence.get(TEST_GATE, ""),
        ledger_source=source,
    )
    gate_evidence_ledger["observed_tests"] = {
        "valid": not observed_failures,
        "failures": observed_failures,
    }
    if not observed_failures:
        return
    gate_evidence.pop(TEST_GATE, None)
    failures.extend(observed_failures)
