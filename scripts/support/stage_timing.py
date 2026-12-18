"""Where a hook's wall-clock went, recorded as stage names and numbers.

Owner: the hook timing boundary.
Allowed imports: standard-library timing and JSON, and the isolated probe
transport for prepared stage enums and integer milliseconds.
Forbidden imports: anything that could tempt a stage to record what it was
working on -- this module stores durations, never content.
Callers/tests: the lifecycle hooks and their shared result writer; coverage
lives in ``tests/test_support_stage_timing.py``.
Verification: run that module's accumulation, naming and payload tests.

Local checks measure under a second while whole tasks run for minutes, so the
cost is somewhere other than the checks -- but nothing recorded where, and a
plan built on a guess is how the last round of tuning started. Recording is
the step that makes the next reduction an argument from evidence.

The store is process-global on purpose: one hook invocation is one process,
so a stage does not have to be threaded through call chains that have no
other reason to know about timing. That keeps this change small enough to
land without touching the logic it measures.

Only a stage name and a duration are kept. No path, request, command, or
output goes in, which is what lets the numbers be written into evidence the
protocol already treats as content-free.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:  # `Path` is only ever a value the caller hands us.
    from pathlib import Path


_PROCESS_START = time.monotonic()
_STAGES: dict[str, float] = {}
_SINK: "Path | None" = None
_HOOKS_BEGUN = 0


def set_timing_sink(path: "Path | None") -> None:
    """Name the file this process should append its timings to.

    Recording them into the hook result was not enough: that record is
    written only when a caller passes an output path, and the lifecycle's
    own review and finish invocations do not. The measurement existed and
    landed nowhere, which is the same as not measuring.

    The sink is a run-local file, so the numbers sit beside the evidence
    they describe and inherit its Git-ignored boundary.

    Only the hook CLI may name one, and only for itself. Naming it from the
    function that resolves an evidence path made every caller a recorder,
    including a test process resolving paths against the real repository:
    live runs collected 22-27 second records for hooks nobody invoked, and
    the numbers were read as a performance finding.
    """

    global _SINK
    _SINK = path


def timing_sink() -> "Path | None":
    return _SINK


def append_recorded_stages(hook: str, status: str) -> None:
    """Append one line of names and durations, if a sink was named.

    Appended rather than replaced: one run holds several hooks, and the
    question the numbers answer -- where a lifecycle spent its time -- needs
    all of them.
    """

    if not _SINK:
        return
    # A hook that named no stage is not a free hook: `gate-batch` spends
    # seconds before it validates anything, and a lifecycle's wall clock is
    # only accountable if every process in it reports its own total.
    timings = recorded_stages() or {"hook_total": _hook_total_ms()}
    from datetime import datetime, timezone

    header = {
        "hook": hook,
        "status": status,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    line = _timing_line(header, timings)
    try:
        _SINK.parent.mkdir(parents=True, exist_ok=True)
        with _SINK.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except OSError:
        # Measurement must never be the reason a hook fails.
        return


# Only literal stage names from the runtime may cross the probe boundary.
_STAGE_NAMES = frozenset({
    "doc_graph_build", "doc_search", "finish_check", "git_status", "hook_total",
    "lesson_summary", "preflight", "required_docs", "review_attestation",
    "review_reuse_lookup", "review_snapshot", "review_structure", "vibeguard",
    "vibeguard_capability", "wikimap_index", "wikimap_search", "workflow_validate",
})


def _timing_line(header: dict[str, str], timings: dict[str, int]) -> str:
    if timings.keys() <= _STAGE_NAMES and all(0 <= value <= 2**53 - 1 for value in timings.values()):
        from support.native_probe_transport import NativeProbe

        reply = NativeProbe.request("--completion-probe", "stage-timing-json", {"timings": timings})
        encoded = reply.get("encoded") if reply else None
        if isinstance(encoded, str) and len(encoded) <= 1024 and "\n" not in encoded and "\r" not in encoded:
            try:
                if json.loads(encoded) == timings:
                    # Sorted header keys precede "timings" in the existing JSONL format.
                    return json.dumps(header, sort_keys=True)[:-1] + ', "timings": ' + encoded + "}"
            except ValueError:
                pass
    return json.dumps({**header, "timings": timings}, sort_keys=True)


@contextmanager
def stage(name: str) -> Iterator[None]:
    """Accumulate the time spent inside this block under ``name``.

    Accumulated rather than assigned: a stage that runs twice in one hook --
    the same status check before and after a review -- is one cost to the
    person waiting, and reporting only the second occurrence would understate
    it.
    """

    started = time.monotonic()
    try:
        yield
    finally:
        _STAGES[name] = _STAGES.get(name, 0.0) + (time.monotonic() - started)


def recorded_stages() -> dict[str, int]:
    """Return whole milliseconds per stage, plus the process total."""

    if not _STAGES:
        return {}
    timings = {name: round(seconds * 1000) for name, seconds in _STAGES.items()}
    timings["hook_total"] = _hook_total_ms()
    return timings


def _hook_total_ms() -> int:
    """Milliseconds since this module was imported, which starts a hook."""

    return round((time.monotonic() - _PROCESS_START) * 1000)


def begin_hook() -> None:
    """Start one hook's clock.

    The first hook of a process keeps the import time as its start. A later one
    in the same process (a test run, a batched caller) restarts the clock and
    stages; without that its total was the whole process lifetime, and 500
    second test runs were read as 500 second gates.
    """

    global _HOOKS_BEGUN, _PROCESS_START, _SINK
    if _HOOKS_BEGUN:
        _PROCESS_START = time.monotonic()
        _STAGES.clear()
        _SINK = None
    _HOOKS_BEGUN += 1


def reset_stages() -> None:
    """Clear the store and the sink; for tests, which run many hooks here."""

    global _SINK
    _STAGES.clear()
    _SINK = None
