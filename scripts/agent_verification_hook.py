"""Run a bounded unittest selection and record observed tests evidence.

Owner: optional test execution/receipt integration. Imports: existing session,
ledger and input snapshot contracts. No shell, publishing or approval bypass.
Caller: agent-hook verify; verification: test_agent_verification_hook.
"""

from __future__ import annotations

import json
import hashlib
import os
import signal
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from time import monotonic
from importlib.machinery import BYTECODE_SUFFIXES, EXTENSION_SUFFIXES, SOURCE_SUFFIXES

from agent_gate_evidence import record_many_gate_evidence
from agent_gate_reuse import GateEvidenceReuse
from agent_hook_gate_records import _gate_progress, preflight_evidence_path, record_hook_gate
from agent_hook_runtime import finish_with_result
from agent_repair_ledger import (
    claim_verification_attempt, clear_verification_attempt,
    failure_signature, record_failure_checkpoints,
)
from agent_runtime_session import resolve_runtime_evidence, runtime_session
from support.native_probe_transport import NativeProbe


def verification_hook(args) -> int:
    """Execute only inside the current bound run; never infer success from prose."""
    try:
        path = preflight_evidence_path(args)
        session = runtime_session()
        bound = resolve_runtime_evidence(args.project, session) if session else None
        if not bound or Path(bound).resolve() != path.resolve():
            raise ValueError("verify requires this session's active registered run")
        preflight = json.loads(path.read_text(encoding="utf-8"))
        if (preflight.get("project") != str(args.project.resolve())
                or preflight.get("rules") != str(args.rules.resolve())
                or "tests" not in (preflight.get("route") or {}).get("gates", [])):
            raise ValueError("verify requires matching project/rules and a tests gate")
        command = unittest_command(args)
        return _verify_selection(args, path, preflight, command)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"FAIL verify: {error}", file=sys.stderr)
        return 1


def _verify_selection(args, path, preflight, command):
    check = " ".join(command)
    candidate = {"gate": "tests", "status": "SUCCESS", "source": "execution",
                 "evidence": "observed unittest process result",
                 "fields": {"check": check, "result": "pending"}}
    before = _snapshot(preflight, candidate)
    execution_id = uuid.uuid4().hex
    binding = {"schema_version": 1, "id": execution_id, "argv": command,
               "snapshot": before["reuse_snapshot"]}
    pending = {"check": check, "result": "incomplete",
               "execution_started": json.dumps(binding, ensure_ascii=False, separators=(",", ":"))}
    # A crash must leave scoped negative evidence. The ledger writer checks live ownership.
    record_hook_gate(args, "tests", "verification started; no completed result",
                     pending, "execution", "FAIL")
    identity = hashlib.sha256(json.dumps({
        "command": command, "timeout": args.verify_timeout,
        "inputs": {key: value for key, value in before["reuse_snapshot"].items() if key != "session"},
        "retry_reason": getattr(args, "retry_reason", "").strip(),
    }, sort_keys=True).encode()).hexdigest()
    attempt = claim_verification_attempt(evidence_path=path, preflight=preflight, identity=identity)
    if not attempt:
        result = "no_progress: two attempts without a verified pass for unchanged inputs; no process started"
        record_hook_gate(args, "tests", result, {**pending, "result": result}, "execution", "FAIL")
        return finish_with_result(
            "verify", False, [result], getattr(args, "output", None), {}, getattr(args, "repair_cycle", 0),
            verification_failure="no_progress",
        )
    started = monotonic()
    observed = {}
    capture = {}
    code, count, passed = execute_unittest(
        command, args.project, args.verify_timeout, observed=observed, capture=capture,
    )
    after = _snapshot(preflight, candidate)
    stable = before["reuse_snapshot"] == after["reuse_snapshot"]
    success, result, execution_json, failure_sig_input, fields = _evaluate_execution_verdict(
        binding, code, count, passed, stable, monotonic() - started, observed,
    )
    after["fields"]["result"] = result
    after["fields"]["execution"] = execution_json
    after["fields"].update(fields)
    after["status"] = "SUCCESS" if success else "FAIL"
    if not success:
        after.pop("reuse_snapshot", None)
    regression_report = None
    if getattr(args, "regression_check", False):
        from agent_regression_check import DEFAULT_REGRESSION_TIMEOUT, run_regression_check

        regression_report = run_regression_check(
            project=args.project,
            command=command,
            test_directory=args.test_directory,
            test_pattern=args.test_pattern,
            test_selectors=list(getattr(args, "test_selector", []) or []),
            base_ref=str(getattr(args, "regression_base", "HEAD") or "HEAD"),
            test_paths=list(getattr(args, "regression_test_path", []) or []),
            timeout=getattr(args, "regression_timeout", DEFAULT_REGRESSION_TIMEOUT),
            run_id=str(preflight.get("agent_run_id") or ""),
            after_code=code,
            after_count=count,
            after_passed=passed,
            after_stable=stable,
            after_tail=capture.get("tail", ""),
            after_observed=observed,
        )
        after["fields"]["regression_status"] = regression_report["status"]
        after["fields"]["regression_summary"] = regression_report["summary"]
        after["fields"]["regression_check"] = json.dumps(
            regression_report, ensure_ascii=False, separators=(",", ":"),
        )
    record_many_gate_evidence(evidence_path=path, preflight=preflight, records=[after])
    if success:
        clear_verification_attempt(evidence_path=path, preflight=preflight, identity=identity, attempt=attempt)
    else:
        # Keep real failure evidence available if a framework defect is found.
        # Elapsed time is left out so a recurring failure keeps its signature.
        signature = failure_signature([failure_sig_input])
        record_failure_checkpoints(evidence_path=path, preflight=preflight, checkpoints=["tests"],
                                   signature=signature, checkpoint_signatures={"tests": signature})
    progress, guidance = _verification_progress(args, path, preflight, success)
    messages = [result]
    if regression_report is not None:
        messages.append(regression_report["summary"])
    messages.extend([
        *guidance,
        f"Execution record: receipt_ref={preflight.get('agent_run_id', '')}; execution_id={execution_id}",
        f"Remaining route gates: {progress['remaining_gates']}",
    ])
    payload = {
        "gate_evidence": after,
        "gate_progress": progress,
        "execution_reference": {"receipt_ref": preflight.get("agent_run_id", ""), "execution_id": execution_id},
    }
    if regression_report is not None:
        payload["regression_check"] = regression_report
    return finish_with_result(
        "verify", success,
        messages,
        getattr(args, "output", None), payload,
        getattr(args, "repair_cycle", 0),
        verification_failure="" if success else "task_failure",
    )


def _verification_progress(args, path, preflight, success):
    progress = _gate_progress(args)
    if not success:
        return progress, ["This selection did not pass."]
    from agent_next_action import pending_observed_batch
    from agent_next_verification import _verify_advice
    from support.stable_launcher import stable_launcher_path

    try:
        count, batch = pending_observed_batch(args.project, args.rules, path)
    except (OSError, ValueError, RuntimeError):
        return {"remaining_gates": None, "ledger_complete": False}, [
            "This selection passed. Check the next action to confirm remaining verification."]
    if not count:
        return progress, ["Pass recorded for this selection. Final review still applies."]
    remaining = progress["remaining_gates"]
    command, update = _verify_advice(
        str(stable_launcher_path()), args.project, args.rules, path, batch,
        pending={"remaining": remaining, "count": count,
                 "route": preflight["route"]["gates"] if remaining is not None else []},
    )
    progress.update(update, next_verify_command=command)
    return progress, [f"This selection passed. {count} test targets remain.",
                      f"Next verification batch: {command}"]


def _snapshot(preflight, candidate):
    record = GateEvidenceReuse(preflight).prepare([candidate])[0]
    if not record.get("reuse_snapshot"):
        raise ValueError("verification input snapshot unavailable")
    return record


def unittest_command(args) -> list[str]:
    directory = (args.project / args.test_directory).resolve()
    pattern = args.test_pattern
    selectors = getattr(args, 'test_selector', [])
    project = args.project.resolve()
    if not directory.is_relative_to(project) or not directory.is_dir():
        raise ValueError("test directory must exist inside the project")
    if selectors:
        from agent_unittest_selection import UnittestSelection
        if pattern != 'test_*.py':
            raise ValueError('named selectors cannot be combined with a discovery pattern')
        if (type(selectors) is list and all(type(name) is str for name in selectors)
                and _native_selection_valid("unittest-named-validate", {
                    "directory": str(directory), "selectors": selectors, "source_suffixes": SOURCE_SUFFIXES,
                    "other_suffixes": [*BYTECODE_SUFFIXES, *EXTENSION_SUFFIXES],
                })):
            pattern = UnittestSelection.PREFIX + json.dumps(list(dict.fromkeys(selectors)), separators=(',', ':'))
        else:
            pattern = UnittestSelection.encode(directory, selectors, use_native=not NativeProbe.suppressed())
    if not selectors and (
            not pattern or any(char in pattern for char in ("/", "\\", "\n")) or not pattern.endswith(".py")):
        raise ValueError("test pattern must be a Python filename glob")
    if args.verify_timeout <= 0:
        raise ValueError("verify timeout must be positive")
    runner = Path(__file__).with_name("agent_unittest_result.py")
    project_python = args.project / ".venv" / "bin" / "python"
    if project_python.parent.parent.exists():
        if not project_python.is_file() or not os.access(project_python, os.X_OK):
            raise ValueError("project .venv Python is unavailable; use the project test runner")
        python = str(project_python)
    else:
        python = sys.executable
    return [python, "-B", str(runner), str(args.project.resolve()), str(directory), pattern]


def _evaluate_execution_verdict(binding, code, count, passed, stable, elapsed, observed):
    success = code == 0 and passed and count > 0 and stable
    counts = "".join(
        f"; {label}={observed[key]}"
        for label, key in (("passed", "passed_count"), ("skip_events", "skip_events"))
        if key in observed
    )
    result = (f"exit={code}; tests={count}{counts}; elapsed={elapsed:.3f}s; "
              f"inputs_unchanged={stable}")
    execution = {
        **binding,
        "exit_code": code, "tests_run": count, "successful": passed,
        "inputs_unchanged": stable,
        "passed_ids": observed.get("passed_ids", []),
        "failed_ids": observed.get("failed_ids", []),
        "passed_selectors": observed.get("passed_selectors", []),
        "failed_selectors": observed.get("failed_selectors", []),
        "ids_complete": observed.get("ids_complete", False),
    }
    for key in ("passed_count", "skip_events"):
        if key in observed:
            execution[key] = observed[key]
    signature = f"verify exit={code}; tests={count}; inputs_unchanged={stable}"
    execution_json = json.dumps(execution, ensure_ascii=False, separators=(",", ":"))
    fields = {}
    if success:
        skipped = observed.get("skip_events", 0)
        fields = dict(executed=str(count), passed=str(observed.get("passed_count", count - skipped)),
                      failed="0", skipped=str(skipped), exit_code=str(code))
    return success, result, execution_json, signature, fields


def _read_receipt_facts(receipt, pattern, observed):
    if not stat.S_ISREG(receipt.lstat().st_mode):
        raise ValueError("invalid unittest receipt path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(receipt, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("invalid unittest receipt file")
        payload = stream.read(262145)
    if len(payload) > 262144:
        raise ValueError("oversized unittest receipt")
    result = json.loads(payload)
    count = result["tests_run"]
    passed = result["successful"]
    if type(count) is not int or count < 0 or type(passed) is not bool:
        raise ValueError("invalid unittest result")
    if observed is not None:
        for key in ('passed_ids', 'failed_ids'):
            values = result.get(key, [])
            observed[key] = values if (isinstance(values, list) and len(values) <= 1024
                and all(isinstance(value, str) and len(value.encode('utf-8')) <= 512 for value in values)
                and sum(len(value.encode('utf-8')) for value in values) <= 65536) else []
        observed['ids_complete'] = result.get('ids_complete') is True
        allowed = json.loads(pattern[len('@selectors:'):]) if pattern.startswith('@selectors:') else []
        for key in ('passed_selectors', 'failed_selectors'):
            labels = result.get(key, [])
            observed[key] = labels if (isinstance(labels, list) and len(labels) <= 64
                and all(isinstance(label, str) and label in allowed for label in labels)) else []
        for key in ('passed_count', 'skip_events'):
            value = result.get(key)
            if type(value) is int and value >= 0 and (key != 'passed_count' or value <= count):
                observed[key] = value
            else:
                observed.pop(key, None)
    return count, passed


def _native_read_receipt(receipt: Path, pattern: str, observed: dict | None) -> tuple[int, bool] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "verification-hook-receipt-eval", {
        "mode": "receipt_read",
        "receipt_path": str(receipt),
        "pattern": pattern,
    })
    if not isinstance(reply, dict) or type(reply.get("valid")) is not bool:
        return None
    if reply["valid"] is False:
        return 0, False
    count = reply.get("count")
    passed = reply.get("passed")
    obs = reply.get("observed")
    if type(count) is not int or count < 0 or type(passed) is not bool or not isinstance(obs, dict):
        return None
    facts = {}
    try:
        expected = _read_receipt_facts(receipt, pattern, facts)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return 0, False
    if ((count, passed) != expected or obs != facts or type(obs.get("ids_complete")) is not bool
            or any(type(obs[key]) is not int for key in ("passed_count", "skip_events") if key in obs)):
        return None
    if observed is not None:
        for key in ("passed_count", "skip_events"):
            observed.pop(key, None)
        observed.update(obs)
    return count, passed


def _native_selection_valid(operation: str, payload: dict) -> bool:
    result = NativeProbe.request("--completion-probe", operation, payload)
    return result is not None and set(result) == {"valid"} and result["valid"] is True


def execute_unittest(command: list[str], project: Path, timeout: float,
                     extra_env: dict[str, str] | None = None,
                     process_admission=None, observed: dict | None = None,
                     capture: dict[str, str] | None = None) -> tuple[int, int, bool]:
    # Spool output rather than retaining an unbounded child log in memory or
    # the ledger. Print a bounded tail for diagnosis; persist only result facts.
    if process_admission is not None and os.name != "posix":
        raise ValueError("guarded unittest execution requires POSIX process groups")
    with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryFile() as output:
        receipt = Path(temporary) / "result.json"
        try:
            environment = None if extra_env is None else {**os.environ, **extra_env}
            if process_admission is not None:
                code = _execute_admitted([*command, str(receipt)], project, timeout,
                                         environment, output, process_admission)
            else:
                argv = [*command, str(receipt)]
                # Only our private runner consumes this option, before test
                # discovery. A test or arbitrary command keeps its own backend.
                if (NativeProbe.suppressed() and len(command) == 6
                        and command[1:3] == ["-B", str(Path(__file__).with_name("agent_unittest_result.py"))]):
                    argv.append("--local-receipt")
                process = subprocess.run(argv, cwd=project, stdout=output, stderr=output,
                                         timeout=timeout, check=False, env=environment)
                code = process.returncode
        except subprocess.TimeoutExpired:
            code = 124
        output.seek(0, 2)
        output.seek(max(0, output.tell() - 16384))
        tail = output.read().decode("utf-8", errors="replace")
        if capture is not None:
            capture["tail"] = tail
        print(tail, end="" if tail.endswith("\n") else "\n")
        native_receipt = _native_read_receipt(receipt, command[-1], observed)
        if native_receipt is not None:
            return code, native_receipt[0], native_receipt[1]
        try:
            count, passed = _read_receipt_facts(receipt, command[-1], observed)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            count, passed = 0, False
        return code, count, passed


def _execute_admitted(command, project, timeout, environment, output, process_admission):
    from support.native_unittest_admission import admission_bootstrap

    deadline = monotonic() + timeout
    environment = {**(os.environ if environment is None else environment), "MORU_UNITTEST_ADMISSION": "1"}
    # Exact native bytes or isolated/no-site trusted Python starts before admission;
    # neither loads selected-interpreter startup hooks or project code in this phase.
    runner = Path(__file__).resolve().with_name("agent_unittest_result.py")
    bootstrap = admission_bootstrap(command, runner, environment)
    process = subprocess.Popen(bootstrap, cwd=project, stdout=output, stderr=output,
                               stdin=subprocess.PIPE, start_new_session=True, env=environment)
    try:
        process_admission(process.pid)
        if deadline <= monotonic():
            raise subprocess.TimeoutExpired(command, timeout)
        process.stdin.write(b"\x01")
        process.stdin.flush()
        process.stdin.close()
        return process.wait(timeout=max(0, deadline - monotonic()))
    except BaseException:
        # Only this Popen owns the newly created session/group. No name lookup
        # or caller-supplied PID can broaden the cleanup target.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        raise
    finally:
        if not process.stdin.closed:
            process.stdin.close()
