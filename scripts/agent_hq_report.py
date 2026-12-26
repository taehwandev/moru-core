"""Emit an atomic, bounded HQ finish report for HQ-originated runs.

Owner: Moru Core to Moru HQ finish-report bridge.
Allowed imports: standard library and local native probe transport.
Forbidden imports: lifecycle gates, workflow validators, provider runtimes.
Callers/tests: scripts/agent-finish-check.py, scripts/agent-preflight.py,
scripts/agent_work_continuity.py, scripts/agent_gate_reuse.py and the
`decision` CLI below; tests/test_agent_hq_report.py.
Verification: unit tests in tests/test_agent_hq_report.py.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe

SCHEMA_VERSION = 1
MAX_REPORT_BYTES = 500
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
# Only these texts shrink to fit the cap; runId, projectId and taskId are never
# touched, so a multi-byte (for example Korean) question cannot blank them.
_SHRINK_FIELDS = ("evidence", "result", "decisionNeeded", "operatorLabel")
_ELLIPSIS = "\u2026"
# A decision question keeps at least this many bytes while other text or
# options can give way; options are dropped before the question shrinks further.
QUESTION_FLOOR_BYTES = 180
MAX_DECISION_OPTIONS = 3
MAX_OPTION_CHARS = 60
_DECISION_CLI_FLAGS = ("--help", "--project", "--question", "--evidence", "--result", "--option")
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")
_FINISH_ENVELOPE_KEYS = frozenset({
    "schema", "runId", "projectId", "taskId", "operatorLabel",
    "status", "result", "evidence", "decisionNeeded", "finishedAt",
})
_DECISION_ENVELOPE_KEYS = _FINISH_ENVELOPE_KEYS | {"decisionOptions"}


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_hq_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def validate_hq_cli_args(argv: list[str]) -> dict[str, Any]:
    """Fail-closed CLI argument classification mirroring argparse for agent_hq_report."""
    def _res(status: str, *, action: str | None = None, project: str | None = None,
             question: str | None = None, evidence: str | None = None, result: str | None = None,
             options: list[str] | None = None, exit_code: int = 0,
             error_kind: str | None = None, error_detail: str | None = None) -> dict[str, Any]:
        return {
            "status": status, "action": action, "project": project, "question": question,
            "evidence": evidence, "result": result, "options": [] if options is None else options,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref() -> dict[str, Any]:
        if not argv:
            return _res("error", exit_code=2, error_kind="missing_action", error_detail="action")
        if argv[0] == "-h" or (len(argv[0]) >= 3 and "--help".startswith(argv[0])):
            return _res("help")
        if argv[0] != "decision":
            return _res("error", exit_code=2, error_kind="invalid_action", error_detail=argv[0])
        project = question = None
        evidence = result = ""
        options: list[str] = []
        extras: list[str] = []
        after_dd, idx = False, 1
        while idx < len(argv):
            tok = argv[idx]
            idx += 1
            if after_dd or tok == "--":
                after_dd = True
                extras.append(tok)
                continue
            if tok == "-h":
                return _res("help")
            if tok.startswith("-h"):
                return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            opt_name, sep, inline = tok.partition("=")
            matched = next((f for f in _DECISION_CLI_FLAGS if len(opt_name) >= 3 and f.startswith(opt_name)), None)
            if matched == "--help":
                return (_res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                        if sep else _res("help"))
            if matched is not None:
                if sep:
                    val = inline
                elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
                    val = argv[idx]
                    idx += 1
                else:
                    return _res("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
                if matched == "--project":
                    project = val
                elif matched == "--question":
                    question = val
                elif matched == "--evidence":
                    evidence = val
                elif matched == "--result":
                    result = val
                elif matched == "--option":
                    options.append(val)
            else:
                extras.append(tok)
        if project is None and question is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="--project, --question")
        if project is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="--project")
        if question is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="--question")
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        return _res("ok", action="decision", project=project, question=question,
                    evidence=evidence, result=result, options=options)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_hq_policy("hq-report-cli-validate", {"argv": list(argv)}, fallback)


def normalize_hq_fields(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed field normalization and precedence policy for HQ library callers."""
    if mode == "finish_fields":
        result = (_one_line(payload.get("env_result"))
                  or _one_line(payload.get("preflight_result"))
                  or _one_line(payload.get("target_summary")))
        if not result:
            cmd = _one_line(payload.get("route_command"))
            result = f"finish passed ({cmd})" if cmd else "finish passed"
        explicit_ev = _one_line(payload.get("env_evidence"))
        if explicit_ev:
            evidence = explicit_ev
        elif isinstance(payload.get("gate_signals"), list):
            gates = [_one_line(r.get("gate")) for r in payload["gate_signals"]
                     if isinstance(r, dict) and r.get("signal") == "SUCCESS" and _one_line(r.get("gate"))]
            evidence = ", ".join(dict.fromkeys(gates)) if gates else "all required gates passed"
        else:
            gates = [_one_line(g) for g in (payload.get("passed_gates") or []) if _one_line(g)]
            evidence = ", ".join(dict.fromkeys(gates)) if gates else "all required gates passed"
        decision = _one_line(payload.get("env_decision")) or _one_line(payload.get("preflight_decision"))
        fallback = {"result": result, "evidence": evidence, "decision_needed": decision}
    else:
        question = _one_line(payload.get("question"))
        ev = _one_line(payload.get("evidence")) or "contradiction found"
        res = _one_line(payload.get("result")) or "stopped before building on a contradiction"
        choices = [_one_line(o)[:MAX_OPTION_CHARS] for o in (payload.get("options") or []) if _one_line(o)]
        fallback = {
            "question": question, "question_valid": bool(question),
            "result": res, "evidence": ev, "options": choices[:MAX_DECISION_OPTIONS],
        }
    return _exact_hq_policy("hq-report-normalize-fields", {"mode": mode, **payload}, fallback)


def evaluate_overwrite_guard(
    run_id: str, encoded_bytes: int, *, max_bytes: int = MAX_REPORT_BYTES,
    failure_present: bool = False, previous_status: str | None = None,
    target_parent_matches: bool = True, target_name_matches: bool = True,
) -> dict[str, Any]:
    if not _is_safe_run_id(run_id):
        reason = "unsafe_run_id"
    elif encoded_bytes <= 0 or encoded_bytes > max_bytes:
        reason = "exceeds_byte_budget"
    elif not target_parent_matches or not target_name_matches:
        reason = "target_path_mismatch"
    elif failure_present and previous_status == "decision_needed":
        reason = "preserve_decision_needed"
    else:
        reason = None
    return _exact_hq_policy("hq-report-overwrite-guard", {
        "run_id": run_id, "encoded_bytes": encoded_bytes, "max_bytes": max_bytes,
        "failure_present": failure_present, "previous_status": previous_status,
        "target_parent_matches": target_parent_matches, "target_name_matches": target_name_matches,
    }, {"allow_write": reason is None, "reason": reason})


def validate_report_envelope(
    payload: Any, *, encoded_bytes: int | None = None, max_bytes: int = MAX_REPORT_BYTES,
) -> dict[str, Any]:
    size = len(_encode_compact(payload)) if (encoded_bytes is None and isinstance(payload, dict)) else (encoded_bytes or 0)
    if type(payload) is not dict:
        reason = "envelope_shape"
    elif size <= 0 or size > max_bytes:
        reason = "exceeds_byte_budget"
    elif type(payload.get("schema")) is not int or payload.get("schema") != SCHEMA_VERSION:
        reason = "invalid_schema"
    elif type(payload.get("runId")) is not str or not _is_safe_run_id(payload["runId"]):
        reason = "unsafe_run_id"
    elif not all(type(payload.get(k)) is str and bool(payload[k]) for k in ("projectId", "taskId", "operatorLabel")):
        reason = "missing_identity"
    elif type(payload.get("finishedAt")) is not int:
        reason = "invalid_finished_at"
    elif payload.get("status") in ("finished", "failed"):
        reason = None if set(payload) == _FINISH_ENVELOPE_KEYS else "envelope_shape"
    elif payload.get("status") == "decision_needed":
        opts = payload.get("decisionOptions")
        if set(payload) != _DECISION_ENVELOPE_KEYS:
            reason = "envelope_shape"
        elif type(payload.get("decisionNeeded")) is not str or not payload["decisionNeeded"]:
            reason = "empty_question"
        elif (type(opts) is not list or len(opts) > MAX_DECISION_OPTIONS
              or not all(type(o) is str and 0 < len(o) <= MAX_OPTION_CHARS for o in opts)):
            reason = "invalid_decision_options"
        else:
            reason = None
    else:
        reason = "invalid_status"
    return _exact_hq_policy("hq-report-validate-envelope", {
        "payload": payload, "encoded_bytes": size, "max_bytes": max_bytes,
    }, {"valid": reason is None, "reason": reason})


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _is_safe_run_id(run_id: str) -> bool:
    return bool(run_id and ".." not in run_id and _SAFE_RUN_ID_RE.fullmatch(run_id))


def hq_run_id_from_env(environ: Mapping[str, str] | None = None) -> str:
    """The HQ task id the dispatcher bound to this process, or ''."""
    return _resolve_hq_run_id({}, os.environ if environ is None else environ) or ""


def _resolve_hq_run_id(preflight: Mapping[str, Any], environ: Mapping[str, str], *,
                       finish=False, assembly=None) -> str | None:
    # Read only the selected fields. Callers may pass lazy mappings.
    env_id = environ.get("MORU_HQ_RUN_ID")
    preflight_id = origin = agent_id = None
    candidate = _one_line(env_id)
    if not candidate:
        preflight_id = preflight.get("hq_run_id")
        candidate = _one_line(preflight_id)
    if finish and not candidate and (attempt := _one_line(environ.get("MORU_HQ_ATTEMPT_RUN_ID"))):
        env_id, preflight_id, candidate = attempt, None, attempt
    if not candidate:
        origin = preflight.get("origin")
        if _one_line(origin).lower() != "hq":
            return None
        agent_id = preflight.get("agent_run_id")
        candidate = _one_line(agent_id)
    if not candidate:
        return None
    fields = {"env_id": env_id, "preflight_id": preflight_id, "origin": origin, "agent_id": agent_id}
    if all(value is None or type(value) is str for value in fields.values()):
        if assembly is not None:
            assembly["run_source"] = fields
        else:
            reply = NativeProbe.request("--completion-probe", "hq-report-run-id", fields)
            if type(reply) is dict and reply == {"run_id": candidate} and type(reply["run_id"]) is str:
                candidate = reply["run_id"]
    return candidate if _is_safe_run_id(candidate) else None


def _build_result_text(preflight: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    explicit = _one_line(environ.get("MORU_HQ_RESULT")) or _one_line(preflight.get("hq_result"))
    if explicit:
        return explicit
    intake = preflight.get("request_intake")
    if isinstance(intake, Mapping):
        summary = _one_line(intake.get("target_summary"))
        if summary:
            return summary
    route = preflight.get("route")
    if isinstance(route, Mapping):
        command = _one_line(route.get("command"))
        if command:
            return f"finish passed ({command})"
    return "finish passed"


def _build_evidence_text(passed_gates: list[str], environ: Mapping[str, str]) -> str:
    explicit = _one_line(environ.get("MORU_HQ_EVIDENCE"))
    if explicit:
        return explicit
    gates = [_one_line(gate) for gate in passed_gates if _one_line(gate)]
    return ", ".join(dict.fromkeys(gates)) if gates else "all required gates passed"


def _encode_compact(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _bound_payload(payload: dict[str, Any], max_bytes: int = MAX_REPORT_BYTES) -> bytes:
    reply = NativeProbe.request("--completion-probe", "hq-report-encode", {
        "payload": payload, "max_bytes": max_bytes,
    })
    encoded = _checked_encoding(reply, payload, max_bytes)
    if encoded is not None:
        return encoded
    return _bound_payload_reference(payload, max_bytes)


def _encoded_reply(reply, max_bytes):
    if type(reply) is not dict or set(reply) != {"encoded"} or type(reply["encoded"]) is not str:
        return None
    try:
        encoded = reply["encoded"].encode("utf-8")
    except UnicodeError:
        return None
    return encoded if len(encoded) <= max_bytes else None


def _decision_floor(source):
    # Check the smallest allowed text in a single pass.
    minimum = source.copy()
    for key in _SHRINK_FIELDS:
        text = source.get(key)
        if isinstance(text, str) and text:
            cut = _trim_utf8(text, QUESTION_FLOOR_BYTES if key == "decisionNeeded" else 1)
            if len(cut.encode("utf-8")) < len(text.encode("utf-8")):
                minimum[key] = cut
    return minimum


def _decision_source(source, record, max_bytes, drop_options):
    options = source["decisionOptions"]
    kept = record["decisionOptions"]
    if (type(options) is not list or type(kept) is not list or kept != options[:len(kept)]
            or type(source.get("decisionNeeded")) is not str):
        return None
    minimum = _decision_floor(source)
    if len(kept) < len(options):
        # A longer prefix takes priority if it fits after shrinking text down to its floor.
        tentative = {**minimum, "decisionOptions": options[:len(kept) + 1]}
        if not drop_options or len(_encode_compact(tentative)) <= max_bytes:
            return None
    question = record["decisionNeeded"]
    if type(question) is not str:
        return None
    if len(question.encode("utf-8")) < len(minimum["decisionNeeded"].encode("utf-8")):
        if kept or len(_encode_compact({**minimum, "decisionOptions": []})) <= max_bytes:
            return None
    return source if options == kept else {**source, "decisionOptions": kept}


def _checked_encoding(reply, payload, max_bytes, *, drop_options=False):
    encoded = _encoded_reply(reply, max_bytes)
    if encoded is None:
        return None
    original = _encode_compact(payload)
    if len(original) <= max_bytes:
        return encoded if encoded == original else None
    try:
        bounded = json.loads(encoded)
        # Re-encoding rejects duplicate keys and noncanonical spellings.
        if type(bounded) is not dict or list(bounded) != list(payload) or _encode_compact(bounded) != encoded:
            return None
    except (ValueError, UnicodeError, RecursionError):
        return None
    source = payload
    if payload.get("status") == "decision_needed" and "decisionOptions" in payload:
        source = _decision_source(payload, bounded, max_bytes, drop_options)
        if source is None:
            return None
        if source is not payload:
            reduced = _encode_compact(source)
            if len(reduced) <= max_bytes:
                return encoded if encoded == reduced else None
    for key, value in source.items():
        actual = bounded[key]
        if type(actual) is not type(value):
            return None
        if actual == value:
            continue
        if key not in _SHRINK_FIELDS or type(value) is not str or not actual:
            return None
        length = len(actual.encode("utf-8"))
        if length >= len(value.encode("utf-8")) or _trim_utf8(value, length) != actual:
            return None
    for key in _SHRINK_FIELDS:
        if key in bounded and bounded[key] != payload[key]:
            payload[key] = bounded[key]
    return encoded


def _trim_utf8(text: str, max_bytes: int) -> str:
    """Cut at a character boundary to at most max_bytes UTF-8 bytes, ending in an ellipsis.

    At least the first character is kept, so a trimmed field is never blank.
    """
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    budget = max_bytes - len(_ELLIPSIS.encode("utf-8"))
    used = 0
    kept = []
    for char in text:
        size = len(char.encode("utf-8"))
        if used + size > budget:
            break
        kept.append(char)
        used += size
    return ("".join(kept).rstrip() or text[0]) + _ELLIPSIS


def _bound_payload_reference(payload: dict[str, Any], max_bytes: int = MAX_REPORT_BYTES) -> bytes:
    decision = payload.get("status") == "decision_needed"
    encoded = _shrink_to_fit(payload, max_bytes, {"decisionNeeded": QUESTION_FLOOR_BYTES} if decision else {})
    if decision and not payload.get("decisionOptions") and len(encoded) > max_bytes:
        # Only once every option is gone may the question shrink below its floor.
        encoded = _shrink_to_fit(payload, max_bytes, {})
    return encoded


def _shrink_to_fit(payload: dict[str, Any], max_bytes: int, floors: dict[str, int]) -> bytes:
    encoded = _encode_compact(payload)
    while len(encoded) > max_bytes:
        sizes = {key: len(payload[key].encode("utf-8")) for key in _SHRINK_FIELDS
                 if isinstance(payload.get(key), str) and payload[key]}
        shrinkable = [key for key, size in sizes.items()
                      if len(_trim_utf8(payload[key], floors.get(key, 1)).encode("utf-8")) < size]
        if not shrinkable:
            break
        field = max(shrinkable, key=lambda key: sizes[key])
        current = sizes[field]
        others = max((sizes[key] for key in shrinkable if key != field), default=0)
        target = max(floors.get(field, 1), current - (len(encoded) - max_bytes), min(others, current - 1))
        payload[field] = _trim_utf8(payload[field], target)
        encoded = _encode_compact(payload)
    return encoded


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    if (path.is_absolute() and path.suffix == ".json" and _is_safe_run_id(path.stem)
            and path.parent.parts[-3:] == (".moru", "hq", "reports") and NativeProbe.available()):
        project = path.parents[3]
        if project.is_dir() and os.path.realpath(project) == str(project):
            try:
                encoded = data.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                result = NativeProbe.request("--completion-probe", "hq-report-replace", {
                    "project": str(project), "run_id": path.stem, "encoded": encoded,
                })
                if result is not None:
                    if set(result) != {"written"} or result["written"] is not True:
                        raise OSError("native HQ report replacement outcome could not be determined")
                    return
    _atomic_write_bytes_reference(path, data)


def _atomic_write_bytes_reference(path: Path, data: bytes) -> None:
    for candidate in (path.parent.parent.parent, path.parent.parent, path.parent, path):
        if candidate.is_symlink():
            raise OSError(f"Symbolic link detected in HQ report path: {candidate}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    temp_owned = False
    try:
        descriptor = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        temp_owned = True
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        os.replace(temp_path, path)
    except BaseException:
        try:
            if temp_owned and temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass
        raise


_HQ_CONTEXT_ENV = ("MORU_HQ_PROJECT_ID", "MORU_HQ_TASK_ID", "MORU_HQ_OPERATOR_LABEL")
_HQ_FINISH_ENV = _HQ_CONTEXT_ENV + ("MORU_HQ_RESULT", "MORU_HQ_EVIDENCE", "MORU_HQ_DECISION_NEEDED")
_HQ_FINISH_FIELDS = (
    "hq_project_id", "project_id", "hq_task_id", "task_id", "agent_run_id",
    "hq_operator_label", "operator_label", "hq_result", "hq_decision_needed",
)


def _selected_text(source, keys):
    selected = {key: source[key] for key in keys if key in source}
    return selected if all(value is None or type(value) is str for value in selected.values()) else None


def _native_assembly(operation, request):
    reply = NativeProbe.request("--completion-probe", operation, request)
    if type(reply) is not dict or "encoded" not in reply:
        # An unverified skip cannot suppress the operator's question.
        return None
    # Only the selected projection participates. Do not reread the environment,
    # resolve another project or advance the report clock during validation.
    decision = operation == "hq-decision-assemble"
    if decision:
        source = _decision_payload(
            None, request["env"], request["run_id"], request["question"], request["evidence"],
            request["options"], request["result"], request["project_name"], request["finished_at"],
        )
    else:
        gates = _successful_gates(request["signals"]) if "signals" in request else request["gates"]
        source = _finish_payload(
            None, request["preflight"], gates, request["env"], request["run_id"],
            request["project_name"], request["finished_at"], request.get("failure"),
        )
    if not source["projectId"] or not source["taskId"] or (decision and not source["decisionNeeded"]):
        return None
    return _checked_encoding(reply, source, MAX_REPORT_BYTES, drop_options=decision)


def _successful_gates(signals):
    return list(dict.fromkeys(row["gate"] for row in signals
                              if row.get("signal") == "SUCCESS" and row.get("gate")))


def _fallback_gates(signals):
    # Full assembly validates against _successful_gates without a second probe.
    expected = _successful_gates(signals)
    if type(signals) is not list or not 0 < len(signals) <= 4096:
        return expected
    rows = []
    for row in signals:
        if type(row) is not dict or not _native_gate(row.get("gate")) or type(row.get("signal")) is not str:
            return expected
        rows.append({"gate": row["gate"], "signal": row["signal"]})
    try:
        return _exact_hq_policy("hq-report-successful-gates", {"signals": rows}, {"gates": expected})["gates"]
    except (OSError, ValueError, TypeError):
        return expected


def _native_gate(gate):
    return type(gate) is str or (type(gate) is int and -(2**63) <= gate < 2**63)


def _finish_projection(preflight, environ, gates):
    if (type(preflight) is not dict or (type(environ) is not dict and environ is not os.environ)
            or type(gates) is not list or not all(_native_gate(gate) for gate in gates)):
        return None
    fields = _selected_text(preflight, _HQ_FINISH_FIELDS)
    env = _selected_text(environ, _HQ_FINISH_ENV)
    if fields is None or env is None:
        return None
    for key, selected_key in (("request_intake", "target_summary"), ("route", "command")):
        child = preflight.get(key)
        if child is not None:
            if type(child) is not dict:
                return None
            selected = _selected_text(child, (selected_key,))
            if selected is None:
                return None
            fields[key] = selected
    return {"env": env, "preflight": fields, "gates": gates}


def finish_hq_run_id(preflight, environ):
    return _resolve_hq_run_id(preflight, environ, finish=True)


def emit_hq_finish_report(
    *,
    project: Path,
    preflight: dict[str, Any],
    passed_gates: list[str],
    gate_signals: list[dict[str, str]] | None = None,
    failure: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Write `<project>/.moru/hq/reports/<runId>.json` for HQ-originated runs."""

    environ = os.environ if env is None else env
    assembly = {}
    run_id = _resolve_hq_run_id(preflight, environ, finish=True, assembly=assembly)
    if run_id is None:
        return None
    encoded = project_name = finished_at = None
    operation = "hq-finish-assemble"
    signals = None
    if gate_signals is not None:
        operation = "hq-finish-from-signals"
        if type(gate_signals) is list and all(
            type(row) is dict and type(row.get("gate")) is str and type(row.get("signal")) is str
            for row in gate_signals
        ):
            signals = [{"gate": row["gate"], "signal": row["signal"]} for row in gate_signals]
    if NativeProbe.available() and (gate_signals is None or signals is not None):
        request = _finish_projection(preflight, environ, passed_gates)
        if request is not None:
            explicit_project = (request["env"].get("MORU_HQ_PROJECT_ID"), request["preflight"].get("hq_project_id"),
                                request["preflight"].get("project_id"))
            project_name = "" if any(_one_line(value) for value in explicit_project) else project.resolve().name
            finished_at = int(time.time() * 1000)
            request.update(run_id=run_id, project_name=project_name, finished_at=finished_at, **assembly)
            if failure:
                request["failure"] = failure
            if signals is not None:
                request["signals"] = signals
            encoded = _native_assembly(operation, request)
    if encoded is None:
        if gate_signals is not None:
            passed_gates = _fallback_gates(gate_signals)
        encoded = _finish_bytes_reference(project, preflight, passed_gates, environ, run_id, project_name, finished_at, failure)
    if len(encoded) > MAX_REPORT_BYTES:
        # Immutable identifiers alone can exceed the budget. Never truncate them.
        return None
    reports_dir = project / ".moru" / "hq" / "reports"
    target = reports_dir / f"{run_id}.json"
    if target.parent != reports_dir or target.name != f"{run_id}.json":
        return None
    if failure and target.is_file() and not target.is_symlink():
        try:
            previous = json.loads(target.read_bytes())
        except (ValueError, RecursionError):
            previous = None
        if isinstance(previous, dict) and previous.get("status") == "decision_needed":
            return None
    _atomic_write_bytes(target, encoded)
    return target


def _finish_bytes_reference(project, preflight, passed_gates, environ, run_id, project_name, finished_at, failure=None):
    payload = _finish_payload(project, preflight, passed_gates, environ, run_id, project_name, finished_at, failure)
    return _bound_payload(payload, MAX_REPORT_BYTES)


def _finish_payload(project, preflight, passed_gates, environ, run_id, project_name, finished_at, failure):
    payload: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "runId": run_id,
        "projectId": (
            _one_line(environ.get("MORU_HQ_PROJECT_ID"))
            or _one_line(preflight.get("hq_project_id"))
            or _one_line(preflight.get("project_id"))
            or (project_name if project_name is not None else project.resolve().name)
        ),
        "taskId": (
            _one_line(environ.get("MORU_HQ_TASK_ID"))
            or _one_line(preflight.get("hq_task_id"))
            or _one_line(preflight.get("task_id"))
            or _one_line(preflight.get("agent_run_id"))
            or run_id
        ),
        "operatorLabel": (
            _one_line(environ.get("MORU_HQ_OPERATOR_LABEL"))
            or _one_line(preflight.get("hq_operator_label"))
            or _one_line(preflight.get("operator_label"))
            or "moru-core"
        ),
        "status": "finished",
        "result": _build_result_text(preflight, environ),
        "evidence": _build_evidence_text(passed_gates, environ),
        "decisionNeeded": (
            _one_line(environ.get("MORU_HQ_DECISION_NEEDED"))
            or _one_line(preflight.get("hq_decision_needed"))
        ),
        "finishedAt": finished_at if finished_at is not None else int(time.time() * 1000),
    }
    if failure:
        payload.update(status="failed", result="finish failed", evidence=failure, decisionNeeded="")
    return payload


def emit_hq_decision_report(
    *,
    project: Path,
    question: str,
    evidence: str,
    options: list[str],
    result: str = "",
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Write a `decision_needed` report when a worker stops on a contradiction.

    The worker stops instead of building on a guessed premise; the operator
    answers once. Returns None outside an HQ-dispatched process.
    """

    environ = os.environ if env is None else env
    assembly = {}
    run_id = _resolve_hq_run_id({}, environ, finish=True, assembly=assembly)
    question = _one_line(question)
    if not run_id or not question:
        return None
    encoded = project_name = finished_at = None
    if (NativeProbe.available() and (environ is os.environ or type(environ) is dict)
            and type(options) is list and all(type(item) is str for item in options)
            and type(evidence) in (str, bool) and type(result) in (str, bool)):
        selected = _selected_text(environ, _HQ_CONTEXT_ENV)
        if selected is not None:
            project_name = "" if _one_line(selected.get("MORU_HQ_PROJECT_ID")) else project.resolve().name
            finished_at = int(time.time() * 1000)
            encoded = _native_assembly("hq-decision-assemble", {
                **assembly, "run_id": run_id, "project_name": project_name, "finished_at": finished_at,
                "env": selected, "question": question, "evidence": evidence, "options": options, "result": result,
            })
    if encoded is None:
        encoded = _decision_bytes_reference(project, environ, run_id, question, evidence, options, result,
                                            project_name, finished_at)
    if not encoded:
        return None
    reports_dir = project / ".moru" / "hq" / "reports"
    target = reports_dir / f"{run_id}.json"
    _atomic_write_bytes(target, encoded)
    return target


def _remaining_option_budget(payload, cap):
    # The full list already overflowed. Empty options release the question floor.
    choices = payload["decisionOptions"][:-1]
    minimum = _decision_floor({**payload, "decisionOptions": []})
    base = len(_encode_compact(minimum))
    sizes = [len(_encode_compact(choice)) for choice in choices]
    keep = 0
    used = base
    for index, size in enumerate(sizes):
        used += size + int(index > 0)
        if used > cap:
            break
        keep += 1
    try:
        reply = _exact_hq_policy("hq-report-option-budget", {
            "base": base, "sizes": sizes, "cap": cap,
        }, {"keep": keep})
    except (OSError, TypeError, ValueError):
        return keep
    return reply["keep"]


def _decision_bytes_reference(project, environ, run_id, question, evidence, options, result, project_name, finished_at):
    payload = _decision_payload(project, environ, run_id, question, evidence, options, result, project_name, finished_at)
    encoded = _bound_payload(payload.copy(), MAX_REPORT_BYTES)
    if len(encoded) <= MAX_REPORT_BYTES:
        return encoded
    if not payload["decisionOptions"]:
        return None
    for keep in range(_remaining_option_budget(payload, MAX_REPORT_BYTES), -1, -1):
        encoded = _bound_payload({**payload, "decisionOptions": payload["decisionOptions"][:keep]},
                                 MAX_REPORT_BYTES)
        if len(encoded) <= MAX_REPORT_BYTES:
            return encoded
    return None


def _decision_payload(project, environ, run_id, question, evidence, options, result, project_name, finished_at):
    choices = [_one_line(option)[:MAX_OPTION_CHARS] for option in options if _one_line(option)]
    payload: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "runId": run_id,
        "projectId": _one_line(environ.get("MORU_HQ_PROJECT_ID")) or (project_name if project_name is not None else project.resolve().name),
        "taskId": _one_line(environ.get("MORU_HQ_TASK_ID")) or run_id,
        "operatorLabel": _one_line(environ.get("MORU_HQ_OPERATOR_LABEL")) or "moru-core",
        "status": "decision_needed",
        "result": _one_line(result) or "stopped before building on a contradiction",
        "evidence": _one_line(evidence) or "contradiction found",
        "decisionNeeded": question,
        "decisionOptions": choices[:MAX_DECISION_OPTIONS],
        "finishedAt": finished_at if finished_at is not None else int(time.time() * 1000),
    }
    return payload


def emit_hq_report_for_finish(
    project: Path,
    preflight: dict[str, Any],
    gate_signals: list[dict[str, str]],
) -> Path | None:
    """Emit the HQ finish report from finish gate signals without failing finish."""

    try:
        report_path = emit_hq_finish_report(
            project=project,
            preflight=preflight,
            passed_gates=[],
            gate_signals=gate_signals,
        )
    except OSError as error:
        print(f"HQ finish report skipped: {error}", file=sys.stderr)
        return None
    if report_path is not None:
        print(f"HQ finish report: {report_path}")
    return report_path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if type(args) is list and args[:1] == ["decision"] and all(type(arg) is str for arg in args):
        try:
            result = NativeProbe.request("--completion-probe", "hq-decision-cli", {"argv": args})
            if result is not None and (
                set(result) != {"code", "stdout", "stderr"}
                or type(result["code"]) is not int or result["code"] not in (0, 1, 2)
                or type(result["stdout"]) is not str or type(result["stderr"]) is not str
            ):
                raise OSError("native HQ report replacement outcome could not be determined")
        except OSError as error:
            print(f"decision report failed: {error}", file=sys.stderr)
            return 1
        if result is not None:
            sys.stdout.write(result["stdout"])
            sys.stderr.write(result["stderr"])
            return result["code"]
    elif type(args) is list and all(type(arg) is str for arg in args):
        validate_hq_cli_args(args)

    import argparse

    parser = argparse.ArgumentParser(description="Report an HQ decision the worker cannot make.")
    sub = parser.add_subparsers(dest="action", required=True)
    decision = sub.add_parser("decision", help="stop on a contradiction and ask the operator once")
    decision.add_argument("--project", required=True, type=Path)
    decision.add_argument("--question", required=True)
    decision.add_argument("--evidence", default="")
    decision.add_argument("--result", default="")
    decision.add_argument("--option", action="append", default=[])
    args = parser.parse_args(argv)
    project = args.project.resolve()
    if not project.is_dir():
        print("decision report refused: --project is not a directory", file=sys.stderr)
        return 2
    try:
        path = emit_hq_decision_report(project=project, question=args.question, evidence=args.evidence,
                                       options=args.option, result=args.result)
    except OSError as error:
        print(f"decision report failed: {error}", file=sys.stderr)
        return 1
    if path is None:
        print("not an HQ-dispatched run (HQ run or attempt ID unset or invalid) or empty question; "
              "record the blocker in the Moru checkpoint and ask the user instead", file=sys.stderr)
        return 2
    print(f"HQ decision report: {path}")
    print("Now checkpoint the Moru run with this blocker and end the turn; do not continue building.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
