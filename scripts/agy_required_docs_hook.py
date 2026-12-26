#!/usr/bin/env python3
"""agy PreInvocation hook: hand the model its run's unread required docs.

Owner: delivery of required docs on Antigravity (agy), which has no file-edit
gate to carry them. Allowed imports: the standard library, agent_required_doc_delivery,
agent_runtime_session, run states and native transcript facts. Forbidden: blocking the
turn, writing outside the run's delivery marker. Callers/tests:
`agy_hook_adapter.pre_invocation` (via the durable `moru` hook in
`~/.gemini/config/hooks.json`, installed by `support.agy_setup`);
`tests/test_agy_required_docs_hook.py`, `tests/test_agy_invocation_context.py`.
Verification: that test module; contract captured from agy 1.x on 2026-11-05
(stdin `conversationId`, `workspacePaths`, `transcriptPath`; stdout
`injectSteps[].systemMessage.systemMessage`, unknown fields make agy reject the hook).

agy runs this before every model call, so the docs arrive right after `start`
binds a run to the conversation, and again after a compaction: agy records one
as a `CHECKPOINT` step, which `agent_required_doc_delivery.is_compaction` knows.
A doc counts as read when a `read_file` call took the whole file since the last
compaction. agy keeps tool output in separate files, so this credits the call,
not its result; a failed read is therefore still credited. Any failure answers
`{}` so the turn is never blocked.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support.native_doc_transcript import (
    NativeDocTranscript, agy_delivery_request, agy_delivery_stdout, agy_invocation,
)

READ_TOOLS = {"read_file", "view_file"}


def read_in_context(transcript: Path, rules: Path, texts: dict[str, str]) -> set[str]:
    """Docs a whole-file read call named since the last compaction."""
    if not texts:
        return set()
    native = NativeDocTranscript.agy_covered(transcript, rules, list(texts))
    return native if native is not None else _read_in_context_python(transcript, rules, texts)


def _read_in_context_python(transcript: Path, rules: Path, texts: dict[str, str]) -> set[str]:
    if not transcript.is_file():
        return set()
    from agent_required_doc_delivery import is_compaction

    wanted = {_resolved(str(rules / doc)): doc for doc in texts}
    covered: set[str] = set()
    with transcript.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"tool_calls"' not in line and '"CHECKPOINT"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if is_compaction(row):
                covered.clear()
                continue
            for call in (row.get("tool_calls") or []) if isinstance(row, dict) else []:
                args = call.get("args") if isinstance(call, dict) else None
                if call.get("name") in READ_TOOLS and isinstance(args, dict) and set(args) == {"Path"}:
                    doc = wanted.get(_resolved(_unquoted(args["Path"])))
                    if doc and not _changed_since(rules / doc, row.get("created_at")):
                        covered.add(doc)
    return covered


def _unquoted(value: object) -> str:
    """The compact transcript stores each argument JSON-encoded: `"\\"/a/b\\""`."""

    text = str(value)
    if len(text) >= 2 and text[0] == text[-1] == '"':
        try:
            decoded = json.loads(text)
        except ValueError:
            return text
        return decoded if isinstance(decoded, str) else text
    return text


def _resolved(path: str) -> Path:
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError):
        return Path(path)


def _changed_since(path: Path, stamp: object) -> bool:
    """Whether the doc was written after the step that read it (a stale read proves nothing)."""

    try:
        read_at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
        return path.stat().st_mtime > read_at
    except (OSError, ValueError):
        return False


class InvocationContext(NamedTuple):
    """What one native request proved for this model step; anything left out is read on its own."""

    compactions: int | None
    request: tuple[str, list[str], str] | None
    runs: dict[str, Path | None]


def invocation_context(payload: dict) -> InvocationContext:
    """Read a model step's compaction count, request and the active run of each workspace together."""

    try:
        from agent_run_states import ACTIVE_RUN_STATES
        from agent_runtime_session import launcher_binding_decides_run

        found = agy_invocation(payload, None if launcher_binding_decides_run() else sorted(ACTIVE_RUN_STATES))
        if found is not None:
            request, compactions, rows = found
            identity = {"runtime": "antigravity", "session_id": request[0]}
            replayed = {place: _proven_run(Path(place), row, identity) for place, row in zip(request[1], rows)}
            return InvocationContext(compactions, request, {
                place: evidence for place, (proven, evidence) in replayed.items() if proven})
    except Exception:  # noqa: BLE001 - every fact can still be read on its own
        pass
    return InvocationContext(None, None, {})


def _proven_run(workspace: Path, row: object, identity: dict) -> tuple[bool, Path | None]:
    """Replay a native run row: the same nearest project, and a claim this conversation holds."""

    if type(row) is not dict or set(row) != {"project", "claim"} or not workspace.is_absolute():
        return False, None
    from agent_required_doc_delivery import _nearest_registry_project_python
    from agent_runtime_session import proven_claim

    named, nearest = row["project"], _nearest_registry_project_python(workspace)
    if not nearest:
        return named is None and row["claim"] is None, None
    if type(named) is not str or Path(named) != nearest[0]:
        return False, None
    return proven_claim(nearest[0].resolve(), row["claim"], identity)


def respond(payload: dict, evidence_for=None, context: InvocationContext | None = None) -> dict:
    """The hook's stdout object for one PreInvocation payload."""

    request = (context and context.request) or agy_delivery_request(payload=payload)
    return _respond(payload, evidence_for, request, context.runs if context else None)


def _respond(payload: dict, evidence_for, request: tuple[str, list[str], str] | None,
             runs: dict[str, Path | None] | None = None) -> dict:
    return _injection(_delivered_text(payload, evidence_for, request, runs))


def _injection(text: str) -> dict:
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text else {}


def _delivery_order(workspaces: list[str], runs: dict[str, Path | None]) -> list[str]:
    """Only a proven absence excludes a slot. Unknown slots still need live resolution."""
    if not runs:
        return workspaces
    if not 2 <= len(workspaces) <= 8:
        return [place for place in workspaces if place not in runs or runs[place] is not None]
    states = ["resolve" if place not in runs else "absent" if runs[place] is None else "bound"
              for place in workspaces]
    indices = [i for i, state in enumerate(states) if state != "absent"]
    if not indices or len(indices) == len(states):
        return workspaces if indices else []
    try:
        from support.native_probe_transport import NativeProbe

        reply = NativeProbe.request("--completion-probe", "agy-delivery-order", {"states": states})
        if (type(reply) is dict and reply == {"indices": indices}
                and all(type(i) is int for i in reply["indices"])):
            indices = reply["indices"]
    except Exception:  # A failed probe must not suppress owed documents.
        pass
    return [workspaces[i] for i in indices]


def _delivered_text(payload: dict, evidence_for, request: tuple[str, list[str], str] | None,
                    runs: dict[str, Path | None] | None = None) -> str:
    try:
        from agent_required_doc_delivery import delivery_text

        if request is None:
            conversation = str(payload.get("conversationId") or "")
            workspaces = [str(path) for path in payload.get("workspacePaths") or []]
        else:
            conversation, workspaces, transcript = request
        if not conversation or not workspaces:
            return ""
        if evidence_for is None:
            import agent_runtime_session

            identity = {"runtime": "antigravity", "session_id": conversation}
            evidence_for = lambda project: agent_runtime_session.resolve_runtime_evidence(project, identity)  # noqa: E731
        text, runs = "", runs or {}
        for workspace in _delivery_order(workspaces, runs):
            if request is None:
                transcript = str(payload.get("transcriptPath") or "")
            edit = {"tool_name": "Edit", "cwd": workspace,
                    "transcript_path": transcript,
                    "tool_input": {"file_path": workspace}}
            text = delivery_text(edit, evidence_for, read_in_context, agy=True, evidence=runs.get(workspace))
            if text:
                break
    except Exception:  # noqa: BLE001 - delivery is advisory and must never block a turn
        return ""
    return text


def _python_payload(raw: str) -> dict:
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        payload = {}
    return payload if isinstance(payload, dict) else {}


def _reuse_mask(rows: list[dict[str, bool]]) -> list[bool]:
    # A registered project without a claim still needs the live resolver.
    expected = [row["proven"] and (row["bound"] or not row["registered"]) for row in rows]
    if not any(expected) or all(expected):
        return expected
    try:
        from support.native_probe_transport import NativeProbe

        reply = NativeProbe.request("--completion-probe", "agy-delivery-reuse", {"rows": rows})
        if (type(reply) is dict and reply == {"reuse": expected}
                and all(type(flag) is bool for flag in reply["reuse"])):
            return reply["reuse"]
    except Exception:  # Keep replayed evidence even when the probe fails.
        pass
    return expected


def _standalone_runs(request: tuple[str, list[str], str] | None) -> dict[str, Path | None]:
    """Batch multi-root lookups only. Unknown rows keep the ordinary session resolver."""
    if not request or not request[0] or not 2 <= len(request[1]) <= 8:
        return {}
    try:
        from agent_run_states import ACTIVE_RUN_STATES
        from agent_runtime_session import launcher_binding_decides_run
        from support.native_probe_transport import NativeProbe

        if launcher_binding_decides_run():
            return {}
        session, places, _ = request
        reply = NativeProbe.request("--completion-probe", "agy-delivery-runs", {
            "session": session, "workspaces": places, "states": sorted(ACTIVE_RUN_STATES)})
        if (type(reply) is not dict or set(reply) != {"session", "runs"}
                or reply["session"] != session or type(reply["runs"]) is not dict
                or set(reply["runs"]) != set(places)):
            return {}
        identity = {"runtime": "antigravity", "session_id": session}
        candidates, flags = [], []
        for place, row in reply["runs"].items():
            proven, evidence = _proven_run(Path(place), row, identity)
            candidates.append((place, evidence))
            flags.append({"proven": proven, "bound": evidence is not None,
                          "registered": proven and row["project"] is not None})
        return dict(pair for pair, reuse in zip(candidates, _reuse_mask(flags)) if reuse)
    except Exception:  # noqa: BLE001 - no delivery or marker writes have happened yet
        return {}


def main() -> int:
    raw = sys.stdin.read()
    request = agy_delivery_request(raw=raw)
    payload = _python_payload(raw) if request is None else {}
    text = _delivered_text(payload, None, request, _standalone_runs(request))
    output = agy_delivery_stdout(text)
    # Retry encoding only. The delivery marker may already have been stored.
    sys.stdout.write(output if output is not None else json.dumps(_injection(text)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
