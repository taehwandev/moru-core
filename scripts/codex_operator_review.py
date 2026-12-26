"""Scoped operator decisions attested by the Codex conversation runtime.

The hook never approves its own request. The runtime records an explicit user
answer separately; this store binds that attestation, it does not infer consent.
No prompts, commands, edit contents or answers are persisted. Standing consent
requires the separate always choice and can be revoked explicitly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from agent_state_lock import state_lock
from support.global_state import global_state_dir
from support.native_probe_transport import NativeProbe

_HEX64 = re.compile(r"[a-f0-9]{64}")
_OPERATOR_CODES = frozenset({
    "ticketed_product_branch", "unreadable_command_effect",
    "paused_run_refused", "hq_new_project_confirmation",
})
_MAX_AGE = 900
_SESSION_REQUIRED = "Operator review needs a bound Codex session."
_TOOL_INPUT_REQUIRED = "Operator review needs the exact pending tool input."
_REJECTED_MESSAGE = "The user rejected this exact operator request; do not retry it."
_RESOLVE_STATUS = {"approve": "approved", "always": "always", "reject": "rejected"}


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _all_str_keys(value: object) -> bool:
    if isinstance(value, dict):
        return all(type(k) is str and _all_str_keys(v) for k, v in value.items())
    return not isinstance(value, (list, tuple)) or all(_all_str_keys(item) for item in value)


def _fresh_record(record: dict, session: str, now: float) -> bool:
    return (record.get("session_id") == session
            and isinstance(record.get("expires_at"), (int, float)) and now < record["expires_at"])


def _policy_entries(payload: dict) -> list[list[str]]:
    scripts = Path(__file__).parent
    paths = {scripts / name for name in (
        "codex_operator_review.py", "claude_pretool_gate.py",
        "claude_worktree_gate.py", "claude_command_effect.py", "claude_bash_readonly.py",
        "claude_bash_inspection.py")}
    bases = [Path(str(payload.get("cwd") or ".")).resolve()]
    body = payload.get("tool_input")
    if isinstance(body, dict):
        target = body.get("file_path") or body.get("notebook_path")
        if isinstance(target, str):
            target_path = Path(target)
            bases.append((target_path if target_path.is_absolute() else bases[0] / target_path).parent)
    for base in bases:
        for parent in (base, *base.parents):
            paths.update(parent / name for name in (
                "AGENTS.md", ".agents/AGENTS.md", ".agents/shared/worktree-policy.json"))
            if (parent / ".git").exists():
                break
    return [[str(path), hashlib.sha256(path.read_bytes()).hexdigest()]
            for path in sorted(paths) if path.is_file()]


def _policy_signature(payload: dict) -> str:
    return hashlib.sha256(json.dumps(_policy_entries(payload)).encode()).hexdigest()


def _question(request_id: str, reason: str, code: str) -> str:
    """Supply request-specific facts; the Codex session bridge owns procedure."""
    recovery = ("Lookup composition: apply Codex session recovery before asking. "
                if code == "unreadable_command_effect" and "use one literal command" in reason else "")
    return recovery + (
        f"Moru operator decision required ({code}); follow Codex session instructions. "
        "Ask the user only if a decision remains; prefer approval-capable selectable "
        "choices (once/always exact scope/reject). After an explicit answer, record it internally with "
        f"<MORU_LAUNCHER> operator-review --request-id {request_id} "
        "--decision approve|always|reject. Never ask the user to run this helper."
    )


def _invocation(payload: dict) -> dict:
    invocation = {key: payload.get(key) for key in ("session_id", "cwd", "tool_name", "tool_input")}
    # These shell transport settings change when/how much output is returned,
    # never the command, target, sandbox or process lifetime. Other tools may
    # give similarly named fields different meanings and retain exact inputs.
    if invocation["tool_name"] in {"Bash", "exec_command"} and isinstance(invocation["tool_input"], dict):
        invocation["tool_input"] = {key: value for key, value in invocation["tool_input"].items()
                                    if key not in {"yield_time_ms", "max_output_tokens"}}
    return invocation


def _lookup_recovery(payload: dict, reason: str, code: str) -> str:
    if code != "unreadable_command_effect" or "use one literal command" not in reason:
        return ""
    from claude_bash_readonly import simple_command_kind
    from claude_bash_syntax import bash_invocation, command_segments, unmodelled_operator
    from claude_local_context_commands import spill_label_kind
    cwd, tokens, _ = bash_invocation(payload, Path(str(payload.get("cwd") or ".")))
    segments = command_segments(tokens)
    if (unmodelled_operator(tokens) or not segments or len(segments) < 2
            or any(token in {"|", "||", "&", "<", ">", ">>", "<<", "<&", ">&"} for token in tokens)):
        return ""
    kinds = []
    for command in segments:
        if simple_command_kind(command, cwd) == "read_only":
            kinds.append("read_only")
        elif command[0] == "node" and spill_label_kind(command[1:]) is not None:
            kinds.append("spill_label")
        else:
            kinds.append("other")
            break
    expected = "" if "other" in kinds else (
        "No new operator decision is needed: submit separate, independently gated tool calls. "
        "Follow Codex session lookup recovery; do not retry the rejected bundle."
    )
    if len(segments) > 256:
        return expected
    reply = NativeProbe.request("--completion-probe", "codex-lookup-recovery", {"kinds": kinds})
    if isinstance(reply, dict) and reply == {"message": expected}:
        return reply["message"]
    return expected


def _prepare_request(payload: dict, reason: str, code: str) -> tuple[bool, str, str, str]:
    session = payload.get("session_id")
    session_ok = code in _OPERATOR_CODES and isinstance(session, str) and bool(session)
    input_ok = bool(payload.get("tool_name")) and bool(payload.get("tool_input"))
    minimal = {k: payload.get(k) for k in ("session_id", "cwd", "tool_name", "tool_input")}
    entries = _policy_entries(payload) if (session_ok and input_ok) else None
    if isinstance(reason, str) and isinstance(code, str) and _all_str_keys(minimal):
        native = NativeProbe.request("--completion-probe", "codex-operator-review-prepare", {
            "payload": minimal, "reason": reason, "code": code, "policy_entries": entries,
        })
        if isinstance(native, dict):
            if not session_ok and native == {"eligible": False, "message": _SESSION_REQUIRED}:
                return False, _SESSION_REQUIRED, "", ""
            if session_ok and not input_ok and native == {"eligible": False, "message": _TOOL_INPUT_REQUIRED}:
                return False, _TOOL_INPUT_REQUIRED, "", ""
            if (session_ok and input_ok
                    and set(native) == {"eligible", "policy", "request_id", "approval_id",
                                        "lookup_recovery_eligible", "question"}
                    and native["eligible"] is True and type(native["lookup_recovery_eligible"]) is bool
                    and _is_hex64(native["policy"]) and _is_hex64(native["request_id"])
                    and _is_hex64(native["approval_id"]) and native["request_id"] != native["approval_id"]
                    and native["lookup_recovery_eligible"] == (
                        code == "unreadable_command_effect" and "use one literal command" in reason)
                    and native["question"] == _question(native["request_id"], reason, code)):
                return True, "", native["request_id"], native["approval_id"]
    if not session_ok:
        return False, _SESSION_REQUIRED, "", ""
    if not input_ok:
        return False, _TOOL_INPUT_REQUIRED, "", ""
    # Bind execution inputs, reason and policy; standing consent excludes session.
    policy = hashlib.sha256(json.dumps(entries).encode()).hexdigest()
    invocation = _invocation(payload)
    binding = {"payload": invocation, "reason": reason, "code": code, "policy": policy}
    request_id = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    standing_binding = {**binding, "payload": {k: v for k, v in invocation.items() if k != "session_id"}}
    return True, "", request_id, hashlib.sha256(json.dumps(standing_binding, sort_keys=True).encode()).hexdigest()


def _standing_approved(standing: dict, code: str, approval_id: str) -> bool:
    if not standing:
        return False
    expected = (standing.get("status") == "always" and standing.get("code") == code
                and standing.get("approval_id") == approval_id)
    native = NativeProbe.request("--completion-probe", "codex-operator-review-evaluate", {
        "kind": "standing", "standing": standing, "code": code, "approval_id": approval_id,
    })
    return native["approved"] if isinstance(native, dict) and set(native) == {"approved"} and native["approved"] is expected else expected


def _evaluate_record(
    record: dict, session: str, code: str, reason: str, request_id: str, approval_id: str, now: float,
) -> dict:
    fresh = _fresh_record(record, session, now)
    if fresh and record.get("status") == "approved":
        expected = {"decision": "consume", "approved": True, "message": "",
                    "check_lookup_recovery": False, "write_record": {**record, "status": "consumed"}}
    elif fresh and record.get("status") == "rejected":
        expected = {"decision": "rejected", "approved": False, "message": _REJECTED_MESSAGE,
                    "check_lookup_recovery": False, "write_record": None}
    else:
        write_record = ({"session_id": session, "code": code, "status": "pending",
                         "approval_id": approval_id, "expires_at": now + _MAX_AGE}
                        if not fresh or record.get("status") != "pending" else None)
        expected = {"decision": "pending", "approved": False, "message": _question(request_id, reason, code),
                    "check_lookup_recovery": code == "unreadable_command_effect" and "use one literal command" in reason,
                    "write_record": write_record}
    native = NativeProbe.request("--completion-probe", "codex-operator-review-evaluate", {
        "kind": "request_record", "record": record, "session_id": session, "code": code,
        "reason": reason, "request_id": request_id, "approval_id": approval_id, "now": now,
    })
    return (native if isinstance(native, dict) and native == expected and native["approved"] is expected["approved"]
            and native["check_lookup_recovery"] is expected["check_lookup_recovery"] else expected)


def _operator_input(request_id: str, decision: str, session: str) -> dict:
    """Validate answer syntax only. The locked record still determines authority."""
    valid_id = _is_hex64(request_id)
    recognized = decision in {"approve", "always", "reject", "revoke"}
    if not recognized or not session:
        error = "explicit decision and current Codex session required"
    elif not valid_id:
        error = "invalid operator request id"
    else:
        error = ""
    expected = {"error": error}
    if type(decision) is not str or not recognized:
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "codex-operator-input", {
            "decision": decision, "has_session": bool(session), "valid_id": valid_id,
        })
    except (OSError, ValueError, RuntimeError):
        return expected
    return reply if type(reply) is dict and reply == expected else expected


def _evaluate_resolve(request_id: str, decision: str, session: str, record: dict, now: float) -> dict:
    approval_id = record.get("approval_id", "")
    if decision == "revoke":
        expected = ({"ok": True, "action": "revoke", "approval_id": approval_id, "standing_record": None,
                     "request_record": {**record, "status": "revoked"}}
                    if _is_hex64(approval_id) else {"ok": False, "error": "invalid operator request id"})
    elif not _fresh_record(record, session, now) or record.get("status") != "pending" or record.get("code") not in _OPERATOR_CODES:
        expected = {"ok": False, "error": "operator request is missing, expired, foreign or already settled"}
    elif decision == "always":
        expected = ({"ok": True, "action": "always", "approval_id": approval_id,
                     "standing_record": {"approval_id": approval_id, "code": record["code"], "status": "always"},
                     "request_record": {**record, "status": "always"}}
                    if _is_hex64(approval_id) else {"ok": False, "error": "invalid operator request id"})
    else:
        expected = {"ok": True, "action": decision, "approval_id": None, "standing_record": None,
                    "request_record": {**record, "status": _RESOLVE_STATUS[decision]}}
    native = NativeProbe.request("--completion-probe", "codex-operator-review-resolve", {
        "request_id": request_id, "decision": decision, "session_id": session, "record": record, "now": now,
    })
    return native if isinstance(native, dict) and native == expected and native["ok"] is expected["ok"] else expected


class OperatorReview:
    CODES = _OPERATOR_CODES
    MAX_AGE = _MAX_AGE

    @staticmethod
    def _path(request_id: str) -> Path:
        if not _is_hex64(request_id):
            raise ValueError("invalid operator request id")
        return global_state_dir() / "codex-operator-review" / (request_id + ".json")

    @classmethod
    def _standing_path(cls, approval_id: str) -> Path:
        return cls._path(approval_id).parent / "standing" / (approval_id + ".json")

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            return record if isinstance(record, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _write(path: Path, record: dict) -> None:
        temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(record), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @classmethod
    def request(cls, payload: dict, reason: str, code: str) -> tuple[bool, str]:
        eligible, message, request_id, approval_id = _prepare_request(payload, reason, code)
        if not eligible:
            return False, message
        session, standing_path = payload["session_id"], cls._standing_path(approval_id)
        with state_lock(standing_path):
            if _standing_approved(cls._read(standing_path), code, approval_id):
                return True, ""
        path, now = cls._path(request_id), time.time()
        with state_lock(path):
            outcome = _evaluate_record(cls._read(path), session, code, reason, request_id, approval_id, now)
            if outcome["decision"] == "consume":
                cls._write(path, outcome["write_record"])
                return True, ""
            if outcome["decision"] == "rejected":
                return False, outcome["message"]
            if outcome["check_lookup_recovery"]:
                recovery = _lookup_recovery(payload, reason, code)
                if recovery:
                    return False, recovery
            if outcome["write_record"] is not None:
                cls._write(path, outcome["write_record"])
        return False, outcome["message"]

    @classmethod
    def resolve(cls, request_id: str, decision: str, session: str) -> None:
        error = _operator_input(request_id, decision, session)["error"]
        if error:
            raise ValueError(error)
        path = cls._path(request_id)
        with state_lock(path):
            plan = _evaluate_resolve(request_id, decision, session, cls._read(path), time.time())
            if not plan["ok"]:
                raise ValueError(plan["error"])
            if plan["action"] == "revoke":
                standing_path = cls._standing_path(plan["approval_id"])
                with state_lock(standing_path):
                    if not standing_path.is_file():
                        raise ValueError("standing approval is missing or already revoked")
                    standing_path.unlink()
            elif plan["action"] == "always":
                standing_path = cls._standing_path(plan["approval_id"])
                with state_lock(standing_path):
                    cls._write(standing_path, plan["standing_record"])
            cls._write(path, plan["request_record"])


def _main() -> int:
    parser = argparse.ArgumentParser(description="Attest the user's explicit operator answer; never self-approve.")
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--decision", choices=("approve", "always", "reject", "revoke"), required=True)
    args = parser.parse_args()
    try:
        OperatorReview.resolve(args.request_id, args.decision, os.environ.get("CODEX_THREAD_ID", ""))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print("Operator answer recorded for the exact Codex scope.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
