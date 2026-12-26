#!/usr/bin/env python3
"""Run automated smoke checks to verify Moru Core hooks and search library E2E."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Union

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support.global_state import project_state_dir_target  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
GATE_FIXTURE = ROOT / "native/checkout-identity/smoke-gate-records.json"
_USAGE = "usage: moru-hook smoke-checks"
_ALLOWED_GIT_ENV = frozenset(("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT"))
_CANONICAL_STEPS = ("start", "alignment_rejection", "gate_batch", "finish", "workflow_query")


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_smoke_policy(operation: str, payload: dict, fallback: dict) -> dict:
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _parse_cli_args_python(argv: list[str]) -> dict:
    if not argv:
        return {"status": "ok", "action": "run", "exit_code": 0, "stdout": None, "stderr": None}
    if argv in (["-h"], ["--help"]):
        return {"status": "help", "action": "help", "exit_code": 0, "stdout": _USAGE, "stderr": None}
    return {"status": "error", "action": "usage_error", "exit_code": 2, "stdout": None, "stderr": _USAGE}


def _parse_cli_args(argv: list[str]) -> dict:
    return _exact_smoke_policy("smoke-checks-cli-parse", {"argv": list(argv)}, _parse_cli_args_python(argv))


def _eval_assertion_policy_python(stage: str, payload: dict) -> dict:
    rc, stdout = int(payload["returncode"]), payload["stdout"]
    if stage == "start":
        if rc != 0:
            return {"passed": False, "error": f"Start hook failed:\nSTDOUT: {stdout}\nSTDERR: {payload['stderr']}"}
        if not payload["preflight_exists"]:
            return {"passed": False, "error": "preflight.json was not created!"}
        return {"passed": True, "error": None}
    if stage == "alignment_rejection":
        if rc == 0:
            return {"passed": False, "error": "Gate should have failed validation due to missing required phrases!"}
        if rc != 1 or not _alignment_rejection(stdout):
            return {"passed": False, "error": "Expected gate exit 1 and the missing alignment brief fields on stdout."}
        return {"passed": True, "error": None}
    if stage == "gate_batch":
        if rc != 0:
            return {"passed": False, "error": f"Failed to record the gate batch:\nSTDOUT: {stdout}\nSTDERR: {payload['stderr']}"}
        for gate in payload["expected_gates"]:
            if gate not in stdout and "truncated" not in stdout:
                return {"passed": False, "error": f"Gate {gate} is missing from the batch result:\n{stdout}"}
        return {"passed": True, "error": None}
    if stage == "finish":
        if rc != 0:
            return {"passed": False, "error": f"Finish hook failed:\nSTDOUT: {stdout}\nSTDERR: {payload['stderr']}"}
        return {"passed": True, "error": None}
    if stage == "workflow_query":
        if rc != 0:
            return {"passed": False, "error": f"Workflow query failed: {payload['stderr']}"}
        try:
            reply = json.loads(stdout)
        except ValueError:
            reply = None
        matches = reply.get("results") if isinstance(reply, dict) and reply.get("query") == "triage" else None
        if not isinstance(matches, list) or not any(isinstance(r, dict) and r.get("path") == "triage.md" for r in matches):
            return {"passed": False, "error": "Expected search results not found!"}
        return {"passed": True, "error": None}
    raise ValueError(f"unsupported smoke stage: {stage}")


def _eval_assertion_policy(stage: str, payload: dict) -> dict:
    return _exact_smoke_policy("smoke-checks-eval-assertion", {"stage": stage, **payload},
                               _eval_assertion_policy_python(stage, payload))


def _validate_fixture_policy_python(mode: str, payload: dict) -> dict:
    if mode == "gate_fixture":
        records = payload.get("records")
        if not isinstance(records, list):
            return {"valid": False, "error": "gate_fixture_not_a_list", "gates": []}
        if not records:
            return {"valid": False, "error": "gate_fixture_empty", "gates": []}
        gates: list[str] = []
        for idx, item in enumerate(records):
            if not isinstance(item, dict):
                return {"valid": False, "error": f"record_{idx}_not_an_object", "gates": []}
            if not isinstance(item.get("gate"), str) or not item["gate"]:
                return {"valid": False, "error": f"record_{idx}_missing_gate", "gates": []}
            if not isinstance(item.get("status"), str) or not item["status"]:
                return {"valid": False, "error": f"record_{idx}_missing_status", "gates": []}
            gates.append(item["gate"])
        return {"valid": True, "error": None, "gates": gates}
    if mode == "scratch_env":
        blocking = sorted({k for k in payload["env_keys"] if k.startswith("GIT_") and k not in _ALLOWED_GIT_ENV})
        return {"eligible": not blocking, "blocking_env_keys": blocking}
    raise ValueError(f"unsupported fixture mode: {mode}")


def _validate_fixture_policy(mode: str, payload: dict) -> dict:
    return _exact_smoke_policy("smoke-checks-validate-fixture", {"mode": mode, **payload},
                               _validate_fixture_policy_python(mode, payload))


def _project_report_policy_python(mode: str, payload: dict) -> dict:
    if mode == "plan":
        return {"steps": list(_CANONICAL_STEPS),
                "banner": ["=" * 50, "Starting E2E Hook Smoke Checks", "=" * 50]}
    if mode == "verdict":
        steps = payload["steps"]
        passed = sum(1 for s in steps if s["passed"])
        failed = len(steps) - passed
        first_failure = next((s.get("error") or "unknown failure" for s in steps if not s["passed"]), None)
        code = 0 if failed == 0 and steps else 1
        closing = (["=" * 50, "✅ All E2E smoke checks passed successfully!", "=" * 50]
                   if code == 0 else [f"❌ Smoke check failed: {first_failure or 'no smoke checks executed'}"])
        return {"total": len(steps), "passed": passed, "failed": failed, "exit_code": code,
                "first_failure": first_failure, "closing_lines": closing}
    raise ValueError(f"unsupported report mode: {mode}")


def _project_report_policy(mode: str, payload: dict) -> dict:
    return _exact_smoke_policy("smoke-checks-project-report", {"mode": mode, **payload},
                               _project_report_policy_python(mode, payload))


def run_command(cmd: List[str], cwd: Union[Path, str] = ROOT) -> subprocess.CompletedProcess:
    print(f"Running command: {' '.join(cmd)}")
    return subprocess.run(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _preflight(temp_dir: str) -> Path:
    state = project_state_dir_target(Path(temp_dir))
    candidates = [state / "preflight.json", *sorted(state.glob("runs/*/preflight.json"))]
    found = next((path for path in candidates if path.is_file()), None)
    assert found is not None, "preflight.json was not created!"
    return found


def test_start_hook(temp_dir: str) -> None:
    print("\n--- Test 1: Start hook (triage command) ---")
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "agent-hook.py"),
        "start",
        "--project",
        temp_dir,
        "--rules",
        str(ROOT),
        "--command",
        "triage",
        "--request",
        "재검증해줘 이제 코덱스가 마무리했네",
    ]
    result = run_command(cmd)
    assert result.returncode == 0, (
        f"Start hook failed:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    )
    print("SUCCESS: Start hook completed successfully.")

    # Start now claims a run-scoped evidence path; the legacy flat path remains
    # valid for direct preflight callers, so accept either location.
    _preflight(temp_dir)
    print("SUCCESS: preflight.json exists.")


def _alignment_rejection(stdout: str) -> bool:
    # Both normal and compact profiles retain the verdict and first diagnostic.
    # Hints and policy guidance after them can vary by profile.
    lines = stdout.split("\n")
    return (
        len(lines) >= 2 and lines[0] == "FAIL gate"
        and lines[1].startswith(
            "- gate evidence ledger update failed: alignment brief evidence must state shared understanding, "
            "possible differences, "
        )
        and lines[1].endswith(
            ". Missing: possible differences; unsupported assumptions/unknowns or minimal blocker questions; "
            "user-visible checkpoint"
        )
        and not any(line.startswith(("SUCCESS ", "FAIL ")) for line in lines[2:])
    )


def test_gate_validation_failures(temp_dir: str) -> None:
    print("\n--- Test 2: Gate validation failures (checking constraints) ---")
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "agent-hook.py"),
        "gate",
        "--project",
        temp_dir,
        "--rules",
        str(ROOT),
        "--evidence",
        str(_preflight(temp_dir)),
        "--gate-name",
        "alignment brief",
        "--status",
        "SUCCESS",
        "--gate-evidence",
        "invalid brief without shared understanding phrase",
    ]
    result = run_command(cmd)
    verdict = _eval_assertion_policy("alignment_rejection", {"returncode": result.returncode, "stdout": result.stdout})
    if not verdict["passed"]:
        raise AssertionError(verdict["error"])
    print("SUCCESS: Gate validation correctly rejected weak alignment brief.")


def _hook_command(project: str, evidence: str, batch: str | None = None) -> list[str]:
    stage = "finish" if batch is None else "gate-batch"
    tail = (["--allow-vibeguard-review", "E2E testing in temporary directory"]
            if batch is None else ["--gate-json", batch])
    args = [stage, "--project", project, "--rules", str(ROOT), "--evidence", evidence, *tail]
    payload = {"project": project, "rules": str(ROOT), "evidence": evidence, "batch": batch}
    try:
        args = _exact_smoke_policy("smoke-hook-command", payload, {"args": args})["args"]
    except (OSError, RuntimeError, ValueError):
        pass
    return [sys.executable, str(ROOT / "scripts" / "agent-hook.py"), *args]


def test_gate_validation_success(temp_dir: str) -> None:
    print("\n--- Test 3: Gate validation success ---")
    data = GATE_FIXTURE.read_bytes()
    records = json.loads(data)
    batch = project_state_dir_target(Path(temp_dir)) / "smoke-gates.json"
    batch.write_bytes(data)
    result = run_command(_hook_command(temp_dir, str(_preflight(temp_dir)), str(batch)))
    assert result.returncode == 0, (
        f"Failed to record the gate batch:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    )
    for data in records:
        assert data["gate"] in result.stdout or "truncated" in result.stdout, (
            f"Gate {data['gate']} is missing from the batch result:\n{result.stdout}"
        )
    print("SUCCESS: All gates populated with valid evidence.")


def test_finish_hook(temp_dir: str) -> None:
    print("\n--- Test 4: Finish hook check ---")
    result = run_command(_hook_command(temp_dir, str(_preflight(temp_dir))))
    assert result.returncode == 0, f"Finish hook failed:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    print("SUCCESS: Finish hook approved completed triage workflow.")


def test_workflow_query(temp_dir: str) -> None:
    print("\n--- Test 5: Workflow search query check ---")
    # The search backend builds its index inside the rules root. Never leave
    # that database in the caller's checkout or touch an existing index.
    rules = Path(temp_dir) / "smoke-docs"
    source = ROOT / "workflows/skills/request-triage/SKILL.md"
    try:
        if source.is_symlink() or not source.is_file():
            raise AssertionError("Smoke query fixture is unavailable.")
        with source.open("rb") as document:
            content = document.read(128 * 1024 + 1)
        if len(content) > 128 * 1024:
            raise AssertionError("Smoke query fixture is unavailable.")
        content.decode("utf-8")
        rules.mkdir(mode=0o700)
        with (rules / "triage.md").open("xb") as fixture:
            fixture.write(content)
    except (OSError, UnicodeError) as error:
        raise AssertionError("Smoke query fixture is unavailable.") from error
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "workflow.py"),
        "query",
        "triage",
        "--rules", str(rules),
        "--format", "json",
    ]
    result = run_command(cmd)
    verdict = _eval_assertion_policy("workflow_query", {
        "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr,
    })
    if not verdict["passed"]:
        raise AssertionError(verdict["error"])
    print("SUCCESS: Search query returned results correctly.")


def _suite_outcome(payload: dict) -> dict:
    if "returncode" in payload:
        code = payload["returncode"]
        fallback = {"exit_code": None if code == 125 else (code if code >= 0 else 1)}
    elif payload["assertion_failed"]:
        fallback = {"exit_code": 1, "prefix": "\n❌ Smoke check failed: "}
    else:
        fallback = {"exit_code": 0, "prefix": "\n" + "=" * 50 +
                    "\n✅ All E2E smoke checks passed successfully!\n" + "=" * 50}
    try:
        return _exact_smoke_policy("smoke-checks-suite-outcome", payload, fallback)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return fallback


def _native_suite() -> int | None:
    if not NativeProbe.available():
        return None
    launcher = Path.home() / ".moru/bin/moru-hook"
    # Only a decline before scratch setup permits replay through Python.
    sys.stdout.flush()
    try:
        result = subprocess.run(
            [str(launcher.with_name("moru-hook-native")), str(launcher), "--smoke-hook-suite",
             sys.executable],
            stdin=subprocess.DEVNULL,
            env={**os.environ, "MORU_HOME": str(ROOT)},
        )
    except FileNotFoundError:
        return None
    return _suite_outcome({"returncode": result.returncode})["exit_code"]


def main(argv: list[str] | None = None) -> int:
    if not argv:
        native = _native_suite()
        if native is not None:
            return native
    elif argv:
        parsed = _parse_cli_args(argv)
        if parsed["stdout"] is not None:
            print(parsed["stdout"])
        if parsed["stderr"] is not None:
            print(parsed["stderr"], file=sys.stderr)
        return parsed["exit_code"]

    print("==================================================")
    print("Starting E2E Hook Smoke Checks")
    print("==================================================")
    with tempfile.TemporaryDirectory() as temp_dir:
        run_command(["git", "init"], cwd=temp_dir)
        run_command(["git", "config", "user.name", "Test User"], cwd=temp_dir)
        run_command(["git", "config", "user.email", "test@example.com"], cwd=temp_dir)

        dummy_file = Path(temp_dir) / "README.md"
        dummy_file.write_text("Dummy project", encoding="utf-8")
        run_command(["git", "add", "README.md"], cwd=temp_dir)
        run_command(["git", "commit", "-m", "Initial commit"], cwd=temp_dir)

        shutil.copy(
            str(ROOT / ".vibeguard.json"),
            str(Path(temp_dir) / ".vibeguard.json"),
        )

        try:
            test_start_hook(temp_dir)
            test_gate_validation_failures(temp_dir)
            test_gate_validation_success(temp_dir)
            test_finish_hook(temp_dir)
            test_workflow_query(temp_dir)
        except AssertionError as err:
            outcome = _suite_outcome({"assertion_failed": True})
            print(f"{outcome['prefix']}{err}")
        else:
            outcome = _suite_outcome({"assertion_failed": False})
            print(outcome["prefix"])
        return outcome["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
