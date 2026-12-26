"""Start guidance and the review hook's accepted argument shape.

A runtime session can outlive a model's context, and workers can share its
session identifier. Start therefore prints its guidance on every invocation:
the presence of an earlier output file does not prove this agent saw it.
"""

from __future__ import annotations

from typing import Any, Iterable

from support.native_probe_transport import NativeProbe

REVIEW_SCOPE_CHOICES: tuple[str, ...] = (
    "working-tree", "pathspec", "no-change", "repo-hygiene", "local-config", "commit-range",
)
REVIEW_SCOPES_NEEDING_PATH = frozenset({"pathspec", "local-config"})
REVIEW_RANGE_SCOPE = "commit-range"
STRUCTURE_FLAG = "--structure-review-evidence"


# Only replace known explanatory prose. Dynamic evidence, unknown notices,
# document paths, review arguments and authorization limits pass through.
_SHORT = {
    "    structured counts (optional": "    Counts include skips. Require passed>0, failed=0, exit_code=0.",
    "Work continuity:": (
        "Work continuity: retain unchanged context and checks. Completed runs require --continue-from, "
        "paused goals explicit resume. Work grants no authority or remote evidence."
    ),
    "Closeout reuse:": (
        "Closeout reuse: retain checks only for unchanged HEAD, bytes, target and freshness. "
        "One evidenced repair, then affected checks and incremental review. Reuse review audit."
    ),
    "Reading boundary:": (
        "Reading boundary: read required docs fully. Reuse unchanged available reads. "
        "References only for unresolved in-scope questions."
    ),
    "continuation work state:": "continuation work state: checkpoint on interruption, scope change or handoff.",
    "copyable checkpoint command:": "checkpoint --work-template for JSON, --work-shape for fields and limits.",
    "    causal_v1 requires": "    causal_v1 requires alignment_evidence, causal_assessment and learning_decision with observed checks.",
    "    decision_v1 requires": (
        "    decision_v1 requires memory_decision=stored|not_needed and memory_reason. "
        "Stored requires verified memory_record=<id>:<digest> and write authority."
    ),
}


def _native_review_guidance(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "hook-review-guidance-policy", payload)
    return reply if type(reply) is dict else None


def start_brief(lines: list[str], *, repeated: bool) -> list[str]:
    """Condense successful starts only. Never use a previous receipt as admission."""
    if len(lines) <= 4096 and all(isinstance(line, str) for line in lines):
        reply = _native_review_guidance({"kind": "start_brief", "lines": list(lines), "repeated": bool(repeated)})
        expected_prefix = "Same run refreshed." if repeated else "Optional start flag:"
        if (
            reply is not None
            and set(reply) == {"lines"}
            and type(reply["lines"]) is list
            and reply["lines"]
            and all(type(item) is str for item in reply["lines"])
            and reply["lines"][0].startswith(expected_prefix)
        ):
            return reply["lines"]
    result = ["Same run refreshed. Use existing run id and evidence. Fields: gate-batch --template." if repeated else
              "Optional start flag: --verbose for full guidance and references. Fields: gate-batch --template."]
    for line in lines:
        if line.startswith(("Global lessons:", "Recurring block:", "Why these hooks:",
                            "Doc takeaway: add review", "Performance: batch ready gates", "    capture: ",
                            "    work fields, limits", "  work fields, limits")):
            continue
        if line.startswith("Gates requiring named fields"):
            line = "Gate fields: --field name=value or gate-batch --gate-record JSON. Use observed results only." + (
                " Local evidence:" + line.partition(" Local evidence:")[2] if " Local evidence:" in line else "")
        if repeated and line.startswith(("Work continuity:", "Closeout reuse:", "continuation work state:",
                                         "copyable checkpoint command:", "Observed counts only",
                                         "    wording --", "Checkpoint input:")):
            continue
        result.append(next((short for prefix, short in _SHORT.items() if line.startswith(prefix)), line))
    return result


def review_shape_line(required_flags: Iterable[str]) -> str:
    """One line naming the review hook's accepted argument shape."""

    flags = list(required_flags)
    if len(flags) <= 4096 and all(isinstance(flag, str) for flag in flags):
        reply = _native_review_guidance({"kind": "review_shape_line", "required_flags": flags})
        if (
            reply is not None
            and set(reply) == {"line"}
            and type(reply["line"]) is str
            and reply["line"].startswith("Review shape: review --review-outcome pass|findings ")
            and "--review-scope " in reply["line"]
            and all(f'{flag} "<text>"' in reply["line"] for flag in flags)
        ):
            return reply["line"]
    scopes = []
    for scope in REVIEW_SCOPE_CHOICES:
        if scope in REVIEW_SCOPES_NEEDING_PATH:
            scope += " (+--review-path)"
        elif scope == REVIEW_RANGE_SCOPE:
            scope += " (+--review-base/--review-head)"
        scopes.append(scope)
    required = " ".join(f'{flag} "<text>"' for flag in flags)
    structure = "" if STRUCTURE_FLAG in flags else (
        f" [{STRUCTURE_FLAG} \"owner: ...; allowed imports: ...; forbidden imports: ...; "
        "callers/tests: ...; verification: ...\" if changed dev files exceed size limits "
        "or a multi-role package changes]"
    )
    return (
        f"Review shape: review --review-outcome pass|findings {required}{structure} "
        '[--allow-vibeguard-review "<reason>" when VibeGuard overall is Needs review (also pass to finish)] '
        "(evidence text, not a file path); --review-scope "
        + "|".join(scopes) + " (default working-tree)."
    )


def compact_action_brief(command: str) -> list[str]:
    """Return an inline fast-track brief for small-change and writing runs."""
    if isinstance(command, str):
        reply = _native_review_guidance({"kind": "compact_action_brief", "command": command})
        expects_brief = command in {"writing", "editorial", "small-change"}
        if (
            reply is not None
            and set(reply) == {"lines"}
            and type(reply["lines"]) is list
            and all(type(item) is str for item in reply["lines"])
            and bool(reply["lines"]) == expects_brief
        ):
            return reply["lines"]
    if command in {"writing", "editorial"}:
        return [
            "Writing fast-track brief: Draft-First human-voice prose (audience/voice + 1-sentence thesis -> "
            "concrete scene & active actors -> holistic paragraph flow & read-aloud check); no code tests "
            "or review hook required; record `retrospective check` via `gate-batch` and run `finish`."
        ]
    if command != "small-change":
        return []
    return [
        "Small-change fast-track brief: max 4 changed files (including tests/docs) and 1 owner; "
        "no manual alignment, cycle, or split-decision gate; run `next` anytime to print "
        "suggested test selectors and the exact next gate-batch/review/finish command."
    ]
