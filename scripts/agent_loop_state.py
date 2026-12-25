"""Enrollment, attempt budgets and recovery for an existing Moru writable run.

Owner: LoopRun. Imports: loop contract/storage/input/candidate owners.
Forbidden: source/Git writes, model launches, wakeups and gate fabrication.
Callers/tests: loop CLI, test_agent_loop_state and integration tests.
"""

from __future__ import annotations

import copy
import time
import uuid
from pathlib import Path

from agent_loop_binding import LoopBinding, _require_no_check
from agent_loop_candidate import evaluate, resolve
from agent_loop_check import LoopCheck
from agent_loop_contract import bounded_text, budget_allows, positive_count, validate_config
from agent_loop_inputs import LoopInputs
from support.native_probe_transport import NativeProbe


class LoopRun:
    def __init__(self, project: Path, run_id: str | None = None):
        self.binding = LoopBinding(project, run_id)
        self.project = self.binding.project

    def status(self) -> dict:
        return self.binding.read()

    def start(self, config: dict) -> dict:
        native = None
        if type(config) is dict and NativeProbe.available():
            native = NativeProbe.request("--completion-probe", "loop-enrollment-config", config)
        if not isinstance(native, dict) or set(native) != {"valid"} or native["valid"] is not True:
            validate_config(config)
        inputs = LoopInputs(self.project, config["owned"], config["verifiers"])
        LoopCheck(self.project, config, self.binding.path.parent / "loop-artifacts").validate(inputs)
        with self.binding.transaction():
            if self.binding.path.exists():
                raise ValueError("this run already has a loop; budgets cannot reset")
            now = time.time()
            self.binding.save({"schema_version": 1, "run_id": self.binding.run_id,
                "config": copy.deepcopy(config), "created_at": now, "deadline": now + config["max_seconds"],
                "updated_at": now, "status": "ready", "iterations": 0, "model_calls": 0,
                "accepted": inputs.capture(), "baseline_value": None, "attempt": None,
                "history": [], "baseline_result": None, "inflight": None})
        return self.evaluate()

    def begin(self, hypothesis: str, calls: int = 1) -> dict:
        bounded_text(hypothesis)
        positive_count(calls, 10000)
        with self.binding.transaction():
            state, now = self.binding.load()
            _admit_transition("begin", state, hypothesis=hypothesis, calls=calls,
                              must_fail=state["status"] != "ready" or state["baseline_result"] is None,
                              expected_next="attempting", fallback_error="loop must have a baseline and no pending attempt")
            inputs = _inputs(self.project, state)
            inputs.assert_current(state["accepted"], restored=True)
            if budget_allows(state, now, calls, new_attempt=True):
                state["iterations"] += 1
                state["model_calls"] += calls
                state["attempt"] = {"id": uuid.uuid4().hex, "hypothesis": hypothesis,
                                    "started_at": now, "calls": calls, "result": None, "verdict": "pending"}
                state["status"] = "attempting"
            return self.binding.save(state)

    def reserve(self, calls: int) -> dict:
        positive_count(calls, 10000)
        with self.binding.transaction():
            state, now = self.binding.load()
            _admit_transition("reserve", state, calls=calls, must_fail=state["status"] != "attempting",
                              expected_next="attempting", fallback_error="calls require an active attempt")
            inputs = _inputs(self.project, state)
            inputs.assert_current(state["accepted"], restored=False)
            if budget_allows(state, now, calls):
                state["model_calls"] += calls
                state["attempt"]["calls"] += calls
            return self.binding.save(state)

    def evaluate(self) -> dict:
        return evaluate(self.binding)

    def resolve(self, accept: bool) -> dict:
        return resolve(self.binding, accept)

    def pause(self) -> dict:
        with self.binding.transaction():
            state, _ = self.binding.load()
            decision = _admit_transition("pause", state, must_fail=state["status"] in {"succeeded", "exhausted", "cancelled"},
                                         expected_next="paused", expected_clear_inflight=True,
                                         fallback_error="terminal loop cannot pause")
            _require_no_check(state)
            state["status"], state["inflight"] = decision["next_status"], None
            return self.binding.save(state)

    def resume(self) -> dict:
        with self.binding.transaction():
            state, now = self.binding.load()
            has_attempt = bool(state["attempt"])
            decision = _admit_transition("resume", state, has_attempt=has_attempt,
                                         must_fail=state["status"] not in {"paused", "checking"},
                                         expected_next="attempting" if has_attempt else "ready",
                                         expected_clear_inflight=True, expected_clear_result=has_attempt,
                                         fallback_error="loop is not paused or interrupted")
            _require_no_check(state)
            inputs = _inputs(self.project, state)
            inputs.assert_current(state["accepted"], restored=False)
            state["inflight"], state["status"] = None, decision["next_status"]
            if decision["clear_attempt_result"]:
                state["attempt"]["result"] = None
            budget_allows(state, now)
            return self.binding.save(state)

    def cancel(self) -> dict:
        with self.binding.transaction():
            state, _ = self.binding.load()
            decision = _admit_transition("cancel", state, must_fail=state["status"] == "succeeded",
                                         expected_next="cancelled", expected_clear_inflight=True,
                                         fallback_error="a successful loop cannot be rewritten as cancelled")
            _require_no_check(state)
            state["status"], state["inflight"] = decision["next_status"], None
            return self.binding.save(state)


def _admit_transition(
    action: str, state: dict, *, must_fail: bool, expected_next: str, fallback_error: str,
    hypothesis: str | None = None, calls: int | None = None, has_attempt: bool | None = None,
    expected_clear_inflight: bool = False, expected_clear_result: bool = False,
) -> dict:
    payload: dict = {"action": action, "status": state["status"]}
    if action == "begin":
        payload.update(
            has_baseline_result=state["baseline_result"] is not None,
            hypothesis=hypothesis, calls=calls,
        )
    elif action == "reserve":
        payload["calls"] = calls
    elif action == "resume":
        payload["has_attempt"] = bool(has_attempt)
    reply = NativeProbe.request("--completion-probe", "loop-state-transition", payload)
    keys = {"ok", "error", "next_status", "clear_inflight", "clear_attempt_result"}
    if (
        isinstance(reply, dict) and set(reply) == keys
        and type(reply["ok"]) is bool and type(reply["error"]) is str
        and type(reply["next_status"]) is str
        and type(reply["clear_inflight"]) is bool
        and type(reply["clear_attempt_result"]) is bool
        and reply["ok"] == (reply["error"] == "")
        and (not must_fail or not reply["ok"])
        and (
            not reply["ok"]
            or (
                reply["next_status"] == expected_next
                and reply["clear_inflight"] is expected_clear_inflight
                and reply["clear_attempt_result"] is expected_clear_result
            )
        )
    ):
        if not reply["ok"]:
            raise ValueError(reply["error"])
        return reply
    if must_fail:
        raise ValueError(fallback_error)
    return {
        "ok": True,
        "error": "",
        "next_status": expected_next,
        "clear_inflight": expected_clear_inflight,
        "clear_attempt_result": expected_clear_result,
    }


def _inputs(project: Path, state: dict) -> LoopInputs:
    return LoopInputs(project, state["config"]["owned"], state["config"]["verifiers"])
