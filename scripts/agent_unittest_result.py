"""Run unittest discovery and write its result to a separate local receipt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

_MAX_REPORT_EVENTS = 4096
_MAX_REPORT_BYTES = 256 * 1024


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
    def __init__(self, *args, selected_names=(), native_report=True, **kwargs):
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
        self.report_command = _report_command() if native_report else None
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


def _report_request(result):
    names = result.selected_names
    if (len(result.events) > _MAX_REPORT_EVENTS or type(names) not in (list, tuple) or len(names) > 64
            or any(type(name) is not str or len(name) > 240 for name in names)):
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
    if result.events is not None:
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
    return {"successful": result.wasSuccessful() and executed > 0,
            "passed_ids": result.passed_ids, "failed_ids": result.failed_ids,
            "passed_selectors": sorted(result.passed_selectors),
            "failed_selectors": sorted(result.failed_selectors),
            "ids_complete": result.ids_complete, "passed_count": result.passed_count,
            "skip_events": len(result.skipped)}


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
    project, directory, pattern, receipt = sys.argv[1:5]
    local_receipt = sys.argv[5:] == ["--local-receipt"]
    if local_receipt:
        sys.argv.pop()
    sys.path[:] = [str(Path(directory).resolve()), str(Path(project).resolve()), *_without_moru_scripts(sys.path)]
    if pattern.startswith(UnittestSelection.PREFIX):
        suite = UnittestSelection.load(Path(directory), pattern, use_native=not local_receipt)
    else:
        suite = unittest.defaultTestLoader.discover(start_dir=directory, pattern=pattern)
    selected = json.loads(pattern[len(UnittestSelection.PREFIX):]) if pattern.startswith(UnittestSelection.PREFIX) else []
    result = unittest.TextTestRunner(resultclass=lambda *a, **kw:
        _ProofResult(*a, selected_names=selected, native_report=not local_receipt, **kw)).run(suite)
    report = _receipt_evidence(result)
    Path(receipt).write_text(
        json.dumps({"tests_run": result.testsRun, **report}),
        encoding="utf-8",
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
