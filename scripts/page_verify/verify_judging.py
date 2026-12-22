"""Judging acceptance items from screenshots, page text and source code."""

from __future__ import annotations

import base64
import json
from itertools import chain
import os
import re
import subprocess
from pathlib import Path

from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths
from verify_backend import chat
from verify_checklist import parse_array
from verify_evidence import native_flags, native_projection, native_rows

JUDGE_MODEL = os.environ.get("MORU_VERIFY_JUDGE_MODEL", "openai/gpt-5.4")
VERDICTS = {"pass", "fail", "unobserved"}

JUDGE_PROMPT = """You are an independent verifier. You did not build this page. Judge each acceptance item using
only the evidence below: the screenshots (in order, labelled), the visible page text captured at each step, and the
console errors. For each item answer one verdict:
- pass: the evidence shows it is true.
- fail: a specific step's screenshot or text shows it is false. Name that step in "contradicting_step"; for a number in the TIMELINE write timeline@<seconds>s. Missing
  evidence, a control that was never operated, a viewport that was never tried, or a view that legitimately cannot
  show the thing (for example a first-person view cannot show the subject itself) is never a fail.
- unobserved: the evidence cannot show it. Do not guess; say what is missing.
Steps named pointer-* are a real mouse drag over the scene and then a wheel scroll, each with a picture before and after.
Steps named mobile-* come from a 390x844 touch viewport after the main action; overflowX above 0 there means the page scrolls sideways.
The TIMELINE lists the page's own text every half second while it ran (only when it changed): use its numbers for continuity, jumps and smoothness.
Give a one-sentence reason that cites a step label. Answer with a JSON array of
{{"id": ..., "verdict": ..., "reason": ..., "contradicting_step": "<label or empty>"}} only, covering every item.

ITEMS:
{items}

CONSOLE ERRORS: {console}
FAILED REQUESTS (favicon requests are irrelevant): {failed}
PRIMARY ACTION FOUND: {primary}
STEPS (label, seconds after the action, visible text):
{steps}
"""


def image_part(b64: str) -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}


def load_images(evidence_dir: Path, evidence: dict) -> dict[str, str]:
    return {step["screenshot"]: base64.b64encode((evidence_dir / step["screenshot"]).read_bytes()).decode()
            for step in evidence.get("steps", [])}


MAX_IMAGES = 16


LATE_IMAGES = 5


def spread(items: list, count: int) -> list:
    """``count`` items spread evenly over the list, always including the last one."""

    if len(items) <= count:
        return list(items)
    return [items[round(i * (len(items) - 1) / (count - 1))] for i in range(count)]


def select_steps(steps: list[dict], limit: int = MAX_IMAGES) -> list[dict]:
    """The screenshots worth sending: the start, the default-view run, a few controls, the end.

    Each image costs tokens at the judge; later controls and middle marks add the least.
    """

    if len(steps) <= limit:
        return steps
    sample = _native_sample_indices(steps, limit)
    if sample is not None:
        indices, expanded = sample
        chosen = [steps[index] for index in indices]
        if expanded:
            return chosen
        # Older probes return priority order. Repeated labels need whole-row equality.
        labels = [step["label"] for step in steps]
        if (len(indices) <= limit and indices == sorted(indices)
                and all(type(label) is str for label in labels) and len(set(labels)) == len(labels)):
            return chosen
        return [step for step in steps if step in chosen][:limit]
    keep = [s for s in steps
            if s["label"] == "initial" or s["label"].startswith(("default-view", "pointer-", "mobile-"))]
    controls = [s for s in steps if s["label"].startswith("control-")]
    late = []
    for step in steps:
        # A frame whose page text equals the one before it shows nothing new (an idle scene still shifts a few pixels).
        if step["label"].startswith("late-") and not (late and step.get("text") and step.get("text") == late[-1].get("text")):
            late.append(step)
    chosen = keep + controls[: max(0, limit - len(keep) - LATE_IMAGES)] + spread(late, LATE_IMAGES)
    chosen = [s for s in steps if s in chosen]
    return chosen[:limit] if len(chosen) > limit else chosen


def _frame_references(steps):
    representatives = {}
    refs = []
    for index, step in enumerate(steps):
        path = step.get("screenshot")
        seconds = step.get("seconds")
        if ((path is not None and type(path) is not str)
                or (seconds is not None and type(seconds) not in (int, float, bool))):
            return None
        group = representatives.setdefault((step["label"], step.get("text"), seconds, path), [])
        first = next((i for i in group if steps[i] == step), index)
        if first == index:
            group.append(index)
        refs.append(first)
    return refs


def _native_sample_indices(steps: list[dict], limit: int) -> tuple[list[int], bool] | None:
    if not NativeProbe.available() or type(limit) is not int or not 1 <= limit <= 1024 or len(steps) > 4096:
        return None
    rows = [{"label": step["label"], "text": step.get("text")} for step in steps]
    if any(row["text"] is not None and type(row["text"]) is not str for row in rows):
        return None
    payload = {"limit": limit, "late_limit": LATE_IMAGES}
    if not all(type(row["label"]) is str for row in rows):
        return None
    # Retain whole-row membership even when long labels share the same
    # classification prefix. No label suffix is displayed by this operation.
    characters = sum(len(row["label"]) for row in rows)
    short = characters > 400_000 or (
        characters * 6 > 400_000 and
        sum(len(json.dumps(r["label"], ensure_ascii=False).encode("utf-8", "surrogatepass")) for r in rows) > 400_000
    )
    if short or len({row["label"] for row in rows}) < len(rows):
        refs = _frame_references(steps)
        if refs is None:
            return None
        payload["row_refs"] = refs
    if len(rows) > 1024 or "row_refs" in payload or sum(len(row["text"] or "") for row in rows) > 16_384:
        # Sampling compares complete texts, but never displays them.
        ids = {"": 0}
        payload["frames"] = [
            [row["label"][:12] if short else row["label"], ids.setdefault(row["text"] or "", len(ids))]
            for row in rows
        ]
    else:
        payload["steps"] = rows
    result = NativeProbe.request("--completion-probe", "page-verify-screenshot-sample", payload)
    if not isinstance(result, dict):
        return None
    expanded = "row_refs" in payload and set(result) == {"selected"}
    if not expanded and set(result) != {"indices"}:
        return None
    indices = result["selected" if expanded else "indices"]
    if (isinstance(indices, list) and all(type(i) is int and 0 <= i < len(steps) for i in indices)
            and len(set(indices)) == len(indices)):
        if expanded and (len(indices) > limit or indices != sorted(indices)):
            return None
        return indices, expanded
    return None


def _timeline_rows(samples: list[dict]) -> list[dict]:
    return [{"seconds": f"{sample['t']}", "text": sample.get("text")} for sample in samples]


def _view_samples(samples: list[dict]) -> list[dict] | None:
    """Pass only exact observer rows through. Keep Python spelling for other timestamps."""
    direct = True
    for sample in samples:
        if type(sample) is not dict or "t" not in sample:
            return None
        if sample.get("text") is not None and type(sample["text"]) is not str:
            return None
        t = sample["t"]
        if (len(sample) != 2 or "text" not in sample or type(t) not in (int, float)
                or not 0 <= t <= 86_400 or (type(t) is float and round(t * 10) / 10 != t)):
            direct = False
    rows = samples if direct else _timeline_rows(samples)
    first = {}
    compact = None
    time_key = "t" if direct else "seconds"
    for index, row in enumerate(rows):
        text = row["text"]
        if text is None or len(text) < 32:
            continue
        position = first.setdefault(text, index)
        if position != index or len(text) > 160:
            if compact is None:
                compact = rows.copy()
            # Each excerpt starts a distinct full text, even for equal visible prefixes.
            compact[index] = ({time_key: row[time_key], "text_ref": position} if position != index
                              else {time_key: row[time_key], "excerpt": text[:160]})
    return rows if compact is None else compact


def _timeline_ids(samples):
    if len(samples) <= 256 or not all(type(row) is dict and "t" in row and type(row.get("text")) is str
                                     for row in samples):
        return None
    identities = {}
    return [identities.setdefault(row["text"], len(identities)) for row in samples]


def _selected_timeline(samples, ids, indices):
    changes = [i for i, value in enumerate(ids) if not i or ids[i - 1] != value]
    if (type(indices) is not list or not all(type(i) is int for i in indices)
            or indices != spread(changes, 70)):
        return None
    return "\n".join(f"- {samples[i]['t']}s: {samples[i]['text'][:160]}" for i in indices)


def timeline_text(evidence: dict) -> str:
    """The page's text samples, keeping only the ones where it changed (digits included), capped."""

    samples = evidence.get("timeline") or []
    if (type(samples) is list and 0 < len(samples) <= 4096 and NativeProbe.available()
            and all(type(sample) is dict and "t" in sample for sample in samples)):
        ids = _timeline_ids(samples)
        if ids is not None:
            native = NativeProbe.request("--completion-probe", "page-verify-timeline-text", {"samples": ids})
            if type(native) is dict and set(native) == {"indices"}:
                text = _selected_timeline(samples, ids, native["indices"])
                if text is not None:
                    return text
        else:
            rows = _view_samples(samples)
            native = NativeProbe.request("--completion-probe", "page-verify-timeline-text", {
                "samples": rows if rows is not None else _timeline_rows(samples),
            })
            if isinstance(native, dict) and set(native) == {"text"} and type(native["text"]) is str:
                return native["text"]
    lines, last = [], None
    for sample in samples:
        if sample.get("text") != last:
            lines.append(f"- {sample['t']}s: {sample['text'][:160]}")
            last = sample.get("text")
    return "\n".join(spread(lines, 70)) or "(none)"


def _observation_number(value):
    if type(value) is int and -(2**63) <= value < 2**63:
        return value
    if type(value) is float and abs(value) <= 86_400 and round(value * 10) / 10 == value:
        return value
    return str(value)


def _step_rows(steps: list[dict]) -> list[dict] | None:
    rows = []
    for step in steps:
        if type(step) is not dict:
            return None
        label, seconds, text = step.get("label"), step.get("seconds"), step.get("text", "")
        if type(label) is not str or type(seconds) not in (int, float) or type(text) is not str:
            return None
        overflow = step.get("overflowX") if label.startswith("mobile-") else None
        if label.startswith("mobile-") and type(overflow) not in (int, float):
            return None
        rows.append({"label": label, "seconds": _observation_number(seconds), "text": text,
                     "overflow": None if overflow is None else _observation_number(overflow)})
    return rows


def _oversized_steps(rows):
    # Check the actual compact wire shape when the label and excerpt lengths
    # alone do not settle whether the Rust projection will fit.
    size = sum(len(r["label"]) + len(r["text"]) for r in rows)
    if size > 400_000:
        return True
    if size * 6 + 144 * len(rows) <= 400_000:
        return False
    return len(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
               .encode("utf-8", "surrogatepass")) > 400_000


def _frame_slots(rows):
    # The longest sampling prefix is "default-view". Keep the complete
    # label and excerpt at their source position, including hidden suffixes.
    return [[r["label"][:12], r["seconds"], "+" if r["text"] else "", r["overflow"]] for r in rows]


def observation_step_text(steps: list[dict]) -> str:
    if type(steps) is list and 0 < len(steps) <= 4096 and NativeProbe.available():
        rows = _step_rows(steps)
        if rows is not None:
            # This standalone projection only renders the displayed prefix.
            # The separate screenshot selector still compares the complete text.
            if sum(len(row["text"]) for row in rows) > 16_384:
                first = {}
                for i, row in enumerate(rows):
                    excerpt = row["text"][:400]
                    origin = first.setdefault(excerpt, i)
                    row["text"] = excerpt if origin == i or len(excerpt) < 32 else {"excerpt": origin}
            if (_oversized_steps(rows) or
                    sum(len(s.get("text", "")[:400].encode("utf-8", "surrogatepass")) for s in steps) > 400_000):
                reply = NativeProbe.request("--completion-probe", "page-verify-step-text", {"rows": _frame_slots(rows)})
                native = (_restore_step_frames(steps, reply["frames"], short=True)
                          if type(reply) is dict and set(reply) == {"frames"} else None)
            else:
                native = native_projection("page-verify-step-text", rows)
            if native is not None:
                return native
    return "\n".join(
        f"- {step['label']} ({step['seconds']}s): {step.get('text', '')[:400]}"
        + (f" [overflowX={step['overflowX']}]" if step['label'].startswith("mobile-") else "")
        for step in steps
    )


def _restore_step_frames(steps, frames, *, short):
    """Splice the original excerpts into ordered Rust prefixes and mobile suffixes."""
    if type(frames) is not list or len(frames) != len(steps):
        return None
    lines = []
    for step, frame in zip(steps, frames):
        if type(frame) is not list or len(frame) != 2 or not all(type(part) is str for part in frame):
            return None
        head, tail = frame
        mobile = step["label"].startswith("mobile-")
        label = step["label"][:12] if short else step["label"]
        if (head != f"- {label} ({step['seconds']}s): "
                or tail != (f" [overflowX={step['overflowX']}]" if mobile else "")):
            return None
        if short:
            head = head[:2] + step["label"] + head[2 + len(label):]
        lines.append(head + step.get("text", "")[:400] + tail)
    return "\n".join(lines)


def _native_evidence_view(steps: list[dict], evidence: dict, include_images: bool) -> tuple[str, list[dict]] | None:
    """Batch step text with timeline or frame selection. All image bytes stay in Python."""
    samples = evidence.get("timeline") or []
    if (type(steps) is not list or not 0 < len(steps) <= 4096
            or type(samples) is not list or len(samples) > 4096
            or not (samples or (include_images and len(steps) > MAX_IMAGES))
            or not NativeProbe.available()):
        return None
    rows = _step_rows(steps)
    if rows is None:
        return None
    ids = _timeline_ids(samples)
    projected = ids if ids is not None else _view_samples(samples)
    if projected is None:
        return None
    extra = {}
    # A full view may exceed the projection budget even with clipped excerpts.
    # Retain only emptiness and full-text equality in that case.
    local = sum(len(row["text"][:400].encode("utf-8", "surrogatepass")) for row in rows) > 400_000
    if local or len(rows) > 1024 or any(len(row["text"]) > 400 for row in rows):
        identities = {"": 0}
        extra["text_ids"] = [identities.setdefault(row["text"], len(identities)) for row in rows]
        first = {}
        for index, row in enumerate(rows):
            if local:
                row["text"] = "+" if row["text"] else ""
                continue
            excerpt = row["text"][:400]
            origin = first.setdefault(excerpt, index)
            row["text"] = ({"excerpt": origin} if len(rows) > 1024 and len(excerpt) >= 32
                           and origin != index else excerpt)
    short = _oversized_steps(rows)
    if include_images and len(rows) > MAX_IMAGES and (short or len({r["label"] for r in rows}) < len(rows)):
        # Truncated labels can collide. Preserve full row equality separately.
        refs = _frame_references(steps)
        if refs is None:
            return None
        extra["row_refs"] = refs
    if short:
        local = True
        if "text_ids" not in extra:
            identities = {"": 0}
            extra["text_ids"] = [identities.setdefault(r["text"], len(identities)) for r in rows]
        rows = _frame_slots(rows)
    result = NativeProbe.request("--completion-probe", "page-verify-evidence-view", {
        **extra,
        "local_steps" if local else "steps": rows, "samples": projected, "include_images": include_images,
        "limit": MAX_IMAGES, "late_limit": LATE_IMAGES,
    })
    keys = {"text", "indices", "timeline"} if ids is not None else {"text", "indices"}
    if local:
        keys = {"frames", "indices", "timeline"}
    if type(result) is not dict or set(result) != keys:
        return None
    indices = result["indices"]
    text = _restore_step_frames(steps, result["frames"], short=short) if local else result["text"]
    if local or ids is not None:
        timeline = _selected_timeline(samples, ids, result["timeline"]) if ids is not None else result["timeline"]
        if type(timeline) is not str or not timeline or type(text) is not str:
            return None
        text += "\nTIMELINE:\n" + timeline
    if (type(text) is not str or not text.startswith("- ") or "\nTIMELINE:\n" not in text
            or type(indices) is not list or len(indices) > MAX_IMAGES
            or not all(type(i) is int and 0 <= i < len(steps) for i in indices)
            or indices != sorted(set(indices)) or bool(indices) != include_images
            or (include_images and len(steps) <= MAX_IMAGES and len(indices) != len(steps))):
        return None
    return text, [steps[i] for i in indices]


def _restore_answer_groups(rows, ids):
    restored = [None] * len(ids)
    previous = -1
    for row in rows:
        indices = row.get("indices")
        if (type(indices) is not list or not 0 < len(indices) <= len(ids)
                or type(indices[0]) is not int or not previous < indices[0] < len(ids)
                or row.get("id") != ids[indices[0]]):
            return None
        previous = indices[0]
        last = -1
        decision = {k: value for k, value in row.items() if k != "indices"}
        for index in indices:
            if type(index) is not int or not last < index < len(ids) or restored[index] is not None:
                return None
            restored[index] = dict(decision, id=ids[index])
            last = index
    return restored if None not in restored else None


def _restore_answer_gaps(kind, rows, ids):
    if rows and "indices" in rows[0]:
        return _restore_answer_groups(rows, ids)
    missing = ({"verdict": "unobserved", "reason": "the judge gave no answer for this item"}
               if kind == "screen" else {"verdict": "unobserved", "reason": "", "evidence": ""})
    restored = []
    for row in rows:
        if "gap" not in row:
            restored.append(row)
            continue
        count = row["gap"]
        if set(row) != {"gap"} or type(count) is not int or not 0 < count <= len(ids) - len(restored):
            return None
        restored.extend(dict(missing, id=key) for key in ids[len(restored):len(restored) + count])
    return restored


def _decision_wire(answer, ids, kind):
    """Share ordered decision fields only if ASCII escaping alone exhausts the wire."""
    size = len(json.dumps({"stream": ""}))
    for start in range(0, len(answer), 16384):
        size += len(json.dumps(answer[start:start + 16384])) - 2
        if size > 1024 * 1024:
            break
    else:
        return {"stream": answer}
    lookup = {key: i for i, key in enumerate(ids)}
    citation = "evidence" if kind == "code" else "contradicting_step"
    slots, order = {}, []
    try:
        if len(answer.encode()) > 1024 * 1024:
            return None
        for row in parse_array(answer):
            if type(row) is not dict:
                continue
            # Looking up every ID preserves Python errors even for stale rows.
            index = lookup.get(row.get("id"))
            if index is None:
                continue
            if len(order) == 4096:
                return None
            fields = {k: v for k, v in row.items() if k in ("verdict", "reason", citation)}
            key = json.dumps(fields, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            order.append([index, slots.setdefault(key, len(slots))])
    except (TypeError, ValueError, RecursionError):
        return None
    if len(slots) >= len(order):
        return None
    return {"decisions": list(slots), "order": order}


def _answer_rows(kind: str, items: list[dict], answer: str, **context) -> list[dict] | None:
    if (type(answer) is not str or len(answer) > 1024 * 1024 or not 0 < len(items) <= 4096
            or not NativeProbe.available()):
        return None
    # Only the streaming reader can discard stale rows under the retained
    # answer budget. Older probes reject an object instead of guessing.
    wire = {"stream": answer} if len(answer) > 65_536 else answer
    ids = [item["id"] for item in items]
    if not all(type(key) is str for key in ids):
        return None
    order = None
    if len(ids) > 128 and kind in ("screen", "code"):
        # The last answer for each ID applies to all copies of that item.
        order = ids
        ids = list(dict.fromkeys(order))
    budget = {}
    requested = len(ids) + len(context.get("unmatched", ()))
    if requested > 1024:
        if requested > 4096 or kind not in ("screen", "code", "code-combined", "code-repeated"):
            return None
        budget["max_output_bytes"] = 400_000
        if type(wire) is dict and kind in ("screen", "code"):
            wire = _decision_wire(answer, ids, kind)
            if wire is None:
                return None
    if kind == "screen" and context.get("observer_error"):
        error = context["observer_error"]
        if type(error) is not str or not all(type(label) is str for label in context["labels"]):
            return None
        if requested > 1024 and type(wire) is dict:
            budget["sparse"] = True
        rows = native_rows("page-verify-answers", {"kind": "screen-error", "answer": wire, "ids": ids, **budget})
        if rows and "sparse" in budget and "indices" in rows[0]:
            rows = _restore_answer_groups(rows, ids)
        if (rows is None or len(rows) != len(ids)
                or any(row != {"id": key, "verdict": "unobserved"} for row, key in zip(rows, ids))):
            return None
        reason = f"observer failed: {error}"
        return [{"id": key, "verdict": "unobserved", "reason": reason} for key in order or ids]
    if requested > 1024 and kind in ("screen", "code"):
        budget["sparse"] = True
    packet = {"kind": kind, "answer": wire, "ids": ids, **budget, **context}
    planned = (kind in ("code-combined", "code-repeated") and requested > 128
               and (type(wire) is dict or sum(len(reason.encode("utf-8", "surrogatepass"))
                                              for _, reason in context["screens"]) > 400_000))
    if planned:
        packet["screens"] = {"lengths": [[status, len(reason)] for status, reason in context["screens"]]}
    rows = native_rows("page-verify-answers", packet)
    if planned:
        rows = _joint_code_rows(rows, ids, context)
    if rows is not None and "sparse" in budget:
        rows = _restore_answer_gaps(kind, rows, ids)
    if rows is None or len(rows) != len(ids):
        return None
    keys = {"id", "verdict", "reason", "evidence"} if kind == "code" else {"id", "verdict", "reason"}
    for index, (row, key) in enumerate(zip(rows, ids)):
        if (set(row) != keys or not all(type(value) is str for value in row.values())
                or row["id"] != key or row["verdict"] not in VERDICTS):
            return None
        if kind == "code":
            if len(row["reason"]) > 300 or len(row["evidence"]) > 300:
                return None
        elif kind in ("code-combined", "code-repeated"):
            if not _valid_merge(context["screens"][index], row):
                return None
        elif len(row["reason"]) > 400:
            return None
    if order is not None:
        by_id = dict(zip(ids, rows))
        return [by_id[key] for key in order]
    return rows


def judge_loaded(items: list[dict], evidence: dict, images: dict[str, str], *, ask=chat) -> list[dict]:
    steps = evidence.get("steps", [])
    include_images = any("screenshots" in i.get("evidence", []) for i in items)
    view = _native_evidence_view(steps, evidence, include_images)
    if view is None:
        step_text = observation_step_text(steps) + "\nTIMELINE:\n" + timeline_text(evidence)
        selected = select_steps(steps) if include_images else []
    else:
        step_text, selected = view
    text = JUDGE_PROMPT.format(
        items=json.dumps([{k: i[k] for k in ("id", "claim", "phase", "evidence")} for i in items], indent=1),
        console=json.dumps(evidence.get("consoleErrors", [])),
        failed=json.dumps([r for r in evidence.get("failedRequests", []) if "favicon" not in r.get("url", "")]),
        primary=json.dumps(evidence.get("primaryAction")),
        steps=step_text)
    content: list[dict] = [{"type": "text", "text": text}]
    for step in selected:
        content.append({"type": "text", "text": f"Screenshot: {step['label']}"})
        content.append(image_part(images[step["screenshot"]]))
    reply = ask(JUDGE_MODEL, content, max_tokens=4000)
    labels = [step["label"] for step in steps]
    has_timeline = bool(evidence.get("timeline"))
    rows = _answer_rows("screen", items, reply, labels=labels, has_timeline=has_timeline,
                        observer_error=evidence.get("observerError"))
    if rows is not None:
        return [{**item, **row} for item, row in zip(items, rows)]
    answers = {a.get("id"): a for a in parse_array(reply) if isinstance(a, dict)}
    known = set(labels)
    results = []
    citations = []
    for item in items:
        answer = answers.get(item["id"], {})
        verdict = answer.get("verdict") if answer.get("verdict") in VERDICTS else "unobserved"
        reason = str(answer.get("reason") or "the judge gave no answer for this item")[:400]
        cited = str(answer.get("contradicting_step") or "")
        results.append({**item, "verdict": verdict, "reason": reason})
        citations.append(cited if verdict == "fail" else None)
    flags = None
    if any(cited is not None for cited in citations):
        flags = native_flags("page-verify-citation-flags", {
            "labels": labels, "has_timeline": has_timeline, "citations": citations,
        }, len(results))
    for index, (result, cited) in enumerate(zip(results, citations)):
        if cited is not None:
            grounded = flags[index] if flags is not None else cited in known or (
                has_timeline and cited.startswith("timeline"))
            if not grounded:
                result["verdict"] = "unobserved"
                result["reason"] = f"downgraded: a fail needs a contradicting step; judge said: {result['reason']}"[:400]
        if evidence.get("observerError"):
            result.update(verdict="unobserved", reason=f"observer failed: {evidence['observerError']}")
    return results


def judge(items: list[dict], evidence_dir: Path, *, ask=chat) -> list[dict]:
    evidence = json.loads((evidence_dir / "observations.json").read_text(encoding="utf-8"))
    return judge_loaded(items, evidence, load_images(evidence_dir, evidence), ask=ask)


CODE_JUDGE_PROMPT = """You are an independent code reviewer. Judge each item from the source code below ONLY.
For facing, find which local axis the model's front points along (geometry or comments), find how the per-frame
orientation is computed from the path direction, and work out whether the front ends up along the direction of
travel. Remember the engine's own conventions, for example in Three.js Object3D.lookAt aims a mesh's +Z at the
target (cameras and lights aim -Z) while Matrix4.lookAt(eye, target, up) builds the camera basis, whose Z axis
points from the target to the eye. For resting state, find what runs before the action starts. For attitude, find the pitch and roll applied during vertical rises and descents and judge whether the body stays level, except for a rocket or launch vehicle, which rises upright by design; heading follows the horizontal direction of travel, not a vertical one.
A direction that looks reversed may be intended: before failing it, find which end carries the heat shield, engine or landing legs. A capsule re-entering heat-shield first, or a booster landing tail-first, is correct; fail only when the code makes the wrong end lead against the stated intent.
Verdicts: pass (the code shows it holds), fail (the code shows it is false; cite file:line and quote the code),
unobserved (the code cannot decide it).
Answer with a JSON array of {{"id": ..., "verdict": ..., "reason": ..., "evidence": "file:line and quoted code"}} only.

ITEMS:
{items}

SOURCE (line numbered):
{source}
"""
SOURCE_SUFFIXES = {".js", ".jsx", ".mjs", ".ts", ".tsx", ".html", ".css"}
SOURCE_LIMIT = 150_000


SECRET_NAME = re.compile(r"(^\.env|secret|credential|password|token|\.pem$|\.key$)", re.IGNORECASE)


def source_candidates(project: Path) -> list[Path]:
    """Files git would track or could add (ignored files excluded); every file when not a git repo."""

    try:
        listed = subprocess.run(
            ["git", "-C", str(project), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, check=True, timeout=20).stdout
        return sorted(project / name for name in listed.decode(errors="ignore").split("\0") if name)
    except (OSError, subprocess.SubprocessError):
        return ordered_paths(project, "*", recursive=True)


def _source_size(file: dict) -> int:
    """Count the name and one separator per split line without materializing lines."""
    if "lines" in file:
        return len(file["name"]) + sum(len(line) + 1 for line in file["lines"])
    text = file["text"]
    unterminated = bool(text) and text[-1] not in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"
    return len(file["name"]) + len(text) - text.count("\r\n") + int(unterminated)


def _exceeds_source_budget(text, remaining):
    if len(text) > remaining:
        return True
    for number, line in enumerate(text.splitlines(), 1):
        remaining -= len(line) + len(str(number)) + 2 + (number > 1)
        if remaining < 0:
            return True
    return False


def _source_prefix(batch, prior=0):
    """Carry forward only the numbered body cost. Headers never consume the source limit."""
    if not batch:
        return None
    try:
        encoded = json.dumps(batch, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeError:
        return None
    if len(encoded) > 400_000:
        return None
    reply = NativeProbe.request("--completion-probe", "page-verify-source-packet", {
        "rows": batch, "prefix": True, **({"prior": prior} if prior else {}),
    })
    if type(reply) is not dict or set(reply) != {"text", "included", "used"}:
        return None
    text, indices, used = reply["text"], reply["included"], reply["used"]
    if (type(text) is not str or type(used) is not int or not 0 <= used <= SOURCE_LIMIT - prior
            or type(indices) is not list or len(indices) > len(batch)
            or not all(type(i) is int and 0 <= i < len(batch) for i in indices)
            or indices != sorted(set(indices))):
        return None
    if not indices:
        if text or used or not all(_exceeds_source_budget(row["text"], SOURCE_LIMIT - prior) for row in batch):
            return None
        return "", prior
    overhead = sum(5 + len(batch[i]["name"]) for i in indices) + len(indices) - 1
    if len(text) != used + overhead or not text.startswith(f"=== {batch[indices[0]]['name']}\n"):
        return None
    return text, prior + used


def _source_line_plan(batch, prior):
    """Keep wide source local. Only line counts and content lengths cross the wire."""
    # Numbering cannot shrink a body. Prove a whole-file skip from its
    # length alone, without allocating split lines or sending source text.
    lines, rows = [], []
    for file in batch:
        text = file["text"]
        if len(text) > SOURCE_LIMIT:
            lines.append([])
            rows.append([len(text)])
        else:
            group = text.splitlines()
            lines.append(group)
            rows.append([len(group), sum(map(len, group))])
    reply = NativeProbe.request("--completion-probe", "page-verify-source-packet", {
        "rows": rows, "prefix": True, **({"prior": prior} if prior else {}),
    })
    if type(reply) is not dict or set(reply) != {"numbers", "included", "used"}:
        return None
    numbers, indices, used = reply["numbers"], reply["included"], reply["used"]
    if (type(used) is not int or not 0 <= used <= SOURCE_LIMIT - prior
            or type(numbers) is not list or len(numbers) > max(map(len, lines))
            or type(indices) is not list or len(indices) > len(batch)
            or any(type(i) is not int or not 0 <= i < len(batch) for i in indices)
            or indices != sorted(set(indices))):
        return None
    costs = [0]
    for index, number in enumerate(numbers, 1):
        if type(number) is not str or number != f"{index}: ":
            return None
        costs.append(costs[-1] + len(number) + 1)
    included = set(indices)
    chunks, total = [], 0
    for index, row in enumerate(rows):
        if len(row) == 1:
            if index in included:
                return None
            continue
        count, content = row
        # A truncated prefix table must prove even its available part overflows.
        charge = content + max(0, costs[min(count, len(numbers))] - 1)
        if index not in included:
            if prior + total + charge <= SOURCE_LIMIT:
                return None
            continue
        if count > len(numbers) or total + charge > used:
            return None
        body = "\n".join(number + line for number, line in zip(numbers, lines[index]))
        chunks.append(f"=== {batch[index]['name']}\n{body}")
        total += charge
    return ("\n".join(chunks), prior + used) if total == used else None


def _source_wire_cost(file) -> tuple[int, int]:
    # Rust checks compact UTF-8. The launcher serializes ASCII escapes first,
    # including two surrogate escapes per supplementary character.
    if _source_size(file) > 400_000:
        return 400_001, 0
    try:
        compact = json.dumps(file, ensure_ascii=False, separators=(",", ":"))
        if compact.isascii() and "\x7f" not in compact:
            # Two fields: two colon spaces, one comma space, then ", ".
            return len(compact) + 1, len(compact) + 5
        return len(compact.encode()) + 1, len(json.dumps(file, ensure_ascii=True)) + 2
    except UnicodeError:
        return 400_001, 0


def collect_source(project: Path) -> str:
    """The project's own source, line numbered, without dependencies, builds, tests, secrets or links out of the project."""

    skip = {"node_modules", "dist", "build", "out", ".git", ".moru", "tests", "test", "coverage"}
    root = project.resolve()

    def admitted():
        for path in source_candidates(project):
            relative = path.relative_to(project)
            if (path.suffix not in SOURCE_SUFFIXES or path.is_symlink() or not path.is_file() or skip & set(relative.parts)
                    or ".test." in path.name or ".spec." in path.name or SECRET_NAME.search(path.name)
                    or not path.resolve().is_relative_to(root)):
                continue
            text = path.read_text(errors="ignore")
            yield {"name": str(relative), "text": text}

    chunks, total = [], 0

    def append_local(file):
        nonlocal total
        # read_text already normalized CRLF. Numbering cannot shrink the body.
        if len(file["text"]) > SOURCE_LIMIT - total:
            return
        lines = file["text"].splitlines()
        body = "\n".join(f"{n + 1}: {line}" for n, line in enumerate(lines))
        if total + len(body) <= SOURCE_LIMIT:
            total += len(body)
            chunks.append(f"=== {file['name']}\n{body}")

    files = admitted()
    if NativeProbe.available():
        # Reserve the largest continuation envelope, including the prior charge.
        envelope = len(json.dumps({"rows": [], "prefix": True, "prior": SOURCE_LIMIT})) - 2
        batch, size, wire = [], 1, envelope
        compact = False
        for file in files:
            length = len(file["text"])
            if compact and len(batch) < 1024 and size + length <= 400_000:
                batch.append(file)
                size += length
                continue
            raw, escaped = _source_wire_cost(file)
            wide = raw + 1 > 400_000 or envelope + escaped > 1024 * 1024
            if not compact and wide and length <= SOURCE_LIMIT - total and len(batch) < 1024:
                # Bound retained local text separately from the small plan.
                compact = True
                size, wire = 1 + sum(len(row["text"]) for row in batch), envelope
            cost = length if compact else raw
            escaped_cost = 0 if compact else escaped
            overflow = size + cost > 400_000 or wire + escaped_cost > 1024 * 1024
            # A large leading file has no pending packet to flush. Charge it
            # locally and let the next packet continue from the exact balance.
            if not batch and overflow:
                append_local(file)
                continue
            if len(batch) == 1024 or overflow:
                plan = compact or any(len(row["text"]) > SOURCE_LIMIT for row in batch)
                prefix = _source_line_plan(batch, total) if plan else _source_prefix(batch, total)
                if prefix is None:
                    files = chain(batch, (file,), files)
                    break
                packet, total = prefix
                if packet:
                    chunks.append(packet)
                if wide and length > SOURCE_LIMIT - total:
                    files = chain((file,), files)
                    break
                compact = wide
                cost, escaped_cost = (length, 0) if compact else (raw, escaped)
                batch, size, wire = [], 1, envelope
            batch.append(file)
            size += cost
            wire += escaped_cost
        else:
            plan = compact or any(len(row["text"]) > SOURCE_LIMIT for row in batch)
            if chunks or plan:
                tail = _source_line_plan(batch, total) if plan else _source_prefix(batch, total)
                if tail is not None:
                    if tail[0]:
                        chunks.append(tail[0])
                    return "\n".join(chunks)
            else:
                native = native_projection("page-verify-source-packet", batch)
                if native is not None:
                    return native
            files = iter(batch)

    for file in files:
        append_local(file)
    return "\n".join(chunks)


def _code_answer(items, source, ask):
    chosen = [i for i in items if "code" in i.get("evidence", [])]
    if not chosen or not source.strip():
        return [], None
    text = CODE_JUDGE_PROMPT.format(
        items=json.dumps([{"id": i["id"], "claim": i["claim"]} for i in chosen], indent=1), source=source)
    return chosen, ask(JUDGE_MODEL, text, max_tokens=3000)


def _valid_merge(screen, row):
    visual, text = screen
    final, reason = row["verdict"], row["reason"]
    if len(reason) > 600 or (visual != final and (visual == "fail" or final == "unobserved")):
        return False
    visual_reason = f"screens: {text}"
    if visual == final and final != "unobserved" and reason == visual_reason[:600]:
        return True
    prefix = (visual_reason + " | " if visual == final else "") + "code: "
    if not reason.startswith(prefix[:600]):
        return False
    # The displayed reason can end before a verified citation or its closing bracket.
    if len(reason) == 600:
        return True
    _, opening, evidence = reason[len(prefix):].partition(" [")
    return bool(opening) and evidence.endswith("]") and (final != "fail" or len(evidence) > 1)


def _judge_code_into(screens, items, source, *, ask):
    """Reconcile selected visual decisions without exporting source or item metadata."""
    chosen, reply = _code_answer(items, source, ask)
    if not chosen:
        return list(screens)
    rows = None
    if 0 < len(screens) <= 4096 and len(chosen) <= 4096 and NativeProbe.available():
        ids = [item["id"] for item in chosen]
        wanted = {key for key in ids if type(key) is str}
        selected = [(i, row) for i, row in enumerate(screens) if row["id"] in wanted]
        # A code verdict applies to every screen with the same ID, including screen-only copies.
        targets = [row for _, row in selected]
        if targets and all(type(key) is str for key in ids):
            observed = {row["id"] for row in targets}
            unmatched = [key for key in dict.fromkeys(ids) if key not in observed]
            facts = [[row["verdict"], row["reason"]] for _, row in selected]
            if all(v in VERDICTS and type(r) is str for v, r in facts):
                # The visual contribution follows "screens: " in a 600-character result.
                # Keep the original screen intact for fallback and unmatched rows.
                for fact in facts:
                    fact[1] = fact[1][:591]
                restore = None
                if len(targets) > 128:
                    # Reuse only identical visible decisions. Equal IDs with
                    # different screen evidence must still be merged separately.
                    unique = {}
                    restore = []
                    for target, (status, reason) in zip(targets, facts):
                        key = (target["id"], status, reason)
                        restore.append(unique.setdefault(key, len(unique)))
                    targets = [{"id": key} for key, _, _ in unique]
                    facts = [[status, reason] for _, status, reason in unique]
                kind = "code-repeated" if len(targets) > len(observed) else "code-combined"
                if len(targets) + len(unmatched) <= 4096:
                    extra = {"unmatched": unmatched} if unmatched else {}
                    rows = _answer_rows(kind, targets, reply, screens=facts, **extra)
                if rows is not None and restore is not None:
                    rows = [rows[index] for index in restore]
    if rows is None:
        return _combine_reference(screens, _code_reference(chosen, reply, probe_citations=False))
    merged = list(screens)
    for (index, screen), decision in zip(selected, rows):
        merged[index] = {**screen, **decision}
    return merged


def judge_code(items: list[dict], source: str, *, ask=chat) -> dict[str, dict]:
    """Verdicts for the items that name code as evidence, keyed by id."""

    chosen, reply = _code_answer(items, source, ask)
    if not chosen:
        return {}
    rows = _answer_rows("code", chosen, reply)
    if rows is not None:
        return {row["id"]: {key: row[key] for key in ("verdict", "reason", "evidence")} for row in rows}
    return _code_reference(chosen, reply, probe_citations=True)


def _code_reference(chosen, reply, *, probe_citations):
    answers = {a.get("id"): a for a in parse_array(reply) if isinstance(a, dict)}
    results = {}
    failures = {}
    for item in chosen:
        identifier = item["id"]
        answer = answers.get(identifier, {})
        verdict = answer.get("verdict") if answer.get("verdict") in VERDICTS else "unobserved"
        cited = str(answer.get("evidence") or "")
        if verdict == "fail":
            failures[identifier] = cited
        results[identifier] = {"verdict": verdict, "reason": str(answer.get("reason") or "")[:300],
                               "evidence": cited[:300]}
    flags = native_flags("page-verify-code-citation-flags", {"citations": list(failures.values())},
                         len(failures)) if failures and probe_citations else None
    for index, (identifier, cited) in enumerate(failures.items()):
        has_citation = flags[index] if flags is not None else re.search(r"\w[\w./-]*\.\w+:\d+", cited)
        if not has_citation:
            results[identifier]["verdict"] = "unobserved"
    return results


def combine(results: list[dict], code: dict[str, dict]) -> list[dict]:
    """Merge screenshot-based and code-based verdicts: a cited fail from either wins."""

    if results and type(code) is dict and code and all(type(key) is str for key in code):
        native = _merge_decisions(results, code)
        if native is not None:
            return native
    return _combine_reference(results, code)


def _merge_decisions(results, code):
    # Keep private metadata and unmatched rows local. No component beyond
    # the output limit can affect the joined display text.
    screens, selected, indexes = [], {}, []
    classes = {}
    compact = type(results) is list and len(results) > 128
    for index, row in enumerate(results):
        if type(row) is not dict or type(row.get("id")) is not str:
            return None
        key = row["id"]
        source = code.get(key)
        if source is None:
            continue
        if type(source) is not dict or type(source.get("evidence")) is not str:
            return None
        for item in (row, source):
            if (type(item.get("verdict")) is not str or item["verdict"] not in ("unobserved", "pass", "fail")
                    or type(item.get("reason")) is not str):
                return None
        visual = row["reason"][:600]
        decision = {field: source[field][:600] for field in ("verdict", "reason", "evidence")}
        if compact:
            # Identifiers select the local code answer but do not affect precedence or wording.
            facts = (row["verdict"], visual, decision["verdict"], decision["reason"], decision["evidence"])
            position = classes.setdefault(facts, len(screens))
            indexes.append((index, position))
            if position < len(screens):
                continue
            key = str(position)
        else:
            indexes.append((index, len(screens)))
        screens.append({"id": key, "verdict": row["verdict"], "reason": visual})
        selected[key] = decision
    if not screens:
        return list(results)
    if 128 < len(screens) <= 4096:
        rows = _planned_merges(screens, selected)
    else:
        rows = _text_merges(screens, selected)
    if rows is None:
        return None
    merged = list(results)
    for index, position in indexes:
        merged[index] = {**results[index], **rows[position], "id": results[index]["id"]}
    return merged


def _joint_code_rows(rows, ids, context):
    if not rows or len(rows) != 1 or set(rows[0]) != {"votes", "plan"}:
        return None
    votes, plan = rows[0]["votes"], rows[0]["plan"]
    if any(type(group) is not list or not group or any(type(row) is not dict for row in group)
           for group in (votes, plan)):
        return None
    unique = [*dict.fromkeys(ids), *context.get("unmatched", [])]
    decisions = _restore_answer_groups(votes, unique)
    if decisions is None or any(
        set(row) != {"id", "verdict", "reason", "evidence"} or not all(type(v) is str for v in row.values())
        or row["verdict"] not in VERDICTS or len(row["reason"]) > 300 or len(row["evidence"]) > 300
        for row in decisions
    ):
        return None
    screens = [dict(id=key, verdict=status, reason=text) for key, (status, text) in zip(ids, context["screens"])]
    merged = _planned_merges(screens, dict(zip(unique, decisions)), groups=plan)
    return [dict(row, id=key) for row, key in zip(merged, ids)] if merged else None


def _planned_merges(screens, selected, *, groups=None):
    # Distinct texts can exceed the request or response budget even after
    # exact deduplication. Equal character counts share a single rendering plan.
    sources = [selected[row["id"]] for row in screens]
    shapes = [[row["verdict"], source["verdict"], len(row["reason"]),
               len(source["reason"]), len(source["evidence"])]
              for row, source in zip(screens, sources)]
    if groups is None:
        groups = native_rows("page-verify-combine-verdicts", {"shapes": shapes})
    if not groups or len(groups) > len(shapes):
        return None
    rows = [None] * len(shapes)
    seen = set()
    first = -1
    for group in groups:
        if set(group) != {"indices", "verdict", "take"}:
            return None
        indices, verdict, take = group["indices"], group["verdict"], group["take"]
        if (type(indices) is not list or not indices or type(indices[0]) is not int
                or not first < indices[0] < len(rows) or type(take) is not list or len(take) != 7):
            return None
        first = indices[0]
        shape = tuple(shapes[first])
        visual, code, a, b, c = shape
        if shape in seen or verdict != max(visual, code, key=("unobserved", "pass", "fail").index):
            return None
        seen.add(shape)
        screen_label = "screens: " if verdict == visual else ""
        code_label = (" | code: " if screen_label else "code: ") if verdict == code else ""
        widths = (len(screen_label), a if screen_label else 0, len(code_label),
                  b if code_label else 0, 2 if code_label else 0, c if code_label else 0, int(bool(code_label)))
        left = 600
        for size, width in zip(take, widths):
            if type(size) is not int or size != min(left, width):
                return None
            left -= size
        previous = -1
        for index in indices:
            if (type(index) is not int or not previous < index < len(rows)
                    or rows[index] is not None or shapes[index] != shapes[first]):
                return None
            previous = index
            screen, source = screens[index], sources[index]
            parts = (screen_label, screen["reason"], code_label, source["reason"], " [", source["evidence"], "]")
            rows[index] = {"verdict": verdict, "reason": "".join(part[:n] for part, n in zip(parts, take))}
    return rows if all(rows) else None


def _text_merges(screens, selected):
    rows = native_rows("page-verify-combine-verdicts", {"results": screens, "code": selected})
    if rows is None or len(rows) != len(screens):
        return None
    priority = ("unobserved", "pass", "fail")
    for screen, row in zip(screens, rows):
        source = selected[screen["id"]]
        expected = max(screen["verdict"], source["verdict"], key=priority.index)
        parts = []
        if screen["verdict"] == expected:
            parts.append(f"screens: {screen['reason']}")
        if source["verdict"] == expected:
            parts.append(f"code: {source['reason']} [{source['evidence']}]")
        if (row.keys() != screen.keys() or row["id"] != screen["id"]
                or row["verdict"] != expected
                or row["reason"] != " | ".join(parts)[:600]):
            return None
    return rows


def _combine_reference(results, code):
    merged = []
    for result in results:
        verdict_code = code.get(result["id"])
        if verdict_code is None:
            merged.append(result)
            continue
        visual, by_code = result["verdict"], verdict_code["verdict"]
        if "fail" in (visual, by_code):
            final = "fail"
        elif "pass" in (visual, by_code):
            final = "pass"
        else:
            final = "unobserved"
        reasons = {"fail": [], "pass": [], "unobserved": []}
        reasons[visual].append(f"screens: {result['reason']}")
        reasons[by_code].append(f"code: {verdict_code['reason']} [{verdict_code['evidence']}]")
        merged.append({**result, "verdict": final, "reason": " | ".join(reasons[final] or reasons[visual])[:600]})
    return merged
