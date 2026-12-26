"""Closed enrollment and persistence boundaries for opt-in loop runs.

Owner: loop JSON validation and reference policy. Imports: stdlib and pure native
decision transport. No verifier execution, source writes or authorization. Callers/tests: loop state and contract tests.
"""

from __future__ import annotations

import json
import math

from support.native_probe_transport import NativeProbe


CONFIG_FIELDS = {"objective", "owned", "verifiers", "directory", "goal_pattern",
                 "regression_pattern", "max_iterations", "max_seconds", "max_model_calls", "metric"}
STATE_FIELDS = {"schema_version", "run_id", "config", "created_at", "deadline",
                "updated_at", "status", "iterations", "model_calls", "accepted",
                "baseline_value", "attempt", "history", "baseline_result", "inflight"}
STATES = {"ready", "attempting", "checking", "evaluated", "paused", "succeeded", "exhausted", "cancelled"}


def bounded_text(value: object, maximum: int = 280) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(char) < 32 for char in value)):
        raise ValueError("expected bounded single-line text")
    return value


def finite_number(value: object) -> float:
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("expected finite numeric value")
    return float(value)


def positive_count(value: object, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError("count is outside the declared bounds")
    return value


def validate_config(config: dict) -> None:
    if not isinstance(config, dict) or set(config) != CONFIG_FIELDS:
        raise ValueError("invalid loop contract fields")
    bounded_text(config["objective"])
    positive_count(config["max_iterations"], 1000)
    positive_count(config["max_seconds"], 86400)
    positive_count(config["max_model_calls"], 10000)
    for key in ("directory", "goal_pattern", "regression_pattern"):
        bounded_text(config[key], 240)
    for key in ("owned", "verifiers"):
        if not isinstance(config[key], list) or not 1 <= len(config[key]) <= 64:
            raise ValueError("loop file lists must contain 1 to 64 paths")
    metric = config["metric"]
    if metric is not None:
        if (not isinstance(metric, dict) or set(metric) != {"direction", "min_delta"}
                or metric["direction"] not in {"min", "max"}
                or finite_number(metric["min_delta"]) <= 0):
            raise ValueError("invalid measurement contract")


def _attempt_totals(rows: list[dict]) -> dict[str, int]:
    expected = {
        "iterations": len(rows),
        "calls": sum(row["calls"] for row in rows),
        "distinct": len({row["id"] for row in rows}),
    }
    if not rows or len(rows) > 1000 or expected["calls"] > 10000:
        return expected
    try:
        if not NativeProbe.available():
            return expected
        reply = NativeProbe.request("--completion-probe", "loop-attempt-totals", {
            "attempts": [[row["id"], row["calls"]] for row in rows],
        })
    except (OSError, ValueError, RuntimeError):
        return expected
    if type(reply) is dict and reply == expected and all(type(n) is int for n in reply.values()):
        return reply
    return expected


def _activity_outcome(status: str, inflight: bool, attempt: bool) -> str:
    expected = "ok"
    if (status == "checking") != inflight:
        expected = "process"
    elif status in {"attempting", "evaluated"} and not attempt:
        expected = "attempt"
    try:
        if type(status) is str and NativeProbe.available():
            reply = NativeProbe.request("--completion-probe", "loop-activity", {
                "status": status, "inflight": inflight, "attempt": attempt,
            })
            if (type(reply) is dict and type(reply.get("outcome")) is str
                    and reply == {"outcome": expected}):
                return reply["outcome"]
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return expected


def validate_state(state: dict, run_id: str) -> None:
    if (not isinstance(state, dict) or set(state) != STATE_FIELDS
            or type(state["schema_version"]) is not int or state["schema_version"] != 1
            or state["run_id"] != run_id
            or state["status"] not in STATES):
        raise ValueError("invalid or incompatible loop state")
    validate_config(state["config"])
    for key in ("created_at", "deadline", "updated_at"):
        finite_number(state[key])
    if state["deadline"] != state["created_at"] + state["config"]["max_seconds"]:
        raise ValueError("loop deadline differs from enrollment")
    for key, limit in (("iterations", "max_iterations"), ("model_calls", "max_model_calls")):
        if type(state[key]) is not int or not 0 <= state[key] <= state["config"][limit]:
            raise ValueError("invalid consumed budget")
    _snapshot(state["accepted"])
    if state["baseline_value"] is not None:
        finite_number(state["baseline_value"])
    if not isinstance(state["history"], list) or len(state["history"]) > state["iterations"]:
        raise ValueError("invalid loop history")
    if state["attempt"] is not None:
        _attempt(state["attempt"])
    for item in state["history"]:
        _attempt(item)
        if item["verdict"] == "pending":
            raise ValueError("history cannot contain an unresolved verdict")
    rows = [*state["history"], *([state["attempt"]] if state["attempt"] else [])]
    totals = _attempt_totals(rows)
    if (totals["iterations"] != state["iterations"]
            or totals["calls"] != state["model_calls"]
            or totals["distinct"] != totals["iterations"]):
        raise ValueError("attempt history differs from consumed budgets")
    if state["inflight"] is not None:
        inflight = state["inflight"]
        if (not isinstance(inflight, dict) or set(inflight) != {"owner", "groups"}
                or not isinstance(inflight["groups"], list) or len(inflight["groups"]) > 2
                or len(set(inflight["groups"])) != len(inflight["groups"])):
            raise ValueError("invalid verification process group record")
        positive_count(inflight["owner"], 2 ** 31)
        for group in inflight["groups"]:
            positive_count(group, 2 ** 31)
    outcome = _activity_outcome(state["status"], state["inflight"] is not None, state["attempt"] is not None)
    if outcome == "process":
        raise ValueError("invalid verification process state")
    if outcome == "attempt":
        raise ValueError("active loop is missing its attempt")
    if state["baseline_result"] is not None:
        _result(state["baseline_result"], candidate=False)
    if len(json.dumps(state, allow_nan=False).encode()) > 2 * 1024 * 1024:
        raise ValueError("loop state exceeds storage budget")


def _snapshot(value: object) -> None:
    if (not isinstance(value, dict)
            or set(value) != {"head", "index", "outside", "owned", "verifiers"}
            or not all(isinstance(value[key], str) for key in ("head", "index", "outside"))
            or not all(isinstance(value[key], dict) for key in ("owned", "verifiers"))):
        raise ValueError("invalid accepted input snapshot")


def _attempt(value: object) -> None:
    if (not isinstance(value, dict)
            or set(value) != {"id", "hypothesis", "started_at", "calls", "result", "verdict"}
            or not isinstance(value["id"], str) or len(value["id"]) != 32
            or type(value["calls"]) is not int or value["calls"] < 1
            or value["verdict"] not in {"pending", "accepted", "rejected"}):
        raise ValueError("invalid loop attempt")
    bounded_text(value["hypothesis"])
    finite_number(value["started_at"])
    if value["result"] is not None:
        _result(value["result"], candidate=value["verdict"] == "pending")


def _result(value: object, *, candidate: bool) -> None:
    keys = {"regression", "goal", "value", "timely"} | ({"candidate"} if candidate else set())
    if not isinstance(value, dict) or set(value) != keys or type(value["timely"]) is not bool:
        raise ValueError("invalid observed loop result")
    if candidate:
        _snapshot(value["candidate"])
    if value["value"] is not None:
        finite_number(value["value"])
    for name in ("regression", "goal"):
        check = value[name]
        if (not isinstance(check, dict) or set(check) != {"exit", "tests", "passed"}
                or type(check["exit"]) is not int or type(check["tests"]) is not int
                or check["tests"] < 0 or type(check["passed"]) is not bool
                or check["passed"] and (check["exit"] != 0 or check["tests"] == 0)):
            raise ValueError("invalid observed check result")


def budget_allows(state: dict, now: float, calls: int = 0, *, new_attempt: bool = False) -> bool:
    config = state["config"]
    if state["status"] == "exhausted":
        return False
    if type(config) is dict and NativeProbe.available():
        result = NativeProbe.request("--completion-probe", "loop-budget", {
            "now": now, "deadline": state.get("deadline"),
            "new_attempt": new_attempt, "iterations": state.get("iterations"),
            "iteration_limit": config.get("max_iterations"), "used": state.get("model_calls"),
            "call_limit": config.get("max_model_calls"), "calls": calls,
        })
        # The child only returns a decision. This transaction alone can save state.
        if result is not None and set(result) == {"decision"}:
            decision = result["decision"]
            if decision == "allow":
                return True
            if decision == "exhausted":
                state["status"] = "exhausted"
                return False
            if decision == "over_budget":
                raise ValueError("requested calls exceed the remaining model-call budget")
    return _budget_reference(state, now, calls, new_attempt=new_attempt)


def _budget_reference(state: dict, now: float, calls: int, *, new_attempt: bool) -> bool:
    config = state["config"]
    if state["status"] == "exhausted":
        return False
    if (now >= state["deadline"]
            or new_attempt and state["iterations"] >= config["max_iterations"]
            or (new_attempt or calls > 0) and state["model_calls"] >= config["max_model_calls"]):
        state["status"] = "exhausted"
        return False
    if state["model_calls"] + calls > config["max_model_calls"]:
        raise ValueError("requested calls exceed the remaining model-call budget")
    return True


def _verdict_payload(result: dict, metric: dict | None, baseline: int | float | None) -> dict | None:
    value = result.get("value")
    # Match LoopVerdict's exact subtraction range before JSON can turn an
    # integer larger than u64 into a rounded floating-point value.
    if metric is not None and any(type(n) is int and abs(n) > 1 << 52
                                  for n in (value, baseline, metric.get("min_delta"))):
        return None
    return {"timely": result["timely"], "regression": result["regression"]["passed"],
            "goal": result["goal"]["passed"], "value": value, "metric": metric, "baseline": baseline}


def _read_verdict(observed: object) -> tuple[bool, bool] | None:
    if (type(observed) is dict and set(observed) == {"improves", "goal"}
            and all(type(value) is bool for value in observed.values())):
        return observed["improves"], observed["goal"]
    return None


def candidate_verdict(result: dict, *, metric: dict | None = None,
                      baseline: int | float | None = None) -> tuple[bool, bool]:
    """Return whether the candidate improves and whether it reaches the goal."""
    if NativeProbe.available() and (payload := _verdict_payload(result, metric, baseline)) is not None:
        verdict = _read_verdict(NativeProbe.request("--completion-probe", "loop-verdict", payload))
        if verdict is not None:
            return verdict
    return _verdict_reference(result, metric, baseline)


def _verdict_reference(result: dict, metric: dict | None, baseline: int | float | None) -> tuple[bool, bool]:
    goal = result["timely"] and result["regression"]["passed"] and result["goal"]["passed"]
    if metric is None:
        return goal, goal
    direction = 1 if metric["direction"] == "max" else -1
    improves = direction * (result["value"] - baseline) >= metric["min_delta"]
    return improves, goal


def result_summary(result: dict) -> dict:
    return {key: value for key, value in result.items() if key != "candidate"}
