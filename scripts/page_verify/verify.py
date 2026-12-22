#!/usr/bin/env python3
"""Independent page verification: derive a checklist from the request, observe, judge.

The model that built a page is the worst witness that the page works: its tests
repeat its own assumptions and a green build proves nothing about motion, state
or framing. This module turns the user's request into observable acceptance
items, has ``observe.mjs`` watch the built page in a real browser, and has a
separate judge rule on each item from that evidence alone.

Verdicts are ``pass`` or ``fail``. An item that could not be confirmed is a ``fail``
with ``basis`` ``unverified`` so it is reported transparently; a ``fail`` that a
step or a line of code contradicts has ``basis`` ``contradicted``. (The judges
themselves may still answer ``unobserved``; ``finalize`` turns that into a fail.)
Only contradicted failures block a run or exit 1; unverified-only items are
reported without blocking.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from support.native_probe_transport import NativeProbe  # noqa: E402

# The names below are re-exported: the stop-time hook, the judge service and the tests reach them through `verify`.
from verify_backend import (  # noqa: E402,F401
    api_key, backend, can_judge, chat, codex_available, judge_configured, judge_settings, paid_calls_allowed,
    require_backend, require_paid_calls)
from verify_checklist import GENERIC_ITEMS, DERIVE_PROMPT, derive_checklist, ensure_menu_items  # noqa: E402,F401
from verify_evidence import (  # noqa: E402,F401
    _floor_failure_ids, _floor_payload, _floor_reference, can_observe, find_dist, floor_results, invisible_blockers, native_basic_round, native_flags, native_projection,
    native_finalized, native_rows, native_verdict_fields, observe, observe_mobile, observe_with_mobile,
    project_fingerprint, settle_input_items, _round_roles, _round_masks, _blocked_round, _verdict_blockers,
    _capture_masks, _pointer_groups)
from verify_judging import (  # noqa: E402,F401
    CODE_JUDGE_PROMPT, collect_source, combine, judge, judge_code, judge_loaded, load_images, select_steps,
    timeline_text, _judge_code_into)


# host.docker.internal is how a container reaches a service its host keeps on loopback.
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "host.docker.internal"}


def remote_call(path: str, payload: dict) -> dict:
    """Ask a judge service instead of calling a model here, so the key never enters this process."""

    base = os.environ["MORU_VERIFY_JUDGE_URL"].rstrip("/")
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS):
        raise RuntimeError("MORU_VERIFY_JUDGE_URL must be https, or http on a loopback or container-host name")
    request = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ.get("MORU_VERIFY_JUDGE_TOKEN", "")})
    with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 - operator-configured URL
        return json.load(response)


def derive_any(request: str) -> list[dict]:
    if os.environ.get("MORU_VERIFY_JUDGE_URL"):
        return remote_call("/derive", {"request": request})["items"]
    return derive_checklist(request)


def judge_any(items: list[dict], evidence_dir: Path, source: str = "") -> list[dict]:
    if not os.environ.get("MORU_VERIFY_JUDGE_URL"):
        return _judge_code_into(judge(items, evidence_dir), items, source, ask=chat)
    evidence = json.loads((evidence_dir / "observations.json").read_text(encoding="utf-8"))
    return remote_call("/judge", {"items": items, "evidence": evidence, "source": source,
                                  "images": load_images(evidence_dir, evidence)})["results"]


def blocking_failures(results: list[dict]) -> list[dict]:
    """Failures contradicted by observed evidence (excludes unverified/unchecked items)."""

    if 0 < len(results) <= 4096 and NativeProbe.available():
        positions = None
        if len(results) > 1024:
            # Only three basis classes affect blocking. Never send arbitrary
            # labels or reasons when a few repeated classes cover the round.
            classes = {}
            positions = []
            for row in results:
                fail = row.get("verdict") == "fail"
                basis = row.get("basis") if fail and row.get("basis") in {"unverified", "unchecked"} else None
                positions.append(classes.setdefault((fail, basis), len(classes)))
            rows = [{"verdict": "fail" if fail else "pass", "basis": basis} for fail, basis in classes]
        else:
            rows = [{"verdict": row.get("verdict"), "basis": row.get("basis")} for row in results]
        flags = native_flags("page-verify-blocking-flags", {"results": rows}, len(rows))
        if flags is not None and all(flag == _blocks_feedback(row) for row, flag in zip(rows, flags)):
            if positions is not None:
                return [row for row, i in zip(results, positions) if flags[i]]
            return [row for row, blocking in zip(results, flags) if blocking]
    return [row for row in results if _blocks_feedback(row)]


def _blocks_feedback(row: dict) -> bool:
    return row.get("verdict") == "fail" and row.get("basis") not in {"unverified", "unchecked"}


def _unverified_plan(results: list[dict]) -> tuple[list[int], bool]:
    """Plan disclosure and CLI failure using only bounded verdict categories."""
    if 0 < len(results) <= 4096 and NativeProbe.available():
        rows = [[row.get("verdict") == "fail", row.get("basis") == "unverified"] for row in results]
        native = NativeProbe.request("--completion-probe", "page-verify-unverified-plan", {"rows": rows})
        if isinstance(native, dict) and set(native) == {"indices", "all_unverified"}:
            indices = native["indices"]
            all_unverified = native["all_unverified"]
            if (type(indices) is list
                    and indices == [i for i, pair in enumerate(rows) if all(pair)]
                    and all(type(index) is int and 0 <= index < len(results) for index in indices)
                    and all(left < right for left, right in zip(indices, indices[1:]))
                    and type(all_unverified) is bool
                    and all_unverified == (len(indices) == len(results))):
                return indices, all_unverified
    indices = [
        index for index, row in enumerate(results)
        if row.get("verdict") == "fail" and row.get("basis") == "unverified"
    ]
    return indices, bool(results) and len(indices) == len(results)


def unverified_items(results: list[dict]) -> list[dict]:
    """Items that could not be confirmed and should be reported without blocking."""
    indices, _ = _unverified_plan(results)
    return [results[index] for index in indices]


def observer_error_reason(results: list[dict]) -> str:
    """Return the observer failure detail if items were unverified due to an observer error."""

    available = 0 < len(results) <= 4096 and NativeProbe.available()
    if (available
            and all(type(row.get("reason")) in (str, int, float, bool, type(None)) for row in results)
            and (len(results) > 1024 or any(type(row.get("reason")) not in (str, type(None)) for row in results)
                 or sum(len(row.get("reason") or "") for row in results) > 16_384)):
        signals = [[row.get("verdict") == "fail", row.get("basis") == "unverified",
                    type(row.get("reason")) is str and "observer failed:" in row["reason"]] for row in results]
        native = NativeProbe.request("--completion-probe", "page-verify-observer-error", {"signals": signals})
        if type(native) is dict and set(native) == {"index"}:
            index = native["index"]
            if (type(index) is int and 0 <= index <= len(results)
                    and not any(map(all, signals[:index]))
                    and (index == len(results) or all(signals[index]))):
                return "" if index == len(results) else results[index]["reason"]
    elif available:
        native = NativeProbe.request("--completion-probe", "page-verify-observer-error", {
            "results": [{key: row.get(key) for key in ("verdict", "basis", "reason")} for row in results],
        })
        if isinstance(native, dict) and set(native) == {"reason"} and type(native["reason"]) is str:
            candidate = native["reason"]
            eligible = (r.get("reason") for r in results if r.get("verdict") == "fail"
                        and r.get("basis") == "unverified")
            if candidate == next((v for v in eligible if "observer failed:" in str(v or "")), ""):
                return candidate
    for r in results:
        if r.get("verdict") == "fail" and r.get("basis") == "unverified":
            reason = str(r.get("reason") or "")
            if "observer failed:" in reason:
                return reason
    return ""


def _disclosure_report(results):
    """Bind a complete disclosure to source positions without transmitting the literals."""
    signals = [[row.get("verdict") == "fail", row.get("basis") == "unverified"] for row in results]
    expected = [i for i, pair in enumerate(signals) if all(pair)]
    fields = ["0"] * len(results)
    for i in expected:
        fields[i] = str(int("claim" in results[i]) + 2 * ("reason" in results[i]))
    reply = NativeProbe.request("--completion-probe", "page-verify-unverified-plan", {
        "disclosure": signals, "presence": "".join(fields),
    })
    if (type(reply) is not dict or set(reply) != {"indices", "text"}
            or type(reply["indices"]) is not list or reply["indices"] != expected
            or any(type(i) is not int for i in reply["indices"]) or type(reply["text"]) is not str):
        return None
    return _bind_disclosure(reply["text"], results, expected, fields)


def _bind_disclosure(text, results, indices, fields=None):
    if not indices:
        return "" if text == "" else None
    lines = text.split("\n")
    if (len(lines) != len(indices) + 2 or lines[0] != "Reported unverified items (not blocking):"
            or lines[-1] != "Do not claim these items passed; state them plainly as unverified in your final report."):
        return None
    templates = ("- \0:  (unverified)", "- \0: \0 (unverified)", "- \0:  (\0)", "- \0: \0 (\0)")
    literals = []
    for i, line in zip(indices, lines[1:-1]):
        mask = 3 if fields is None else int(fields[i])
        if line != templates[mask]:
            return None
        row = results[i]
        literals.append(row["id"])
        if mask & 1:
            literals.append(row.get("claim", ""))
        if mask & 2:
            literals.append(row["reason"])
    # The entire format string is checked above. Braces, newlines and NUL
    # characters in local strings are inserted only after parsing the slots.
    return text.replace("\0", "{}").format(*literals)


def reported_unverified_text(results: list[dict]) -> str:
    """Human-readable non-blocking summary of items that could not be confirmed."""

    items = [row for row in results if row.get("verdict") == "fail" and row.get("basis") == "unverified"]
    if 0 < len(items) <= 4096 and NativeProbe.available():
        rows = [
            {"id": row["id"], "claim": row.get("claim", ""), "reason": row.get("reason", "unverified")}
            for row in items
        ]
        if all(type(value) is str for row in rows for value in row.values()):
            # Charge the expanded report, even for repeated reasons. At most
            # twelve JSON bytes per character plus the fixed row structure.
            if (type(results) in (list, tuple) and len(results) <= 4096
                    and sum(64 + 12 * sum(map(len, row.values())) for row in rows) > 1024 * 1024
                    and all(type(row) is dict for row in results)):
                report = _disclosure_report(results)
                return report if report is not None else _format_unverified_items(items)
            literals = {}
            extended = len(items) > 1024
            for index, row in enumerate(rows):
                reason = row["reason"]
                if len(reason) >= 64 and literals.setdefault(reason, index) != index:
                    row["reason_ref"] = literals[reason]
                    extended = True
                    del row["reason"]
            native = NativeProbe.request("--completion-probe", "page-verify-unverified-plan", {
                "report_rows": rows,
            })
            if (isinstance(native, dict) and set(native) == {"text"}
                    and type(native["text"]) is str and native["text"]):
                text = native["text"]
                if not extended:
                    return text
                if (text.startswith("Reported unverified items (not blocking):\n")
                        and text.endswith("\nDo not claim these items passed; state them plainly as unverified in your final report.")
                        and text.count("\n- ") >= len(items)):
                    return text
    return _format_unverified_items(items)


def _format_unverified_items(items: list[dict]) -> str:
    if not items:
        return ""
    lines = [
        f"- {r['id']}: {r.get('claim', '')} ({r.get('reason', 'unverified')})".strip()
        for r in items
    ]
    return (
        "Reported unverified items (not blocking):\n"
        + "\n".join(lines)
        + "\nDo not claim these items passed; state them plainly as unverified in your final report."
    )


def _feedback_rows(results):
    """Keep pass details and unrelated checklist metadata out of feedback."""
    rows = []
    for item in results:
        if type(item) is not dict or type(item.get("verdict")) is not str:
            return None
        if item["verdict"] != "fail":
            continue
        row = {key: item[key] for key in ("id", "verdict", "basis") if key in item}
        if row.get("basis") != "unchecked":
            if type(item.get("claim")) is not str or type(item.get("reason")) is not str:
                return None
            row["claim"] = item["claim"]
            row["reason"] = item["reason"]
        rows.append(row)
    return rows


_FEEDBACK_FRAMES = {
    "retry": (
        "An independent check of the finished page in a real browser, against criteria derived from the original "
        "request, found these items failing:",
        "Not checked yet because a basic check failed",
        "Fix the cause of each failing item in the project, rebuild so the built output reflects the fix, and "
        "say in your final report what you changed and what you could not verify.",
    ),
    "final": (
        "The independent check run after your fix still reports these items failing:",
        "Not checked because a basic check was still failing",
        "Do not call the page complete. State these plainly in your final report as not fixed, with what you "
        "tried and what you could not verify.",
    ),
}


def _bind_feedback(native, rows, bases, mode):
    """Check the complete slot grammar before substituting arbitrary local literals once."""
    if type(native) is not dict:
        return None
    skipped = [row["id"] for row, basis in zip(rows, bases) if basis == "unchecked"]
    if mode:
        if set(native) != {"text"} or type(native["text"]) is not str:
            return None
        if None not in bases:
            return native if not native["text"] else None
        head, note, end = _FEEDBACK_FRAMES[mode]
        parts = native["text"].split("\n")
        if len(parts) < 3 or parts[0] != head or parts[-1] != end:
            return None
        if skipped and parts[-2] != note + ": " + ", ".join(["\0"] * len(skipped)) + ".":
            return None
        lines = parts[1:-2] if skipped else parts[1:-1]
    else:
        if set(native) != {"lines", "unchecked"} or native["unchecked"] != ["\0"] * len(skipped):
            return None
        lines = native["lines"]
    if type(lines) is not list or len(lines) + len(skipped) != len(rows):
        return None
    values = []
    for row, basis in zip(rows, bases):
        if basis == "unchecked":
            continue
        expected = ("- \0: \0 Could not be confirmed (\0); report this as unverified rather than claiming it passed."
                    if basis == "unverified" else "- \0: \0 Observed: \0")
        if lines[len(values)] != expected:
            return None
        values.append((row["id"], row["claim"], row["reason"]))
    if mode:
        literals = [text for triple in values for text in triple] + skipped
        return {"text": native["text"].replace("\0", "{}").format(*literals)}
    return {"lines": [line.replace("\0", "{}").format(*args) for line, args in zip(lines, values)],
            "unchecked": skipped}


def _request_feedback(rows, mode=None):
    # Charge repeated output even when its wire representation is a short reference.
    size = 0
    for row in rows:
        if type(row.get("id")) is not str or type(row.get("basis")) not in (str, type(None)):
            return None
        size += len(row["id"]) + len(row.get("basis") or "") + len(row.get("claim", ""))
        size += len(row.get("reason", ""))
    payload = {"message": mode} if mode else {}
    if len(rows) <= 4096 and (len(rows) > 1024 or size > 64_000):
        bases = [r.get("basis") if r.get("basis") in ("unchecked", "unverified") else None for r in rows]
        payload["bases"] = bases
        native = NativeProbe.request("--completion-probe", "page-verify-failure-lines", payload)
        return _bind_feedback(native, rows, bases, mode)
    # Only the literal protocol needs to intern long reasons. These rows are
    # private projections, never the original checklist dictionaries.
    first = {}
    for i, row in enumerate(rows):
        reason = row.get("reason", "")
        if len(reason) >= 64 and (origin := first.setdefault(reason, i)) != i:
            row["reason_ref"] = origin
            del row["reason"]
    payload["results"] = rows
    return NativeProbe.request("--completion-probe", "page-verify-failure-lines", payload)


def failing_lines(results: list[dict]) -> tuple[list[str], list[str]]:
    """Failing items as fix lines, and the ids that were never checked because a basic check failed."""

    if results and NativeProbe.available() and (rows := _feedback_rows(results)):
        native = _request_feedback(rows)
        if isinstance(native, dict) and set(native) == {"lines", "unchecked"} and all(
            type(values) is list and all(type(line) is str for line in values)
            for values in native.values()
        ) and len(native["lines"]) + len(native["unchecked"]) == len(rows):
            return native["lines"], native["unchecked"]
    return _reference_failing_lines(results)


def _reference_failing_lines(results: list[dict]) -> tuple[list[str], list[str]]:
    lines, unchecked = [], []
    for r in results:
        if r["verdict"] != "fail":
            continue
        if r.get("basis") == "unchecked":
            unchecked.append(r["id"])
        elif r.get("basis") == "unverified":
            lines.append(f"- {r['id']}: {r['claim']} Could not be confirmed ({r['reason']}); report this as "
                         "unverified rather than claiming it passed.")
        else:
            lines.append(f"- {r['id']}: {r['claim']} Observed: {r['reason']}")
    return lines, unchecked


def feedback_text(results: list[dict]) -> str:
    """The message that sends contradicted failures back to the model, or "" when none are blocking."""

    return _verifier_message(results, "retry")


def remaining_text(results: list[dict]) -> str:
    """The message for the last check: blocking failures that remain are to be reported, not hidden.

    No further fix is asked for. The aim is an honest final report, so the reader is not told the
    page is complete when the independent check still found it failing.
    """

    return _verifier_message(results, "final")


def _verifier_message(results: list[dict], mode: str) -> str:
    if results and NativeProbe.available() and (rows := _feedback_rows(results)):
        native = _request_feedback(rows, mode)
        if (isinstance(native, dict) and set(native) == {"text"} and type(native["text"]) is str
                and bool(native["text"]) == any(_blocks_feedback(row) for row in rows)):
            return native["text"]
    if not sum(_blocks_feedback(row) for row in results):
        return ""
    lines, unchecked = _reference_failing_lines(results)
    if not lines and not unchecked:
        return ""
    head, note, end = _FEEDBACK_FRAMES[mode]
    tail = f"\n{note}: {', '.join(unchecked)}." if unchecked else ""
    return head + "\n" + "\n".join(lines) + tail + "\n" + end


def verify_project(project: Path, request: str, out: Path, *, viewport: str = "desktop", seconds: int = 75,
                   checklist: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """Serve the built page, observe it, and judge it. Returns (items, results)."""

    import socket
    import time

    dist = find_dist(project)
    if dist is None:
        raise RuntimeError("no built page (index.html) found in the project")
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    judged = judge_configured()
    # Without a judge there is nothing to derive a request-specific checklist with: the basic checks still run.
    items = checklist if checklist is not None else (derive_any(request) if judged else [dict(i) for i in GENERIC_ITEMS])
    (out / "checklist.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                               "--directory", str(dist)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        evidence = observe_with_mobile(f"http://127.0.0.1:{port}/", out / "evidence", viewport, seconds)
    finally:
        server.terminate()
    if not judged:
        results = native_basic_round(items, evidence)
        if results is None:
            failing = floor_results(items, evidence)
            results = finalize(basic_results(items, evidence, failing), evidence)
    else:
        results = _judged_floor(items, evidence)
        if not results:
            results = finalize(judge_any(items, out / "evidence", collect_source(project)), evidence)
    table = _record_round(results, judged, time.time() - started, include_table=True)
    (out / "report.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "report.md").write_text(table if table is not None else render(results), encoding="utf-8")
    return items, results


def _valid_skipped_rows(items, rows, failing, probed):
    if not rows or not failing or len(rows) != len(items):
        return False
    failures = {row["id"] for row in failing}
    for item, row in zip(items, rows):
        key = item["id"]
        if (row.keys() != {"id", "verdict", "basis", "reason"}
                or row["id"] != key or type(row["reason"]) is not str):
            return False
        if key in failures:
            if row.get("verdict") != "fail" or row.get("basis") != "contradicted":
                return False
        elif key == "input-reaches-controls":
            expected = ("pass", "unchecked") if probed else ("fail", "unverified")
            if (row["verdict"], row["basis"]) != expected:
                return False
        elif row.get("verdict") != "fail" or row.get("basis") != "unchecked":
            return False
    return True


def _judged_floor(items, evidence):
    """Return the settled skipped round, or no rows when judging should continue."""
    steps, errors = evidence.get("steps", []), evidence.get("consoleErrors", [])
    if (0 < len(items) <= 4096 and type(steps) is list and len(steps) <= 4096
            and type(errors) is list and NativeProbe.available()):
        if not all(type(item) is dict and type(item.get("id")) is str and "basis" not in item for item in items):
            blockers = _verdict_blockers(evidence)
            failing = _floor_reference(items, evidence, steps, errors, blockers)
            return _skipped_round(items, failing, evidence) if failing else []
        roles = _round_roles(items)
        keys = [{"id": key} for key in dict.fromkeys(roles.values())]
        masks, capture = _round_masks(evidence, keys)
        blockers = [] if masks else _verdict_blockers(evidence)
        payload = _floor_payload(keys, evidence, steps, errors, blockers)
        packet = {"mode": "floor", "probed": bool(evidence.get("inputProbes")), "floor": payload}
        failures = _floor_failure_ids(payload, steps, errors, capture or blockers)
        if capture and failures is None:
            blockers = _verdict_blockers(evidence)
            rows = None
        elif capture:
            rows, blockers = _blocked_round(packet, masks, capture, evidence)
        else:
            if masks:
                packet["groups"] = masks
            rows = native_rows("page-verify-output", packet) if failures is not None else None
        if rows == [] and not failures:
            return []
        failing = [item for item in items if item["id"] in failures] if failures else []
        if _valid_skipped_rows(keys, rows, failing, bool(evidence.get("inputProbes"))):
            # The last failure replaces all duplicates. Unchecked items keep
            # their own claims, including controls settled by pointer probes.
            decisions = {row["id"]: row for row in rows}
            last = {row["id"]: row for row in failing}
            return [{**last.get(item["id"], item), **decisions[roles[item["id"]]], "id": item["id"]}
                    for item in items]
        failing = _floor_reference(items, evidence, steps, errors, blockers)
    else:
        failing = floor_results(items, evidence)
    return _skipped_round(items, failing, evidence) if failing else []


def _skipped_round(items: list[dict], failing: list[dict], evidence: dict) -> list[dict]:
    """A basic failure suppresses judging. Pointer evidence still settles independently."""
    by_id = {r["id"]: r for r in failing}
    if (0 < len(items) <= 4096 and 0 < len(failing) <= 4096 and NativeProbe.available()
            and all(type(item.get("id")) is str and "basis" not in item for item in items)
            and all(type(row.get("id")) is str and row.get("verdict") == "fail"
                    and type(row.get("reason")) is str and "basis" not in row for row in failing)):
        probed = bool(evidence.get("inputProbes"))
        keys = [item["id"] for item in items]
        compact = len(items) > 128 or len(failing) > 512
        if compact:
            # A failed ID keeps its own last reason. Only the pointer check
            # needs its real name, and all other unchecked items are alike.
            pointer = "input-reaches-controls"
            names = {key: str(i) for i, key in enumerate(by_id)}
            names[pointer] = pointer
            keys = [names.get(key, "other") for key in keys]
            failures = [{"id": names[key], "verdict": "fail", "reason": row["reason"]}
                        for key, row in by_id.items()]
        else:
            failures = [{key: row[key] for key in ("id", "verdict", "reason")} for row in failing]
        projected = [{"id": key} for key in (dict.fromkeys(keys) if compact else keys)]
        if len(projected) <= 128 and len(failures) <= 512:
            rows = native_rows("page-verify-output", {
                "mode": "skipped", "items": projected, "failures": failures,
                "invisible_blockers": _verdict_blockers(evidence), "probed": probed,
            })
            if _valid_skipped_rows(projected, rows, failures, probed):
                if not compact:
                    return [{**by_id.get(item["id"], item), **row} for item, row in zip(items, rows)]
                decisions = {row["id"]: row for row in rows}
                return [{**by_id.get(item["id"], item), **decisions[key], "id": item["id"]}
                        for item, key in zip(items, keys)]
    return finalize([by_id.get(i["id"]) or {**i, "verdict": "fail", "basis": "unchecked",
                                            "reason": "not checked yet: a basic check failed, fix that first"}
                     for i in items], evidence)


def basic_results(items: list[dict], evidence: dict, failing: list[dict]) -> list[dict]:
    """Verdicts for the checks that need no model, used when no judge is configured."""

    observer_error = evidence.get("observerError")
    by_id = {} if observer_error else {r["id"]: r for r in failing}
    if (type(items) is list and 0 < len(items) <= 4096 and NativeProbe.available()
            and all(type(item) is dict and type(item.get("id")) is str for item in items)):
        # Only a prior failure and the action check affect the basic decision.
        # Preserve the original row, including the last failure for duplicate IDs.
        roles = ["failed" if item["id"] in by_id else
                 "action-responds" if item["id"] == "action-responds" else "other" for item in items]
        unique = list(dict.fromkeys(roles))
        primary = bool(evidence.get("primaryAction"))
        native = native_rows("page-verify-basic-results", {
            "items": [{"id": role} for role in unique],
            "observer_error": "failed" if observer_error else None,
            "has_primary_action": primary,
            "failures": [{"id": "failed", "verdict": "fail", "reason": ""}] if "failed" in unique else [],
        })
        if native is not None and len(native) == len(unique) and all(
            row.keys() == {"id", "verdict", "reason"} and row["id"] == role and type(row["reason"]) is str
            and row["verdict"] == ("unobserved" if observer_error else "fail" if role == "failed"
                                   else "unobserved" if role == "action-responds" and not primary else "pass")
            for role, row in zip(unique, native)
        ):
            decisions = dict(zip(unique, native))
            return [by_id[item["id"]] if role == "failed" else
                    {**item, "verdict": decisions[role]["verdict"],
                     "reason": f"observer failed: {observer_error}" if observer_error else decisions[role]["reason"]}
                    for item, role in zip(items, roles)]
    if observer_error:
        return [
            {**item, "verdict": "unobserved", "reason": f"observer failed: {evidence['observerError']}"}
            for item in items
        ]
    results = []
    for item in items:
        if item["id"] in by_id:
            results.append(by_id[item["id"]])
        elif item["id"] == "action-responds" and not evidence.get("primaryAction"):
            results.append({**item, "verdict": "unobserved", "reason": "no main action was found to use"})
        else:
            results.append({**item, "verdict": "pass", "reason": "no basic problem observed"})
    return results


_ROUND_BUCKETS = ("pass", "contradicted", "unverified", "unchecked")
_TABLE_HEADER = "| item | verdict | reason |\n| --- | --- | --- |"


def _native_round_summary(results: list[dict]) -> tuple[dict, list] | None:
    if not 0 < len(results) <= 4096 or not NativeProbe.available():
        return None
    compact = len(results) > 1024 or sum(
        len(row["id"]) for row in results if row.get("verdict") == "fail" and type(row.get("id")) is str
    ) > 16_384
    rows = []
    for result in results:
        if result.get("verdict") == "pass":
            rows.append(None if compact else [None, None])
        else:
            basis = result.get("basis", "contradicted")
            item_id = result.get("id")
            if result.get("verdict") != "fail" or type(basis) is not str or type(item_id) is not str:
                return None
            rows.append(basis if compact else [basis, item_id])
    reply = NativeProbe.request("--completion-probe", "page-verify-effect-summary", {"rows": rows})
    if compact:
        return _positional_summary(reply, rows, results)
    return _round_summary_fields(reply, len(results))


def _positional_summary(reply, rows, results):
    if type(reply) is not dict or set(reply) != {"counts", "failing"}:
        return None
    indices = reply["failing"]
    if (type(indices) is not list or any(type(i) is not int for i in indices)
            or reply["counts"] != [rows.count(key) for key in (None, *_ROUND_BUCKETS[1:])]
            or indices != [i for i, basis in enumerate(rows) if basis is not None]):
        return None
    bound = {"counts": reply["counts"], "failing": [results[i]["id"] for i in indices]}
    return _round_summary_fields(bound, len(results))


def _round_summary_fields(reply: object, count: int) -> tuple[dict, list] | None:
    if type(reply) is not dict or set(reply) != {"counts", "failing"}:
        return None
    counts, failing = reply["counts"], reply["failing"]
    if (type(counts) is list and len(counts) == len(_ROUND_BUCKETS)
            and all(type(n) is int and n >= 0 for n in counts)
            and sum(counts) == count
            and type(failing) is list and len(failing) == count - counts[0]
            and all(type(item_id) is str for item_id in failing)):
        return dict(zip(_ROUND_BUCKETS, counts)), failing
    return None


def _table_reasons(rows):
    """Share repeated long reasons in projected rows only. Keep source verdicts intact."""
    if sum(len(row["reason"]) for row in rows) > 16384:
        first = {}
        for index, row in enumerate(rows):
            reason = row["reason"]
            if len(reason) >= 64:
                origin = first.setdefault(reason, index)
                if origin != index:
                    row["reason"] = {"reason_ref": origin}
    return rows


def _oversized_table(rows):
    # The renderer charges expanded UTF-8 bytes, even for shared reasons.
    remaining = 400_000 - len(_TABLE_HEADER) - 11 * len(rows)
    for row in rows:
        for key in ("id", "verdict", "reason"):
            value = row[key]
            if len(value) > remaining:
                return True
            remaining -= len(value) if value.isascii() else len(value.encode("utf-8", "surrogatepass"))
            if remaining < 0:
                return True
    return False


def _slotted_round(rows):
    effects = []
    for row in rows:
        if row["verdict"] == "pass":
            effects.append(None)
        elif row["verdict"] == "fail":
            basis = row.get("basis", "contradicted")
            if type(basis) is not str or basis not in _ROUND_BUCKETS[1:]:
                return None
            effects.append(basis)
        else:
            return None
    reply = NativeProbe.request("--completion-probe", "page-verify-output", {
        "mode": "round_slots", "rows": effects,
    })
    if type(reply) is not dict or set(reply) != {"table", "summary"} or type(reply["table"]) is not str:
        return None
    summary = _positional_summary(reply["summary"], effects, rows)
    table = _bind_table(reply["table"], rows) if summary is not None else None
    return (table, summary) if table is not None else None


def _bind_table(text, rows):
    lines = text.split("\n")
    if len(lines) != len(rows) + 2 or lines[:2] != _TABLE_HEADER.split("\n"):
        return None
    expected = {"pass": "| \0 | pass | \0 |", "fail": "| \0 | fail | \0 |"}
    if any(line != expected[row["verdict"]] for line, row in zip(lines[2:], rows)):
        return None
    # Parse only the checked template. Source strings can contain any delimiters.
    fields = [row[key] for row in rows for key in ("id", "reason")]
    return text.replace("\0", "{}").format(*fields)


def _native_round_report(results: list[dict]) -> tuple[str, tuple[dict, list]] | None:
    rows = native_verdict_fields(results, 4096)
    if rows is None:
        return None
    if _oversized_table(rows):
        return _slotted_round(rows)
    mode = "round"
    if len(rows) > 1024:
        if sum(len(value) for row in rows for value in row.values()) > 400_000:
            return None
        mode = "large_round"
    _table_reasons(rows)
    reply = NativeProbe.request("--completion-probe", "page-verify-output", {"mode": mode, "rows": rows})
    if type(reply) is not dict or set(reply) != {"table", "summary"}:
        return None
    table = reply["table"]
    summary = _round_summary_fields(reply["summary"], len(rows))
    if (summary is None or type(table) is not str or not table.startswith(_TABLE_HEADER + "\n| ")
            or summary[1] != [row["id"] for row in rows if row["verdict"] == "fail"]):
        return None
    if mode == "large_round":
        last = results[-1]
        if (table.count("\n| ") < len(rows) + 1
                or not table.endswith(f"\n| {last['id']} | {last['verdict']} | {last['reason']} |")):
            return None
    return table, summary


def log_round(items: list[dict], results: list[dict], judged: bool, seconds: float) -> None:
    """One local line per check, so the person can see what a judge found and what it cost, and decide to keep it."""

    _record_round(results, judged, seconds, include_table=False)


def _record_round(results: list[dict], judged: bool, seconds: float, *, include_table: bool) -> str | None:
    import time

    settings = judge_settings()
    report = _native_round_report(results) if include_table else None
    table, summary = report if report is not None else (None, _native_round_summary(results))
    if summary is None:
        counts = dict.fromkeys(_ROUND_BUCKETS, 0)
        for r in results:
            counts["pass" if r["verdict"] == "pass" else r.get("basis", "contradicted")] += 1
        failing = [r["id"] for r in results if r["verdict"] == "fail"]
    else:
        counts, failing = summary
    line = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "judged": judged, "backend": settings["backend"] if judged else "none",
            "model": settings["model"], "seconds": round(seconds), "counts": counts,
            "failing": failing}
    path = Path(os.environ.get("MORU_VERIFY_EFFECT_LOG") or Path.home() / ".moru" / "verify-effect.jsonl")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
    except OSError:
        pass
    return table


def _normalize_retry(settled: list[dict]) -> list[dict] | None:
    """Keep checklist metadata local when the combined decision declines."""
    if not 0 < len(settled) <= 4096:
        return None
    projected = []
    for index, item in enumerate(settled):
        if type(item) is not dict or type(item.get("id")) is not str or type(item.get("verdict")) is not str:
            return None
        verdict = item["verdict"]
        if verdict not in ("pass", "fail", "unobserved"):
            return None
        row = {"id": str(index) if len(settled) > 128 or len(item["id"]) > 128 else item["id"], "verdict": verdict}
        if verdict == "unobserved":
            if type(item.get("reason")) is not str:
                return None
            row["reason"] = item["reason"][:388]
        projected.append(row)
    rows = native_rows("page-verify-normalize-verdicts", {"settled": projected})
    if rows is None or len(rows) != len(projected):
        return None
    restored = []
    for item, sent, result in zip(settled, projected, rows):
        expected = dict(sent)
        if sent["verdict"] == "unobserved":
            expected.update(verdict="fail", basis="unverified", reason="unverified: " + sent["reason"])
        elif sent["verdict"] == "fail":
            expected["basis"] = "contradicted"
        if result != expected:
            return None
        if sent["verdict"] == "unobserved":
            restored.append({**item, **result, "id": item["id"]})
        else:
            restored.append({**result, **item})
    return restored


def finalize(results: list[dict], evidence: dict) -> list[dict]:
    """The only two outcomes a caller sees: pass, or fail with the reason it could not be passed."""

    capture = _pointer_groups(evidence) if NativeProbe.available() else None
    masks = _capture_masks(capture) if capture else None
    if masks and any("2" in group for group in masks):
        batch = native_finalized(results, [], bool(evidence.get("inputProbes")), masks=masks, capture=capture)
        if batch is not None:
            return batch
        masks = None
    blockers = [] if masks else _verdict_blockers(evidence)
    batch = native_finalized(results, blockers, bool(evidence.get("inputProbes")), masks=masks)
    if batch is not None:
        return batch
    settled = settle_input_items(results, evidence, blockers=blockers)
    native = _normalize_retry(settled)
    if native is not None:
        return native
    final = []
    for result in settled:
        if result["verdict"] == "unobserved":
            result = {**result, "verdict": "fail", "basis": "unverified", "reason": f"unverified: {result['reason']}"[:400]}
        elif result["verdict"] == "fail":
            result = {"basis": "contradicted", **result}
        final.append(result)
    return final


def render(results: list[dict]) -> str:
    if type(results) is list and 0 < len(results) <= 4096 and NativeProbe.available():
        keys = ("id", "verdict", "reason")
        if all(type(row) is dict and all(type(row.get(key)) is str for key in keys) for row in results):
            if _oversized_table(results):
                report = _slotted_round(results)
                return report[0] if report is not None else _local_table(results)
            native = native_projection("page-verify-result-table", _table_reasons([
                {key: row[key] for key in keys} for row in results
            ]))
            if native is not None:
                return native
    return _local_table(results)


def _local_table(results: list[dict]) -> str:
    lines = [_TABLE_HEADER]
    lines += [f"| {r['id']} | {r['verdict']} | {r['reason']} |" for r in results]
    return "\n".join(lines)


def _cli_output(results: list[dict]) -> tuple[str, str, int]:
    available = 0 < len(results) <= 4096 and NativeProbe.available()
    compact = available and all(type(row.get("reason")) is str for row in results) and (
        len(results) > 1024 or sum(len(value[:65537].encode("utf-8", "surrogatepass")) for row in results
                                   for key in ("id", "claim", "reason")
                                   if type(value := row.get(key)) is str) > 65536)
    if compact:
        # Keep long reports local even when only a few rows carry all the text.
        signals = [[row.get("verdict") == "fail", row.get("basis") == "unverified",
                    row.get("basis") == "unchecked", "observer failed:" in row["reason"]]
                   for row in results]
        slots = all(type(row) is dict and type(row.get("id")) is str
                    and type(row.get("verdict")) is str and row["verdict"] in ("pass", "fail")
                    and type(row.get("claim", "")) is str for row in results)
        plan = NativeProbe.request("--completion-probe", "page-verify-output", {
            "mode": "cli_slots" if slots else "cli_plan", "rows": signals,
        })
        basic = {"indices", "failed"}
        if type(plan) is dict and (set(plan) == basic or (slots and set(plan) == basic | {"table", "summary"})):
            indices = plan["indices"]
            if (type(plan["failed"]) is bool and type(indices) is list
                    and len(indices) == sum(fail and unknown for fail, unknown, _, _ in signals)
                    and all(type(i) is int and 0 <= i < len(results)
                            and signals[i][0] and signals[i][1] for i in indices)
                    and all(a < b for a, b in zip(indices, indices[1:]))
                    and plan["failed"] == (len(indices) == len(results) or any(
                        fail and not skipped and (not unknown or observer)
                        for fail, unknown, skipped, observer in signals))):
                if type(plan.get("table")) is str and type(plan.get("summary")) is str:
                    table = _bind_table(plan["table"], results)
                    summary = _bind_disclosure(plan["summary"], results, indices)
                    if table is not None and summary is not None:
                        return table, summary, int(plan["failed"])
                summary = _format_unverified_items([results[i] for i in indices])
                return _local_table(results), summary, int(plan["failed"])
    elif available and len(results) <= 1024:
        rows = [{k: row[k] for k in ("id", "claim", "verdict", "basis", "reason") if k in row}
                for row in results]
        reply = NativeProbe.request("--completion-probe", "page-verify-output", {"mode": "cli", "rows": rows})
        if (type(reply) is dict and set(reply) == {"table", "summary", "failed"}
                and type(reply["table"]) is str and reply["table"]
                and type(reply["summary"]) is str and type(reply["failed"]) is bool):
            unknown = [row for row in rows if row.get("verdict") == "fail" and row.get("basis") == "unverified"]
            failed = (len(unknown) == len(rows) or any(map(_blocks_feedback, rows))
                      or any("observer failed:" in str(row.get("reason", "")) for row in unknown))
            if reply["failed"] == failed and reply["summary"] == _format_unverified_items(unknown):
                return reply["table"], reply["summary"], int(reply["failed"])
    table = _local_table(results) if compact else render(results)
    indices, all_unverified = _unverified_plan(results)
    summary = _format_unverified_items([results[index] for index in indices])
    failed = bool(blocking_failures(results) or observer_error_reason(results) or all_unverified)
    return table, summary, int(failed)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--request", required=True, help="The user's request text.")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--viewport", choices=("desktop", "mobile"), default="desktop")
    parser.add_argument("--seconds", type=int, default=75)
    parser.add_argument("--checklist", type=Path, help="Reuse a saved checklist instead of deriving one.")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    items = (json.loads(args.checklist.read_text(encoding="utf-8")) if args.checklist
             else derive_any(args.request))
    (args.out / "checklist.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    observe_with_mobile(args.url, args.out / "evidence", args.viewport, args.seconds)
    results = finalize(judge_any(items, args.out / "evidence"),
                       json.loads((args.out / "evidence" / "observations.json").read_text(encoding="utf-8")))
    (args.out / "report.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    table, unverified_summary, status = _cli_output(results)
    (args.out / "report.md").write_text(table, encoding="utf-8")
    print(table)
    if unverified_summary:
        print("\n" + unverified_summary)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
