"""Run unittest discovery and write its result to a separate local receipt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

_MAX_REPORT_EVENTS = 4096
_MAX_REPORT_BYTES = 256 * 1024
_SELECTOR_PREFIX = "@selectors:"


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _completion_probe(operation: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if os.environ.get("MORU_LAUNCHER_BACKEND") == "python":
        return None
    try:
        entry = Path.home() / ".moru/bin/moru-hook"
        binary = entry.with_name("moru-hook-native")
        if not binary.is_file():
            return None
        python_env = {"PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "PYTHONUTF8"}
        if any(k.startswith(("PYTHON", "_PYTHON")) and k not in python_env for k in os.environ):
            return None
        allowed = python_env | {"HOME", "MORU_HOME", "MORU_STATE_HOME", "CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR"}
        if operation in {"unittest-empty-receipt", "unittest-run-outcome"}:
            allowed = {"HOME"}
        env = {k: v for k, v in os.environ.items() if k in allowed}
        env["MORU_HOME"] = str(Path(__file__).resolve().parents[1])
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
        if len(raw) > 1024 * 1024:
            return None
        done = subprocess.run(
            [str(binary), str(entry), "--completion-probe", operation],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, env=env,
        )
        if done.returncode == 0 and not done.stderr and len(done.stdout) <= 1024 * 1024:
            envelope = json.loads(done.stdout)
            if (isinstance(envelope, dict) and set(envelope) == {"schema_version", "result"}
                    and type(envelope["schema_version"]) is int and envelope["schema_version"] == 1
                    and isinstance(envelope["result"], dict)):
                return envelope["result"]
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None
    return None


def _exact_unittest_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    reply = _completion_probe(operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _validate_cli_policy(argv: list[str], admission_env: str | None = None) -> dict[str, Any]:
    def _invalid(mode: str, error: str) -> dict[str, Any]:
        return {
            "mode": mode, "valid": False, "exec_program": None, "project": None, "directory": None,
            "pattern": None, "receipt": None, "selection_mode": None, "selected_names": [], "error": error,
        }

    if admission_env == "1":
        fallback = (
            _invalid("admission", "missing_exec_command")
            if not argv or not argv[0] else
            {"mode": "admission", "valid": True, "exec_program": argv[0], "project": None, "directory": None,
             "pattern": None, "receipt": None, "selection_mode": None, "selected_names": [], "error": None}
        )
    elif len(argv) < 4:
        fallback = _invalid("runner", "missing_runner_arguments")
    elif any(not item for item in argv[:4]):
        fallback = _invalid("runner", "empty_runner_argument")
    else:
        project, directory, pattern, receipt = argv[:4]
        if pattern.startswith(_SELECTOR_PREFIX):
            try:
                parsed = json.loads(pattern[len(_SELECTOR_PREFIX):])
            except ValueError:
                parsed = None
            if not isinstance(parsed, list):
                fallback = _invalid("runner", "invalid_selectors_json")
            elif not 1 <= len(parsed) <= 64:
                fallback = _invalid("runner", "invalid_selector_count")
            elif any(type(name) is not str or not name or len(name) > 240 for name in parsed):
                fallback = _invalid("runner", "invalid_selector_entry")
            else:
                fallback = {
                    "mode": "runner", "valid": True, "exec_program": None, "project": project,
                    "directory": directory, "pattern": pattern, "receipt": receipt,
                    "selection_mode": "selectors", "selected_names": parsed, "error": None,
                }
        else:
            fallback = {
                "mode": "runner", "valid": True, "exec_program": None, "project": project,
                "directory": directory, "pattern": pattern, "receipt": receipt,
                "selection_mode": "discover", "selected_names": [], "error": None,
            }
    if not all(type(item) is str for item in argv) or (admission_env is not None and type(admission_env) is not str):
        return fallback
    return _exact_unittest_policy("unittest-result-cli-validate", {"argv": list(argv), "admission_env": admission_env}, fallback)


def _build_isolated_sys_path(project: str, directory: str, entries: list[str]) -> list[str]:
    scripts = Path(__file__).resolve().parent
    own_dirs = [str(scripts), str(scripts / "support")]
    own_set = set(own_dirs)
    resolved_dir, resolved_proj = str(Path(directory).resolve()), str(Path(project).resolve())
    rows = [{"raw": entry, "resolved": str(Path(entry or ".").resolve())} for entry in entries]
    filtered = [row["raw"] for row in rows if row["resolved"] not in own_set]
    fallback = {"sys_path": [resolved_dir, resolved_proj, *filtered], "dropped_count": len(rows) - len(filtered)}
    return _exact_unittest_policy(
        "unittest-result-sys-path-filter",
        {"mode": "sys_path", "directory": resolved_dir, "project": resolved_proj, "entries": rows, "own_dirs": own_dirs},
        fallback,
    )["sys_path"]


def _plan_report_request_policy(event_count: int, selectors: list[str], raw_wire_bytes: int) -> dict[str, Any]:
    if event_count > _MAX_REPORT_EVENTS:
        fallback = {"decision": "decline", "reason": "excess_events"}
    elif len(selectors) > 64:
        fallback = {"decision": "decline", "reason": "excess_selectors"}
    elif any(type(name) is not str for name in selectors):
        fallback = {"decision": "decline", "reason": "invalid_selector"}
    elif any(len(name) > 240 for name in selectors):
        fallback = {"decision": "decline", "reason": "selector_too_long"}
    elif raw_wire_bytes <= _MAX_REPORT_BYTES:
        fallback = {"decision": "direct", "reason": None}
    else:
        fallback = {"decision": "prefix_compress", "reason": "wire_exceeds_max_bytes"}
    return _exact_unittest_policy("unittest-result-sys-path-filter", {
        "mode": "request_plan", "event_count": event_count, "selectors": list(selectors),
        "raw_wire_bytes": raw_wire_bytes, "max_events": _MAX_REPORT_EVENTS, "max_bytes": _MAX_REPORT_BYTES,
    }, fallback)


def _project_events_python(events: list[tuple[bool, str]], selected_names: list[str]) -> tuple[list[str], list[str], list[str], list[str], bool]:
    selected = set(selected_names)
    ids: tuple[list[str], list[str]] = ([], [])
    labels: tuple[set[str], set[str]] = (set(), set())
    size, complete = 0, True
    for passed, value in events:
        idx = 0 if passed else 1
        if selected:
            if value in selected:
                labels[idx].add(value)
            labels[idx].update(value[:i] for i, ch in enumerate(value) if ch == "." and value[:i] in selected)
        length = len(value.encode("utf-8"))
        if length > 512 or size + length > 65536 or len(ids[idx]) >= 1024:
            complete = False
        else:
            ids[idx].append(value)
            size += length
    return ids[0], ids[1], sorted(labels[0]), sorted(labels[1]), complete


def _evaluate_verdict_policy(
    tests_run: int, was_successful: bool, skipped_methods: int, skip_events: int,
    expected_failures: int, passed_count: int, selected_names: list[str], events: list[tuple[bool, str]],
) -> dict[str, Any]:
    executed = tests_run - skipped_methods - expected_failures
    passed_ids, failed_ids, passed_sel, failed_sel, complete = _project_events_python(events, selected_names)
    fallback = {
        "executed": executed,
        "exit_code": 0 if was_successful else 1,
        "receipt": {
            "tests_run": tests_run, "successful": was_successful and executed > 0,
            "passed_ids": passed_ids, "failed_ids": failed_ids,
            "passed_selectors": passed_sel, "failed_selectors": failed_sel,
            "ids_complete": complete, "passed_count": passed_count, "skip_events": skip_events,
        },
    }
    return _exact_unittest_policy("unittest-result-verdict", {
        "tests_run": tests_run, "was_successful": was_successful, "skipped_methods": skipped_methods,
        "skip_events": skip_events, "expected_failures": expected_failures, "passed_count": passed_count,
        "selected_names": list(selected_names), "events": [[bool(p), v] for p, v in events],
    }, fallback)


def _evaluate_bound_report_policy(
    report: Any, tests_run: int, was_successful: bool, skipped_methods: int, skip_events: int,
    expected_failures: int, passed_count: int, selected_names: list[str], events: list[tuple[bool, str]],
) -> dict[str, Any]:
    keys = {"successful", "passed_ids", "failed_ids", "passed_selectors",
            "failed_selectors", "ids_complete", "passed_count", "skip_events"}
    executed = tests_run - skipped_methods - expected_failures
    p_ids, f_ids, p_sel, f_sel, complete = _project_events_python(events, selected_names)
    reason: str | None = None
    if type(report) is not dict:
        reason = "report_not_object"
    elif set(report) != keys:
        reason = "invalid_report_keys"
    elif report["successful"] is not (was_successful and executed > 0):
        reason = "successful_mismatch"
    elif type(report["passed_count"]) is not int or report["passed_count"] != passed_count:
        reason = "passed_count_mismatch"
    elif type(report["skip_events"]) is not int or report["skip_events"] != skip_events:
        reason = "skip_events_mismatch"
    elif report["ids_complete"] is not complete:
        reason = "ids_complete_mismatch"
    elif report["passed_ids"] != p_ids:
        reason = "passed_ids_mismatch"
    elif report["failed_ids"] != f_ids:
        reason = "failed_ids_mismatch"
    elif report["passed_selectors"] != p_sel:
        reason = "passed_selectors_mismatch"
    elif report["failed_selectors"] != f_sel:
        reason = "failed_selectors_mismatch"
    fallback = {"bound": reason is None, "mismatch_reason": reason}
    return _exact_unittest_policy("unittest-result-bound-report", {
        "report": report, "tests_run": tests_run, "was_successful": was_successful,
        "skipped_methods": skipped_methods, "skip_events": skip_events,
        "expected_failures": expected_failures, "passed_count": passed_count,
        "selected_names": list(selected_names), "events": [[bool(p), v] for p, v in events],
    }, fallback)


def _report_command():
    if os.environ.get("MORU_LAUNCHER_BACKEND", "auto") not in {"auto", "rust"}:
        return None
    try:
        launcher = Path.home() / ".moru/bin/moru-hook"
        binary = launcher.with_name("moru-hook-native")
        if binary.is_file():
            return [str(binary), str(launcher), "--smoke-hook-suite", "--unittest-report"]
    except (OSError, RuntimeError):
        return None
    return None


class _ProofResult(unittest.TextTestResult):
    def __init__(self, *args, selected_names=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.current_test = None
        self.skipped_methods = 0
        self.passed_count = 0
        self.passed_ids = []
        self.failed_ids = []
        self.recorded_id_bytes = 0
        self.ids_complete = True
        self.selected_names = selected_names
        self.passed_selectors, self.failed_selectors = set(), set()
        self.report_command = _report_command()
        self.events = [] if self.report_command else None
        self.event_chars = 0

    def _record_id(self, target, test):
        value = test.id()
        if self.events is not None:
            # A declined or oversized report can replay only the evidence;
            # unittest itself must always execute exactly once.
            # Each character costs at least one byte. Bound retained strings
            # here, then check the exact encoded request including selectors.
            if (len(self.events) < _MAX_REPORT_EVENTS and type(value) is str and len(value) <= 512
                    and self.event_chars + len(value) <= _MAX_REPORT_BYTES):
                self.event_chars += len(value)
                self.events.append((target is self.passed_ids, value))
                return
            self._replay_events()
        self._record_value(target, value)

    def _replay_events(self):
        for passed, value in self.events:
            self._record_value(self.passed_ids if passed else self.failed_ids, value)
        self.events = None

    def _record_value(self, target, value):
        observed = self.passed_selectors if target is self.passed_ids else self.failed_selectors
        observed.update(name for name in self.selected_names if value == name or value.startswith(name + '.'))
        size = len(value.encode('utf-8'))
        if size > 512 or self.recorded_id_bytes + size > 65536 or len(target) >= 1024:
            self.ids_complete = False
        else:
            target.append(value)
            self.recorded_id_bytes += size

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed_count += 1
        self._record_id(self.passed_ids, test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record_id(self.failed_ids, test)

    def addError(self, test, err):
        super().addError(test, err)
        self._record_id(self.failed_ids, test)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._record_id(self.failed_ids, test)

    def startTest(self, test):
        super().startTest(test)
        self.current_test = test

    def stopTest(self, test):
        super().stopTest(test)
        self.current_test = None

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        # Skipped subtests are separate objects, not skipped whole methods.
        if test is self.current_test:
            self.skipped_methods += 1


def _without_moru_scripts(entries: list[str]) -> list[str]:
    """Drop Moru's own script directories from the project's import path.

    Python puts this runner's directory first, so a project test importing a
    module the project lacks would otherwise import Moru's same-named module
    and could pass against the wrong code. The runner needs only the standard
    library, already imported above.
    """
    scripts = Path(__file__).resolve().parent
    own = {scripts, scripts / "support"}
    return [entry for entry in entries if Path(entry or ".").resolve() not in own]


def _bound_report(report, result):
    if type(report) is not dict or set(report) != {
        "successful", "passed_ids", "failed_ids", "passed_selectors",
        "failed_selectors", "ids_complete", "passed_count", "skip_events",
    }:
        return False
    executed = result.testsRun - result.skipped_methods - len(result.expectedFailures)
    if (report["successful"] is not (result.wasSuccessful() and executed > 0)
            or type(report["passed_count"]) is not int or report["passed_count"] != result.passed_count
            or type(report["skip_events"]) is not int or report["skip_events"] != len(result.skipped)):
        return False
    selected = set(result.selected_names)
    ids, labels = ([], []), (set(), set())
    size, complete = 0, True
    for passed, value in result.events:
        index = 0 if passed else 1
        if selected:
            if value in selected:
                labels[index].add(value)
            labels[index].update(value[:i] for i, char in enumerate(value)
                                 if char == "." and value[:i] in selected)
        length = len(value.encode("utf-8"))
        if length > 512 or size + length > 65536 or len(ids[index]) >= 1024:
            complete = False
        else:
            ids[index].append(value)
            size += length
    return (report["ids_complete"] is complete
            and all(report[prefix + "_ids"] == ids[i]
                    and report[prefix + "_selectors"] == sorted(labels[i])
                    for i, prefix in enumerate(("passed", "failed"))))


def _encode_request(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _bounded_selectors(names):
    return (type(names) in (list, tuple) and len(names) <= 64
            and all(type(name) is str and len(name) <= 240 for name in names))


def _report_request(result):
    names = result.selected_names
    if len(result.events) > _MAX_REPORT_EVENTS or not _bounded_selectors(names):
        return None
    try:
        payload = {
            "tests_run": result.testsRun, "successful": result.wasSuccessful(),
            "skipped_methods": result.skipped_methods, "skip_events": len(result.skipped),
            "expected_failures": len(result.expectedFailures),
            "selectors": names, "events": result.events,
        }
        request = _encode_request(payload)
        if len(request) <= _MAX_REPORT_BYTES:
            return request

        # Only oversized requests need the prefix table. Keep original IDs in
        # result.events for independent reply checks and older runner fallback.
        prefixes, events = {}, []
        for passed, value in result.events:
            module, dot, method = value.rpartition(".")
            index = prefixes.setdefault(module + dot, len(prefixes))
            events.append((passed, index, method))
        if len(prefixes) == len(events) or not any(prefixes):
            return None
        request = _encode_request({**payload, "prefixes": list(prefixes), "events": events})
    except (ValueError, TypeError, RecursionError):
        return None
    return request if len(request) <= _MAX_REPORT_BYTES else None


def _receipt_evidence(result):
    # With no ID events, selector attribution is empty. Replace the full
    # report request with counts alone, without retrying a declined probe.
    empty = result.events == [] and result.passed_count == 0 and _bounded_selectors(result.selected_names)
    if result.events is not None and not empty:
        if (request := _report_request(result)) is not None:
            try:
                run = subprocess.run(
                    result.report_command, input=request, capture_output=True, timeout=5,
                    env={**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[1])},
                )
                if run.returncode == 0 and not run.stderr:
                    report = json.loads(run.stdout)
                    if _bound_report(report, result):
                        return report
            except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
                pass
        result._replay_events()
    executed = result.testsRun - result.skipped_methods - len(result.expectedFailures)
    ok = result.wasSuccessful()
    receipt = {
        "successful": ok and executed > 0,
        "passed_ids": result.passed_ids, "failed_ids": result.failed_ids,
        "passed_selectors": sorted(result.passed_selectors),
        "failed_selectors": sorted(result.failed_selectors),
        "ids_complete": result.ids_complete, "passed_count": result.passed_count,
        "skip_events": len(result.skipped),
    }
    if not empty:
        return receipt
    return _exact_unittest_policy("unittest-empty-receipt", {
        "tests_run": result.testsRun, "skipped_methods": result.skipped_methods,
        "expected_failures": len(result.expectedFailures), "skip_events": len(result.skipped),
        "was_successful": ok,
    }, receipt)


def _run_outcome(result):
    """Separate unittest's process status from evidence of completed methods."""
    ok = result.wasSuccessful()
    skipped = result.skipped_methods
    expected_failures = len(result.expectedFailures)
    executed = result.testsRun - skipped - expected_failures
    fallback = {"executed": executed, "successful": ok and executed > 0,
                "exit_code": 0 if ok else 1}
    # Avoid an extra process for ordinary passing suites.
    if ok and executed > 0 and not skipped and not expected_failures:
        return fallback
    return _exact_unittest_policy("unittest-run-outcome", {
        "runner_ok": ok, "tests_run": result.testsRun,
        "skipped_methods": skipped, "expected_failures": expected_failures,
    }, fallback)


def main() -> int:
    # A loop parent records this process group before releasing project code.
    # Parent death before admission closes the pipe and cannot start tests.
    if os.environ.pop("MORU_UNITTEST_ADMISSION", None) == "1":
        if sys.stdin.buffer.read(1) != b"\x01":
            return 125
        # Preserve the selected interpreter's normal startup/environment, now
        # inside the admitted PID and group. The isolated bootstrap loaded no
        # project-controlled interpreter or startup hooks before this point.
        os.execv(sys.argv[1], sys.argv[1:])
    from agent_unittest_selection import UnittestSelection
    _validate_cli_policy(sys.argv[1:])
    project, directory, pattern, receipt = sys.argv[1:5]
    sys.path[:] = _build_isolated_sys_path(project, directory, list(sys.path))
    suite = (UnittestSelection.load(Path(directory), pattern) if pattern.startswith(UnittestSelection.PREFIX)
             else unittest.defaultTestLoader.discover(start_dir=directory, pattern=pattern))
    selected = json.loads(pattern[len(UnittestSelection.PREFIX):]) if pattern.startswith(UnittestSelection.PREFIX) else []
    result = unittest.TextTestRunner(resultclass=lambda *a, **kw:
        _ProofResult(*a, selected_names=selected, **kw)).run(suite)
    report = _receipt_evidence(result)
    outcome = _run_outcome(result)
    report["successful"] = outcome["successful"]
    Path(receipt).write_text(
        json.dumps({"tests_run": result.testsRun, **report}),
        encoding="utf-8",
    )
    return outcome["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
