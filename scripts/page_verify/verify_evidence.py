"""Watching the built page in a browser and the checks that need no model."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths

HERE = Path(__file__).resolve().parent


def can_observe() -> bool:
    """Whether a browser and node are here for the observer, so a stop-time check can really run."""

    import shutil

    candidates = (os.environ.get("CHROME_PATH", ""), "/usr/bin/google-chrome", "/usr/bin/chromium",
                  "/usr/bin/chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    return bool(shutil.which("node")) and any(path and Path(path).exists() for path in candidates)


def observe(url: str, out: Path, viewport: str, seconds: int) -> None:
    import signal

    # Own session, so a timeout can end the observer and every browser process it started.
    process = subprocess.Popen(["node", str(HERE / "observe.mjs"), url, str(out), "--viewport", viewport,
                                "--seconds", str(seconds)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
    try:
        _, stderr = process.communicate(timeout=seconds + 150)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        _, stderr = process.communicate()
        try:  # the browser has its own process group, which the kill above does not reach
            os.killpg(int((out / "chrome.pid").read_text().strip()), signal.SIGKILL)
        except (OSError, ValueError):
            pass
    if not (out / "observations.json").is_file():
        raise RuntimeError(f"observer produced no evidence: {stderr.strip()[:300]}")


def observe_mobile(url: str, out: Path, evidence: dict) -> None:
    """A short touch-viewport look, merged into the desktop evidence as mobile-* steps."""

    mobile_dir = out / "mobile"
    try:
        observe(url, mobile_dir, "mobile", 12)
        mobile = json.loads((mobile_dir / "observations.json").read_text(encoding="utf-8"))
    except Exception as error:  # noqa: BLE001 - a missing mobile look is reported as unverified, not a crash
        evidence["mobileError"] = f"{type(error).__name__}: {str(error)[:200]}"
        return
    for step in mobile.get("steps", []):
        name = f"m-{step['screenshot']}"
        shutil.copyfile(mobile_dir / step["screenshot"], out / name)
        evidence["steps"].append({**step, "label": f"mobile-{step['label']}", "screenshot": name})
    evidence["mobileInputProbes"] = mobile.get("inputProbes") or {}
    evidence["consoleErrors"] = [*evidence.get("consoleErrors", []), *mobile.get("consoleErrors", [])][:20]
    if mobile.get("observerError"):
        evidence["mobileError"] = str(mobile["observerError"])[:200]


def observe_with_mobile(url: str, out: Path, viewport: str, seconds: int) -> dict:
    """The requested observation, plus the short touch-viewport look after a desktop run; returns the evidence."""

    observe(url, out, viewport, seconds)
    evidence = json.loads((out / "observations.json").read_text(encoding="utf-8"))
    if viewport == "desktop":
        observe_mobile(url, out, evidence)
        (out / "observations.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    return evidence


def project_fingerprint(project: Path) -> str:
    """A hash of the built page and the source it came from, to tell whether anything changed."""

    # Anchor relative workspaces before crossing the process boundary. Keep
    # parent traversal in Python and leave build selection to the same probe.
    target = project
    if not project.is_absolute() and ".." not in project.parts:
        try:
            target = Path.cwd() / project
        except OSError:
            pass
    if target.is_absolute() and NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "page-verify-project-fingerprint", {
            "project": str(target), "build_root": "auto",
        })
        if isinstance(result, dict) and set(result) == {"fingerprint"}:
            fingerprint = result["fingerprint"]
            if isinstance(fingerprint, str) and len(fingerprint) == 64 and all(
                char in "0123456789abcdef" for char in fingerprint
            ):
                return fingerprint

    import hashlib

    digest = hashlib.sha256()
    dist = find_dist(project)
    roots = [dist] if dist else []
    roots.append(project / "src")
    for root in roots:
        if not root.is_dir():
            continue
        # Keep inventory fallback for root pages and older source-only probes.
        paths = (ordered_paths(root, "*", recursive=True) if dist is None or dist == project
                 else sorted(root.rglob("*")))
        for path in paths:
            if path.is_file() and path.stat().st_size < 4_000_000:
                digest.update(str(path.relative_to(project)).encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()


def native_projection(operation: str, rows: list[dict]) -> str | None:
    """Send one bounded batch and accept only the text envelope."""
    limit = 4096 if operation in ("page-verify-step-text", "page-verify-result-table") else 1024
    if not rows or len(rows) > limit or not NativeProbe.available():
        return None
    try:
        size = len(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode())
    except UnicodeError:
        return None
    if size > 400_000:
        return None
    reply = NativeProbe.request("--completion-probe", operation, {"rows": rows})
    if type(reply) is dict and set(reply) == {"text"} and type(reply["text"]) is str:
        return reply["text"]
    return None


def native_rows(operation: str, payload: dict) -> list[dict] | None:
    """Accept the offline probe's row envelope or leave the verdicts to Python."""

    result = NativeProbe.request("--completion-probe", operation, payload)
    if not isinstance(result, dict) or set(result) != {"rows"}:
        return None
    rows = result["rows"]
    return rows if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else None


def native_verdict_fields(results: list[dict], limit: int) -> list[dict] | None:
    """Share only verdict fields. The checklist, timing and backend stay local."""
    if type(results) is not list or not 0 < len(results) <= limit or not NativeProbe.available():
        return None
    rows = []
    for result in results:
        if type(result) is not dict:
            return None
        row = {key: result.get(key) for key in ("id", "verdict", "reason")}
        if "basis" in result:
            row["basis"] = result["basis"]
        if not all(type(value) is str for value in row.values()):
            return None
        rows.append(row)
    return rows


def _grouped_verdicts(rows, facts, capture=None):
    pointer = "input-reaches-controls"
    wire = [[row["id"] == pointer, row["verdict"], row.get("basis")] for row in rows]
    if any(basis not in (None, "contradicted", "unverified", "unchecked") for _, _, basis in wire):
        return None
    lines = None
    if capture is None:
        groups = native_rows("page-verify-output", {"mode": "verdict_groups", "rows": wire, **facts})
    else:
        if not any(role for role, _, _ in wire) or not _safe_blocker_fields(capture):
            return None
        masks = facts["groups"]
        reply = NativeProbe.request("--completion-probe", "page-verify-output", {
            "mode": "blocked_verdicts", "rows": wire, "probed": facts["probed"], "report": masks,
        })
        if type(reply) is not dict or set(reply) != {"rows", "report"}:
            return None
        lines = _bind_blocker_prefix(capture, masks, reply["report"])
        if not lines:
            return None
        groups = reply["rows"]
    if (type(groups) is not list or not 0 < len(groups) <= 2 * 3 * 4
            or not all(type(group) is dict for group in groups)):
        return None
    # Reject missing, repeated, mixed or reordered positions before applying
    # the same per-item verdict checks as the small checklist path.
    finalized = [None] * len(rows)
    previous_first = -1
    for slot, group in enumerate(groups):
        indices = group.get("indices")
        if (type(indices) is not list or not indices or type(indices[0]) is not int
                or not previous_first < indices[0] < len(rows)
                or type(group.get("reason")) is not str or len(group["reason"]) > 400
                or set(group) - {"indices", "id", "reason", "verdict", "basis"}):
            return None
        previous_first = indices[0]
        is_pointer, verdict, _ = wire[previous_first]
        if group.get("id") != (pointer if is_pointer else str(slot)):
            return None
        decision = {k: v for k, v in group.items() if k != "indices"}
        if is_pointer and lines:
            if decision["reason"] != "\0" or decision.get("verdict") != "fail":
                return None
            decision["reason"] = "; ".join(lines)[:400]
        previous = -1
        for index in indices:
            if (type(index) is not int or not previous < index < len(rows)
                    or finalized[index] is not None or wire[index] != wire[previous_first]):
                return None
            previous = index
            result = {**decision, "id": rows[index]["id"]}
            if not is_pointer and verdict == "unobserved":
                result["reason"] += rows[index]["reason"]
            finalized[index] = result
    return (finalized, lines) if all(finalized) else None


def native_finalized(results: list[dict], blockers: list[str], probed: bool, *, masks=None, capture=None) -> list[dict] | None:
    """Admit only complete, ordered verdicts before restoring the original item metadata."""
    rows = native_verdict_fields(results, 4096)
    if rows is None or any(row["verdict"] not in ("pass", "fail", "unobserved") for row in rows):
        return None
    # Only unobserved reasons are read by normalization. Pointer reasons
    # are replaced by local probe evidence regardless of the judge answer.
    pointer = "input-reaches-controls"
    prefix = "unverified: "
    for row in rows:
        used = row["id"] != pointer and row["verdict"] == "unobserved"
        row["reason"] = row["reason"][:400 - len(prefix)] if used else ""
    visible = _visible_blockers(blockers) if any(row["id"] == pointer for row in rows) else []
    facts = {"invisible_blockers": visible, "probed": probed, **({"groups": masks} if masks else {})}
    if capture is not None or len(rows) > 128:
        if capture is not None and (not masks or blockers):
            return None
        grouped = _grouped_verdicts(rows, facts, capture)
        if grouped is None:
            return None
        finalized, lines = grouped
        if lines:
            visible = blockers = lines
    else:
        finalized = native_rows("page-verify-output", {"mode": "finalized", "rows": rows, **facts})
    if finalized is None or len(finalized) != len(rows):
        return None
    restored = []
    for item, before, after in zip(results, rows, finalized):
        verdict = after.get("verdict")
        keys = set(before) | ({"basis"} if verdict == "fail" else set())
        if (set(after) != keys or after.get("id") != before["id"] or verdict not in ("pass", "fail")
                or not all(type(value) is str for value in after.values())
                or ("basis" in after and after["basis"] not in ("contradicted", "unverified", "unchecked"))):
            return None
        if before["id"] == pointer:
            if (verdict == "pass") != (probed and not blockers) or len(after["reason"]) > 400:
                return None
            if blockers:
                basis = before.get("basis", "contradicted")
            else:
                basis = before.get("basis") if probed else "unverified"
            reason = ("; ".join(visible)[:400] if visible else
                      "no invisible element sat over the probed controls or scene" if probed else
                      "unverified: input was not probed")
            if after.get("basis") != basis or after["reason"] != reason:
                return None
        elif before["verdict"] == "unobserved":
            if (verdict != "fail" or after.get("basis") != "unverified"
                    or after["reason"] != prefix + before["reason"]):
                return None
        elif any(after.get(key) != value for key, value in before.items()):
            return None
        elif verdict == "fail" and after["basis"] != before.get("basis", "contradicted"):
            return None
        unchanged = before["id"] != pointer and before["verdict"] != "unobserved"
        restored.append({**item, **after, "reason": item["reason"] if unchanged else after["reason"]})
    return restored


def native_flags(operation: str, payload: dict, count: int) -> list[bool] | None:
    """Accept only a complete boolean decision for each supplied item."""

    result = NativeProbe.request("--completion-probe", operation, payload)
    if not isinstance(result, dict) or set(result) != {"flags"}:
        return None
    flags = result["flags"]
    if isinstance(flags, list) and len(flags) == count and all(type(flag) is bool for flag in flags):
        return flags
    return None


def _floor_frames(steps: list) -> list:
    """Keep equality within each column and the final label, without exporting frame contents."""
    if type(steps) is list and len(steps) == 1 and type(steps[0]) is dict:
        return [{"label": steps[0]["label"]} if "label" in steps[0] else {}]
    if type(steps) is not list or not 2 <= len(steps) <= 4096:
        return steps
    columns = {"text": {}, "shotHash": {}}
    frames = []
    for index, step in enumerate(steps):
        if type(step) is not dict:
            return steps
        frame = {}
        for key, positions in columns.items():
            value = step.get(key)
            if value is not None and type(value) is not str:
                return steps
            frame[key] = positions.setdefault(value, index)
        frames.append(frame)
    if "label" in steps[-1]:
        frames[-1]["label"] = steps[-1]["label"]
    return frames


def _visible_blockers(blockers):
    # Rust joins with "; " before taking 400 characters. Retain an empty
    # final entry when only the separator can still fit.
    remaining = 400
    visible = []
    for line in blockers:
        visible.append(line[:remaining])
        if len(line) >= remaining:
            break
        remaining = max(0, remaining - len(line) - 2)
    return visible


def _floor_payload(items: list[dict], evidence: dict, steps: list, errors: list, blockers: list[str]) -> dict:
    error = errors[0] if errors and steps else None
    return {
        "items": items, "steps": _floor_frames(steps),
        "first_console_error": error[:160] if type(error) is str else error,
        "invisible_blockers": _visible_blockers(blockers),
        "has_primary_action": bool(evidence.get("primaryAction")),
        "has_secondary_controls": evidence.get("secondaryControls") is not None,
    }


def _round_roles(items):
    # Every custom check gets the same basic or skipped verdict. Keep its
    # actual identity and metadata local when the list exceeds one batch.
    special = {"loads-clean", "no-console-errors", "action-responds", "input-reaches-controls"}
    return {item["id"]: item["id"] if len(items) <= 128 or item["id"] in special else "other"
            for item in items}


def native_basic_round(items: list[dict], evidence: dict) -> list[dict] | None:
    """Resolve the no-judge checks in one batch, retaining the individual probes on decline."""
    if type(items) is not list or not 0 < len(items) <= 4096 or not NativeProbe.available():
        return None
    steps, errors = evidence.get("steps", []), evidence.get("consoleErrors", [])
    error = evidence.get("observerError")
    if (type(steps) is not list or len(steps) > 4096 or type(errors) is not list
            or (error is not None and type(error) is not str)
            or not all(type(item) is dict and type(item.get("id")) is str and "basis" not in item for item in items)):
        return None
    # Claims and checklist metadata stay local. Reattach them only to a complete, ordered result.
    last = {item["id"]: item for item in items}
    roles = _round_roles(items)
    keys = [{"id": key} for key in dict.fromkeys(roles.values())]
    masks, capture = _round_masks(evidence, keys)
    blockers = [] if masks else _verdict_blockers(evidence)
    probed = bool(evidence.get("inputProbes"))
    if error:
        if (not all(type(step) is dict for step in steps)
                or (steps and type(steps[-1].get("label")) is not str)
                or (errors and type(errors[0]) is not str)):
            return None
        prefix = "unverified: observer failed: "
        visible = error[:400 - len(prefix)]
        packet = {
            "mode": "observer", "items": keys, "observer_error": visible,
            "probed": probed, "invisible_blockers": _visible_blockers(blockers),
        }
        if capture:
            rows, blockers = _blocked_round(packet, masks, capture, evidence)
        else:
            rows = native_rows("page-verify-output", {**packet, **({"groups": masks} if masks else {})})
        for row in rows or []:
            if row.get("id") == "input-reaches-controls":
                basis = "contradicted" if blockers else None if probed else "unverified"
                if row.get("basis") != basis or (row.get("verdict") == "pass") != (basis is None):
                    return None
            elif row.get("basis") != "unverified" or row.get("reason") != prefix + visible:
                return None
    else:
        payload = _floor_payload(keys, evidence, steps, errors, blockers)
        if len(steps) > 1 and payload["steps"] is steps:
            return None
        payload.update(observer_error=error, probed=probed)
        if capture:
            rows, blockers = _blocked_round({"mode": "basic", "floor": payload}, masks, capture, evidence)
        elif masks:
            rows = native_rows("page-verify-output", {"mode": "basic", "groups": masks, "floor": payload})
        else:
            rows = native_rows("page-verify-basic-round", payload)
        failures = _floor_failure_ids(payload, steps, errors, blockers)
        if failures is None:
            return None
        for row in rows or []:
            key = row.get("id")
            if type(key) is not str:
                return None
            unknown = ((key == "action-responds" and not payload["has_primary_action"])
                       or (key == "input-reaches-controls" and not probed))
            basis = "contradicted" if key in failures else "unverified" if unknown else None
            if row.get("basis") != basis or (row.get("verdict") == "pass") != (basis is None):
                return None
    if rows and len(rows) == len(keys) and all(
        row.get("id") == item["id"] and type(row.get("reason")) is str
        and ((row.get("verdict") == "pass" and len(row) == 3)
             or (row.get("verdict") == "fail" and len(row) == 4 and row.get("basis") in ("contradicted", "unverified")))
        for row, item in zip(rows, keys)
    ):
        by_id = {row["id"]: row for row in rows}
        restored = []
        for item in items:
            row = by_id[roles[item["id"]]]
            # Only a floor failure replaces the item in basic_results. Observer
            # errors bypass those failures even if input settlement later fails.
            failed = not error and row.get("basis") == "contradicted"
            original = last[item["id"]] if failed else item
            restored.append({**original, **row, "id": item["id"]})
        return restored
    return None


def floor_results(items: list[dict], evidence: dict) -> list[dict]:
    """Verdicts for the basic checks that need no model: errors on load and an unresponsive main action.

    Returns the failing items only. When any basic check fails there is nothing for a judge to add yet,
    so the model calls are skipped and the agent is sent back to fix those first.
    """

    steps = evidence.get("steps", [])
    errors = evidence.get("consoleErrors", [])
    blockers = None
    if isinstance(steps, list) and isinstance(errors, list) and NativeProbe.available():
        blockers = _verdict_blockers(evidence)
        native = _floor_decisions(items, evidence, steps, errors, blockers)
        if native is not None:
            return native
    return _floor_reference(items, evidence, steps, errors, blockers)


def _floor_decisions(items, evidence, steps, errors, blockers):
    if type(items) is not list or any(type(item) is not dict or type(item.get("id")) is not str for item in items):
        return None
    # Ask once per check. Preserve checklist order within the console group,
    # including interleaved duplicates carrying different claims or basis.
    console = ("loads-clean", "no-console-errors")
    pointer, action = "input-reaches-controls", "action-responds"
    groups = (console, (pointer,), (action,))
    keys = dict.fromkeys(item["id"] for item in items if item["id"] in (*console, pointer, action))
    if not keys:
        return []
    if len(steps) > 4096:
        return None
    payload = _floor_payload([{"id": key} for key in keys], evidence, steps, errors, blockers)
    if len(steps) > 1024 and payload["steps"] is steps:
        return None
    rows = native_rows("page-verify-floor-results", payload)
    if rows is None:
        return None
    decisions = {}
    for row in rows:
        key = row.get("id")
        if (row.keys() != {"id", "verdict", "reason"} or type(key) is not str or key not in keys
                or key in decisions or row["verdict"] != "fail" or type(row["reason"]) is not str):
            return None
        decisions[key] = row
    if set(decisions) != _floor_failure_ids(payload, steps, errors, blockers):
        return None
    return [{**item, **decisions[item["id"]]} for group in groups for item in items
            if item["id"] in group and item["id"] in decisions]


def _floor_failure_ids(payload, steps, errors, blockers):
    """Check failure coverage without constructing a second set of verdicts."""
    keys = {row["id"] for row in payload["items"]}
    frames = payload["steps"]
    if len(steps) > 1 and frames is steps:
        return None
    failures = set()
    if errors and steps:
        if type(errors[0]) is not str:
            return None
        failures.update(keys & {"loads-clean", "no-console-errors"})
    if ("action-responds" in keys and payload["has_primary_action"] and payload["has_secondary_controls"]
            and len(steps) > 1 and all(frame["text"] == frame["shotHash"] == 0 for frame in frames)):
        failures.add("action-responds")
    if failures and (type(steps[-1]) is not dict or type(steps[-1].get("label")) is not str):
        return None
    if blockers and "input-reaches-controls" in keys:
        failures.add("input-reaches-controls")
    return failures


def _floor_reference(items, evidence, steps, errors, blockers):
    failing = []
    if errors and steps:
        for item in items:
            if item["id"] in {"loads-clean", "no-console-errors"}:
                failing.append({**item, "verdict": "fail", "reason": f"{steps[-1]['label']}: console error {errors[0][:160]}"})
    if blockers is None:
        blockers = invisible_blockers(evidence)
    if blockers:
        failing.extend({**item, "verdict": "fail", "reason": "; ".join(blockers)[:400]}
                       for item in items if item["id"] == "input-reaches-controls")
    if evidence.get("primaryAction") and len(steps) > 1 and evidence.get("secondaryControls") is not None:
        first = steps[0].get("text")
        first_shot = steps[0].get("shotHash")
        # A canvas-only change leaves the text alone, so the picture must also be unchanged.
        if all(step.get("text") == first and step.get("shotHash") == first_shot for step in steps[1:]):
            for item in items:
                if item["id"] == "action-responds":
                    failing.append({**item, "verdict": "fail",
                                    "reason": f"{steps[-1]['label']}: neither the page text nor the picture changed after the main action was used twice"})
    return failing


def _pointer_groups(evidence):
    groups = []
    for viewport, probes in (("desktop", evidence.get("inputProbes") or {}),
                             ("mobile", evidence.get("mobileInputProbes") or {})):
        for name in ("primary", "canvasInitial", "canvasRunning"):
            entries = probes.get(name) or []
            groups.append((viewport, name, [entries] if isinstance(entries, dict) else entries))
    return groups


def _pointer_masks(groups):
    return ["".join("0123"[bool(p.get("reaches", True)) + 2 * bool(p.get("invisible"))]
                    for p in entries) for _, _, entries in groups]


def _round_masks(evidence, keys):
    groups = _pointer_groups(evidence)
    masks = _capture_masks(groups)
    if not masks or not any("2" in group for group in masks):
        return masks, None
    if (sum(map(len, masks)) > 256 and any(item["id"] == "input-reaches-controls" for item in keys)
            and _safe_blocker_fields(groups)):
        return masks, groups
    return None, None


def _blocked_round(packet, masks, capture, evidence):
    """Bind the pointer slot only after the complete round and report agree."""
    reply = NativeProbe.request("--completion-probe", "page-verify-output", {**packet, "report": masks})
    floor = packet.get("floor", packet)
    if type(reply) is dict and set(reply) == {"rows", "report"}:
        lines = _bind_blocker_prefix(capture, masks, reply["report"])
        rows = reply["rows"]
        items = floor["items"]
        if (lines and type(rows) is list and len(rows) == len(items)
                and all(type(row) is dict and row.get("id") == item["id"] for row, item in zip(rows, items))):
            index = next(i for i, item in enumerate(items) if item["id"] == "input-reaches-controls")
            if rows[index] == dict(id="input-reaches-controls", verdict="fail", basis="contradicted", reason="\0"):
                restored = rows.copy()
                restored[index] = dict(rows[index], reason="; ".join(lines)[:400])
                return restored, lines
    # Older probes cannot return both results. Preserve the two-request path.
    blockers = _verdict_blockers(evidence)
    legacy = dict(floor, invisible_blockers=_visible_blockers(blockers))
    if packet["mode"] == "basic":
        return native_rows("page-verify-basic-round", legacy), blockers
    return native_rows("page-verify-output", legacy if packet is floor else dict(packet, floor=legacy)), blockers


def _capture_masks(groups):
    if not all(type(entries) is list for _, _, entries in groups):
        return None
    if not 0 < sum(len(entries) for _, _, entries in groups) <= 16_384:
        return None
    if not all(type(p) is dict and all(type(p.get(k)) in (bool, int, float, str, list, dict, type(None))
                                      for k in ("reaches", "invisible"))
               for _, _, entries in groups for p in entries):
        return None
    return _pointer_masks(groups)


def invisible_blockers(evidence: dict) -> list[str]:
    """Where pointer input lands on something invisible (transparent or hidden) instead of the control or scene."""
    groups = _pointer_groups(evidence)
    return _blocker_lines(groups, _native_occluded_indices(groups))


def _verdict_blockers(evidence):
    """Restrict formatting to the 400-character verdict. Full diagnostics remain separate."""
    groups = _pointer_groups(evidence)
    if (not all(type(points) is list for _, _, points in groups)
            or not 256 < sum(len(points) for _, _, points in groups) <= 16_384 or not NativeProbe.available()):
        return _blocker_lines(groups, _native_occluded_indices(groups))
    if not _safe_blocker_fields(groups):
        return _blocker_lines(groups, None)
    masks = _pointer_masks(groups)
    reply = NativeProbe.request("--completion-probe", "page-verify-pointer-occlusion", {"report": masks})
    lines = _bind_blocker_prefix(groups, masks, reply)
    return _blocker_lines(groups, None) if lines is None else lines


def _safe_blocker_fields(groups):
    for _, _, points in groups:
        for point in points:
            if (type(point) is not dict or any(type(point.get(k)) not in (bool, int, float, str, list, dict, type(None))
                                               for k in ("reaches", "invisible"))):
                return False
            if point.get("reaches", True) or not point.get("invisible"):
                continue
            # Never hide a missing coordinate or a custom formatting error in the tail.
            if "x" not in point or "y" not in point:
                return False
            for key in ("x", "y", "by", "text"):
                value = point.get(key)
                if (type(value) not in (str, int, float, bool, type(None))
                        or (type(value) is int and value.bit_length() > 1024)):
                    return False
    return True


def _bind_blocker_prefix(groups, masks, reply):
    if (type(reply) is not dict or set(reply) != {"count", "prefix"} or type(reply["count"]) is not int
            or reply["count"] != sum(mask.count("2") for mask in masks) or type(reply["prefix"]) is not list):
        return None
    hits = ((g, i) for g, mask in enumerate(masks) for i, value in enumerate(mask) if value == "2")
    minimum, lines = 0, []
    for row in reply["prefix"]:
        if (minimum >= 400 or type(row) is not list or len(row) != 3
                or type(row[0]) is not int or type(row[1]) is not int or type(row[2]) is not str
                or (row[0], row[1]) != next(hits, None)):
            return None
        group, i, line = row
        viewport, name, points = groups[group]
        target = "the main action" if name == "primary" else "the scene"
        if line != f"{viewport} {name}: input at (\0,\0) for {target} lands on invisible <\0> \0":
            return None
        minimum += len(line) - 4 + (2 if lines else 0)
        point = points[i]
        lines.append(line.replace("\0", "{}").format(
            point["x"], point["y"], point.get("by"), repr(point.get("text", ""))))
    if minimum < 400 and len(lines) != reply["count"]:
        return None
    return _visible_blockers(lines)


def _blocker_lines(groups, native):
    found = []
    for index, (viewport, name, entries) in enumerate(groups):
        if native is None:
            points = (point for point in entries if not point.get("reaches", True) and point.get("invisible"))
        else:
            points = (entries[i] for i in native[index])
        target = "the main action" if name == "primary" else "the scene"
        for point in points:
            found.append(f"{viewport} {name}: input at ({point['x']},{point['y']}) for {target} lands on "
                         f"invisible <{point.get('by')}> {point.get('text', '')!r}")
    return found


def _native_occluded_indices(groups) -> list[list[int]] | None:
    if not NativeProbe.available() or not any(entries for _, _, entries in groups) or not all(
        type(entries) is list and all(type(point) is dict for point in entries) for _, _, entries in groups
    ):
        return None
    count = sum(len(entries) for _, _, entries in groups)
    if count > 16_384:
        return None
    compact = count > 256 or any(
        type(point.get(key)) not in (bool, type(None))
        for _, _, entries in groups for point in entries for key in ("reaches", "invisible"))
    if compact:
        if any(type(point.get(key)) not in (bool, int, float, str, list, dict, type(None))
               for _, _, entries in groups for point in entries for key in ("reaches", "invisible")):
            return None
        # Keep truthy strings and containers local. A missing reach defaults to true.
        wire = _pointer_masks(groups)
    else:
        wire = [[{key: point[key] for key in ("reaches", "invisible") if key in point}
                 for point in entries] for _, _, entries in groups]
    native = NativeProbe.request("--completion-probe", "page-verify-pointer-occlusion", {"groups": wire})
    if not isinstance(native, dict) or set(native) != {"indices"}:
        return None
    indices = native["indices"]
    if type(indices) is not list or len(indices) != len(groups):
        return None
    for found, encoded, (_, _, entries) in zip(indices, wire, groups):
        if (type(found) is not list or not all(type(index) is int and 0 <= index < len(entries) for index in found)
                or found != sorted(set(found))):
            return None
        # An incomplete reply could otherwise hide a blocker and permit judging.
        if compact:
            if len(found) != encoded.count("2") or any(encoded[i] != "2" for i in found):
                return None
        elif found != [i for i, p in enumerate(encoded) if not p.get("reaches", True) and p.get("invisible")]:
            return None
    return indices


def settle_input_items(results: list[dict], evidence: dict, *, blockers: list[str] | None = None) -> list[dict]:
    """The input-reach item is decided from the probes alone; no model reads it."""

    if blockers is None:
        blockers = _verdict_blockers(evidence)
    probed = bool(evidence.get("inputProbes"))
    target = "input-reaches-controls"
    if not any(row["id"] == target for row in results):
        return list(results)
    # Every occurrence shares one probe decision. Keep checklist metadata local.
    visible = _visible_blockers(blockers) if len(blockers) > 1 or (blockers and len(blockers[0]) > 512) else blockers
    native = native_rows("page-verify-settle-input-items", {
        "results": [{"id": target}], "invisible_blockers": visible, "probed": probed,
    })
    status = "fail" if blockers else "pass" if probed else "unobserved"
    if blockers:
        reason = "; ".join(visible)[:400]
    elif probed:
        reason = "no invisible element sat over the probed controls or scene"
    else:
        reason = "input was not probed"
    expected = {"id": target, "verdict": status, "reason": reason}
    decision = native[0] if native == [expected] else expected
    return [{**row, **decision} if row["id"] == target else row for row in results]


def find_dist(project: Path) -> Path | None:
    for candidate in (project / "dist", project / "build", project / "out", project):
        if (candidate / "index.html").is_file():
            return candidate
    return None
