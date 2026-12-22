"""Deriving the acceptance checklist from the user's request."""

from __future__ import annotations

import json
import os
import re

from verify_backend import chat
from verify_evidence import native_flags, native_rows
from support.native_probe_transport import NativeProbe

DERIVE_MODEL = os.environ.get("MORU_VERIFY_DERIVE_MODEL", "openai/gpt-5.4")
GENERIC_ITEMS = [
    {"id": "loads-clean", "claim": "The page loads and runs without uncaught errors or failed script requests.",
     "phase": "any", "evidence": ["console"], "source": "generic"},
    {"id": "action-responds", "claim": "Using the page's main action visibly changes its state.",
     "phase": "during_action", "evidence": ["text", "screenshots"], "source": "generic"},
    {"id": "input-reaches-controls", "claim": "Pointer input reaches the visible controls and the scene: nothing invisible sits over them.",
     "phase": "any", "evidence": ["input"], "source": "generic"},
]

DERIVE_PROMPT = """You turn a user's request for a web page into acceptance items that a third party can
check by watching the running page: screenshots over time, the page's visible text, and console errors.

Rules:
- Every item states one observable fact that must be true for the request to be satisfied.
- Include conditions the request implies even when unstated: a "ready" or "before" state must differ from the
  running state; a subject said to stay visible must be in frame in every state; motion must look coherent with
  the subject (no reversed, mirrored or teleporting movement); things said to return must end where they began.
- Before answering, consider each of these generic implied conditions and include the ones that apply to this
  request (skip those that do not): (1) resting state before the action differs from the active state, with
  nothing that belongs to the active state already running; (2) a moving subject faces its direction of travel and
  never moves backwards, sideways or teleports unless asked; (3) the subject stays in frame in every camera or view
  mode the page offers, while it moves; (4) motion looks continuous, with plausible acceleration and deceleration
  rather than a constant-speed jump; (5) things said to return end where they began; (6) the offered controls
  actually change what they claim to change; (7) a vehicle that rises or descends vertically keeps its body level
  (pitch near zero) and does not stand on its tail, dive nose-first or fall like a rocket unless the request asks
  for that (a rocket or launch vehicle rises upright and may return tail-first, so judge its attitude against its flight path), and its pitch and roll stay plausible through every phase.
- Phrase each item so the available evidence can settle it. Pictures show only a few moments (the start, about 3, 6\n  and 10 seconds after the action, after each control, a touch-sized view after the action and near the end), so write\n  'at the sampled moments' for whole-sequence claims; a numeric text timeline every half second shows continuity;\n  code shows what a picture cannot. An item that no evidence can ever settle only produces a permanent failure.\n- Add nothing the request does not imply. No visual taste judgements such as "beautiful".
- At most 10 items. Each item: id (short kebab-case), claim, phase (initial | during_action | after_action | any),
  evidence (a non-empty subset of: screenshots, text, console, code). Use code for anything a screenshot cannot
  show: which way a subject's front points versus its travel direction, coordinate conventions, and whether
  things that belong to the active state are already running in the resting state.
Answer with a JSON array only.

REQUEST:
{request}
"""


def parse_array(text: str) -> list:
    match = re.search(r"\[.*\]", text, re.S)
    if not match:
        raise ValueError("no JSON array in the model answer")
    value = json.loads(match.group(0))
    if not isinstance(value, list):
        raise ValueError("answer is not an array")
    return value


_EVIDENCE_KINDS = {"screenshots", "text", "console", "code"}


def _valid_derived(rows) -> bool:
    return type(rows) is list and len(rows) <= 10 and all(
        type(row) is dict and set(row) == {"id", "claim", "phase", "evidence", "source"}
        and all(type(row[key]) is str for key in ("id", "claim", "phase"))
        and re.fullmatch(r"[a-z0-9-]{0,48}", row["id"]) is not None
        and 0 < len(row["claim"]) <= 300 and bool(row["phase"])
        and row["source"] == "derived"
        and type(row["evidence"]) is list and row["evidence"]
        and all(type(kind) is str and kind in _EVIDENCE_KINDS for kind in row["evidence"])
        for row in rows
    )


def clean_items(raw: list) -> list[dict]:
    if type(raw) is list and raw:
        native = native_rows("page-verify-checklist-items", {"items": raw})
        if _valid_derived(native):
            return native
    return _clean_reference(raw)


def _clean_reference(raw: list) -> list[dict]:
    items = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("claim"):
            continue
        evidence = [e for e in entry.get("evidence", []) if e in _EVIDENCE_KINDS]
        items.append({"id": re.sub(r"[^a-z0-9-]+", "-", str(entry["id"]).lower()).strip("-")[:48],
                      "claim": str(entry["claim"])[:300], "phase": str(entry.get("phase") or "any"),
                      "evidence": evidence or ["screenshots"], "source": "derived"})
    return items[:10]


MENU_ITEMS = [{
    "id": "body-level-in-vertical-phases",
    "claim": ("When the vehicle rises or descends vertically (takeoff, landing, hover), its body stays level (pitch near "
              "zero); it does not stand on its tail, dive nose-first or fall like a rocket unless the request asks for that."),
    "phase": "during_action", "evidence": ["code", "screenshots"], "source": "menu",
    "applies": r"take.?off|landing|\bland\b|lift.?off|hover|ascen|descen|vtol|\bfl(?:y|ies|ight)\b|aircraft|spaceship|drone",
    # A rocket or capsule rises upright and returns tail-first by design: a level body is the wrong standard for it.
    "excludes": r"\brockets?\b|booster|launch vehicle|capsule|saturn|falcon|artemis|starship",
    "covered": r"level|pitch|nose|attitude|tail",
}, {
    "id": "scene-follows-drag-and-wheel",
    "claim": ("In the default view, dragging over the scene and scrolling the wheel move or zoom the camera as the page's "
              "orbit and zoom controls promise (compare pointer-drag-before, pointer-drag-after and pointer-wheel-after)."),
    "phase": "during_action", "evidence": ["screenshots"], "source": "menu",
    "applies": r"orbit|zoom|\bdrag|rotate|\bpan\b|camera control|touch|swipe|mouse",
    "covered": r"drag|wheel|pointer|swipe",
}]


def _menu_rules() -> list[list[str]]:
    return [[row["applies"], row["covered"], row.get("excludes", "")] for row in MENU_ITEMS]


def _with_menu(items: list[dict], flags: list[bool]) -> list[dict]:
    extra = [{k: m[k] for k in ("id", "claim", "phase", "evidence", "source")}
             for m, include in zip(MENU_ITEMS, flags) if include]
    return [*items, *extra]


def _menu_flags(request, observed):
    if type(request) is not str or len(request) > 65_536 or len(observed) > 1024 * 1024:
        return None
    rules = _menu_rules()
    operation = "page-verify-menu-coverage"
    payload = {"request": request, "observed": observed, "rules": rules}
    # Most checklists fit even with 12-byte JSON escapes. For larger inputs
    # measure in small pieces so the size check cannot expand the whole string.
    if len(request) + len(observed) > 80_000:
        size = len(json.dumps({**payload, "observed": ""}))
        for start in range(0, len(observed), 16_384):
            size += len(json.dumps(observed[start:start + 16_384])) - 2
            if size > 1024 * 1024:
                break
        else:
            return native_flags(operation, payload, len(rules))
    else:
        return native_flags(operation, payload, len(rules))

    # Only the first part needs the request. Later coverage can remove
    # candidates, but must never reopen an exclusion or a previous match.
    end = 16_384
    payload["observed"] = observed[:end]
    flags = native_flags(operation, payload, len(rules))
    while flags and any(flags) and end < len(observed):
        # Longest literal in the signature-checked coverage rules is "attitude".
        start = end - 7
        end = min(start + 65_536, len(observed))
        next_flags = native_flags(operation, {
            "eligible": flags, "observed": observed[start:end], "rules": rules,
        }, len(rules))
        if next_flags is None or any(now and not prior for now, prior in zip(next_flags, flags)):
            return None
        flags = next_flags
    return flags


def ensure_menu_items(request: str, items: list[dict]) -> list[dict]:
    """Add a standard item when the request calls for it and the derivation left it out.

    The derivation prompt lists generic implied conditions but the model decides which to
    include, and it omitted vehicle attitude on a request about takeoff and landing.
    """

    observed = " ".join(f"{i['id']} {i['claim']}" for i in items)
    have = observed.lower()
    flags = _menu_flags(request, have)
    if flags is None:
        flags = [bool(re.search(m["applies"], request, re.I) and not re.search(m["covered"], have)
                      and not (m.get("excludes") and re.search(m["excludes"], request, re.I)))
                 for m in MENU_ITEMS]
    return _with_menu(items, flags)


def _planned_items(plan: dict) -> list[dict] | None:
    keep, derived = plan["generic"], plan["derived"]
    if (not _valid_derived(derived) or type(keep) is not list or len(keep) > len(GENERIC_ITEMS)
            or not all(type(i) is int for i in keep)):
        return None
    seen = {row["id"] for row in derived}
    if keep != [i for i, item in enumerate(GENERIC_ITEMS) if item["id"] not in seen]:
        return None
    return [*(GENERIC_ITEMS[i] for i in keep), *derived]


def _indexed_checklist(raw: list) -> tuple[str | dict[str, str], list[int]] | None:
    """Intern only observed fields of parsed JSON, keeping nested object order."""
    if not 0 < len(raw) <= 4096:
        return None
    slots, order = {}, []
    remaining = 1024 * 1024 - 2
    fields = ("id", "claim", "phase", "evidence")
    for entry in raw:
        row = {k: entry[k] for k in fields if k in entry} if type(entry) is dict else None
        try:
            key = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (ValueError, RecursionError):
            return None
        if key not in slots:
            remaining -= len(key) + bool(slots)
            if remaining < 0:
                return None
            slots[key] = len(slots)
        order.append(slots[key])
    text = "[" + ",".join(slots) + "]"
    # Long definitions require streaming validation of the entire tail.
    # An older reader must decline rather than process a partial array.
    return ({"stream": text} if len(text) > 65_536 else text), order


def _share_checklist_claims(payload, text):
    # A definition may fit in UTF-8 while the transport escapes each character
    # to six or twelve bytes. Leave every fitting legacy request alone.
    size = len(json.dumps({**payload, "answer": {"stream": ""}}))
    for start in range(0, len(text), 16384):
        size += len(json.dumps(text[start:start + 16384])) - 2
        if size > 1024 * 1024:
            break
    else:
        return None
    try:
        rows = json.loads(text)
    except (ValueError, RecursionError):
        return None
    slots = {}
    uses = 0
    for row in rows:
        if row is None or "claim" not in row:
            continue
        claim = row["claim"]
        if type(claim) is not str:
            return None
        row["claim"] = slots.setdefault(claim, len(slots))
        uses += 1
    if uses <= len(slots):
        return None
    try:
        definitions = json.dumps(rows, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (ValueError, RecursionError):
        return None
    return {"definitions": definitions, "claim_table": list(slots)}


def _native_checklist(request: str, answer: str | dict[str, str], *,
                      order: list[int] | None = None) -> list[dict] | None:
    data = {"answer": answer, "ids": [item["id"] for item in GENERIC_ITEMS]}
    if type(request) is str and len(request) <= 65_536:
        mode = ({"kind": "checklist-menu"} if order is None else
                {"kind": "checklist-indexed", "order": order})
        payload = {
            **data, **mode, "request": request, "rules": _menu_rules(),
            "claims": [item["claim"] for item in GENERIC_ITEMS],
        }
        shared = _share_checklist_claims(payload, answer["stream"]) if type(answer) is dict and order else None
        if shared is not None:
            payload["answer"] = shared
        plan = NativeProbe.request("--completion-probe", "page-verify-answers", payload)
        expected = {"generic", "derived", "flags"}
        if type(answer) is dict:
            if (order is None or type(plan) is not dict or type(plan.get("processed")) is not int
                    or plan["processed"] != len(order)):
                return None
            expected.add("processed")
            if shared is not None:
                if type(plan.get("claim_count")) is not int or plan["claim_count"] != len(shared["claim_table"]):
                    return None
                expected.add("claim_count")
        if type(plan) is dict and set(plan) == expected:
            flags = plan["flags"]
            if type(flags) is list and len(flags) == len(MENU_ITEMS) and all(type(f) is bool for f in flags):
                items = _planned_items(plan)
                if items is not None:
                    return _with_menu(items, flags)
    if order is not None:
        # A legacy probe would treat the definitions as the complete checklist.
        return None
    # Older probes can still clean the same answer without menu coverage.
    plan = NativeProbe.request("--completion-probe", "page-verify-answers", {**data, "kind": "checklist"})
    if type(plan) is dict and set(plan) == {"generic", "derived"}:
        items = _planned_items(plan)
        if items is not None:
            return ensure_menu_items(request, items)
    return None


def derive_checklist(request: str, *, ask=chat) -> list[dict]:
    answer = ask(DERIVE_MODEL, DERIVE_PROMPT.format(request=request))
    if type(answer) is str and len(answer) <= 65_536 and NativeProbe.available():
        planned = _native_checklist(request, answer)
        if planned is not None:
            return planned
    raw = parse_array(answer)
    if (type(answer) is str and 65_536 < len(answer) <= 1024 * 1024
            and type(request) is str and len(request) <= 65_536 and NativeProbe.available()
            and (batch := _indexed_checklist(raw)) is not None):
        planned = _native_checklist(request, batch[0], order=batch[1])
        if planned is not None:
            return planned
        derived = _clean_reference(raw)
    else:
        derived = clean_items(raw)
    seen = {item["id"] for item in derived}
    return ensure_menu_items(request, [*(item for item in GENERIC_ITEMS if item["id"] not in seen), *derived])
