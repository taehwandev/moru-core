//! owner: loop CLI start-config/exit policy, LoopRun state transitions, and LoopBinding writable-run admission.
//! allowed imports: serde_json and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: completion_process, agent_loop, agent_loop_state, agent_loop_binding, and loop parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Map, Value};

const MAX_PATHS: usize = 64;
const MAX_HYPOTHESIS_CHARS: usize = 280;
const MAX_CALLS: i64 = 10_000;

pub(super) struct LoopLifecyclePolicy;

impl LoopLifecyclePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "loop-cli-policy" => Self::cli_policy(payload),
            "loop-state-transition" => Self::state_transition(payload),
            "loop-binding-admission" => Self::binding_admission(payload),
            _ => None,
        }
    }

    fn cli_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "start_config" if obj.len() == 12 => {
                let objective = obj.get("objective")?.as_str()?;
                let owned = Self::str_list(obj.get("owned")?)?;
                let verifiers = Self::str_list(obj.get("verifiers")?)?;
                let directory = obj.get("directory")?.as_str()?;
                let goal_pattern = obj.get("goal_pattern")?.as_str()?;
                let regression_pattern = obj.get("regression_pattern")?.as_str()?;
                let max_iterations = obj.get("max_iterations")?.as_i64()?;
                let max_seconds = obj.get("max_seconds")?.as_i64()?;
                let max_model_calls = obj.get("max_model_calls")?.as_i64()?;
                let (dir_val, delta_val) = (obj.get("direction")?, obj.get("min_delta")?);
                if dir_val.is_null() != delta_val.is_null() {
                    return Some(
                        json!({"ok": false, "error": "direction and min-delta must be declared together", "config": null}),
                    );
                }
                let metric = if !dir_val.is_null() {
                    let d = dir_val.as_str()?;
                    if !matches!(d, "min" | "max") || !delta_val.as_f64()?.is_finite() {
                        return None;
                    }
                    json!({"direction": d, "min_delta": delta_val.clone()})
                } else {
                    Value::Null
                };
                Some(
                    json!({"ok": true, "error": "", "config": {"objective": objective, "owned": owned, "verifiers": verifiers, "directory": directory, "goal_pattern": goal_pattern, "regression_pattern": regression_pattern, "max_iterations": max_iterations, "max_seconds": max_seconds, "max_model_calls": max_model_calls, "metric": metric}}),
                )
            }
            "exit_code" if obj.len() == 2 => {
                let status = obj.get("status")?.as_str()?;
                Self::is_valid_state(status)
                    .then(|| json!({"exit_code": if status == "exhausted" { 4 } else { 0 }}))
            }
            _ => None,
        }
    }

    fn state_transition(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let (action, status) = (obj.get("action")?.as_str()?, obj.get("status")?.as_str()?);
        if !Self::is_valid_state(status) {
            return None;
        }
        let err = |msg: &str| {
            Some(
                json!({"ok": false, "error": msg, "next_status": "", "clear_inflight": false, "clear_attempt_result": false}),
            )
        };
        let ok = |next: &str, inflight: bool, result: bool| {
            Some(
                json!({"ok": true, "error": "", "next_status": next, "clear_inflight": inflight, "clear_attempt_result": result}),
            )
        };
        match action {
            "begin" if obj.len() == 5 => {
                let hyp = obj.get("hypothesis")?.as_str()?;
                let calls = obj.get("calls")?.as_i64()?;
                let has_baseline = Self::b(obj, "has_baseline_result")?;
                if !Self::is_bounded_text(hyp, MAX_HYPOTHESIS_CHARS) {
                    return err("expected bounded single-line text");
                }
                if !(1..=MAX_CALLS).contains(&calls) {
                    return err("count is outside the declared bounds");
                }
                if status != "ready" || !has_baseline {
                    return err("loop must have a baseline and no pending attempt");
                }
                ok("attempting", false, false)
            }
            "reserve" if obj.len() == 3 => {
                let calls = obj.get("calls")?.as_i64()?;
                if !(1..=MAX_CALLS).contains(&calls) {
                    return err("count is outside the declared bounds");
                }
                if status != "attempting" {
                    return err("calls require an active attempt");
                }
                ok("attempting", false, false)
            }
            "pause" if obj.len() == 2 => {
                if matches!(status, "succeeded" | "exhausted" | "cancelled") {
                    return err("terminal loop cannot pause");
                }
                ok("paused", true, false)
            }
            "resume" if obj.len() == 3 => {
                let has_attempt = Self::b(obj, "has_attempt")?;
                if !matches!(status, "paused" | "checking") {
                    return err("loop is not paused or interrupted");
                }
                ok(
                    if has_attempt { "attempting" } else { "ready" },
                    true,
                    has_attempt,
                )
            }
            "cancel" if obj.len() == 2 => {
                if status == "succeeded" {
                    return err("a successful loop cannot be rewritten as cancelled");
                }
                ok("cancelled", true, false)
            }
            _ => None,
        }
    }

    fn binding_admission(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let fail = |msg: &str| Some(json!({"ok": false, "error": msg}));
        let pass = || Some(json!({"ok": true, "error": ""}));
        match obj.get("kind")?.as_str()? {
            "init" if obj.len() == 7 => {
                let explicit = Self::opt_str(obj.get("explicit_run_id")?)?;
                let has_ev = Self::b(obj, "has_evidence")?;
                let ev_name = obj.get("evidence_name")?.as_str()?;
                let dir_name = obj.get("evidence_dir_name")?.as_str()?;
                let ev_canon = Self::b(obj, "evidence_is_canonical")?;
                let loop_canon = Self::b(obj, "loop_path_is_canonical")?;
                if explicit.is_some_and(|rid| !Self::is_hex32(rid)) {
                    return fail("invalid loop run id");
                }
                if !has_ev || ev_name != "preflight.json" {
                    return fail("loop requires an exact registered run");
                }
                if !Self::is_hex32(dir_name) {
                    return fail("loop requires a durable run directory");
                }
                if !loop_canon || !ev_canon {
                    return fail("loop state cannot follow symlinks");
                }
                pass()
            }
            "transaction" if obj.len() == 11 => {
                let owned = Self::b(obj, "owned")?;
                let run_state = Self::opt_str(obj.get("run_state")?)?;
                let run_cmd = Self::opt_str(obj.get("run_command")?)?;
                let route_cmd = Self::opt_str(obj.get("route_command")?)?;
                let run_fp = Self::opt_str(obj.get("run_route_fingerprint")?)?;
                let exp_fp = obj.get("expected_route_fingerprint")?.as_str()?;
                let preflight_proj = Self::opt_str(obj.get("preflight_project")?)?;
                let exp_proj = obj.get("expected_project")?.as_str()?;
                let read_only = Self::b(obj, "read_only")?;
                let same_session = Self::b(obj, "same_session")?;
                let allowed = owned
                    && run_state == Some("running")
                    && run_cmd == route_cmd
                    && run_fp == Some(exp_fp)
                    && preflight_proj == Some(exp_proj)
                    && !read_only
                    && !Self::is_read_route(route_cmd.unwrap_or(""))
                    && same_session;
                if !allowed {
                    return fail("loop requires the current writable run owner");
                }
                pass()
            }
            "clock" if obj.len() == 3 => {
                let (now, updated_at) =
                    (obj.get("now")?.as_f64()?, obj.get("updated_at")?.as_f64()?);
                if !now.is_finite() || !updated_at.is_finite() {
                    return None;
                }
                if now < updated_at {
                    return fail("clock moved backwards; budgets cannot be extended");
                }
                pass()
            }
            _ => None,
        }
    }

    fn str_list(value: &Value) -> Option<Vec<&str>> {
        let items = value.as_array()?;
        (items.len() <= MAX_PATHS)
            .then(|| items.iter().map(Value::as_str).collect())
            .flatten()
    }

    fn opt_str(value: &Value) -> Option<Option<&str>> {
        if value.is_null() {
            Some(None)
        } else {
            Some(Some(value.as_str()?))
        }
    }

    fn is_valid_state(status: &str) -> bool {
        matches!(
            status,
            "ready"
                | "attempting"
                | "checking"
                | "evaluated"
                | "paused"
                | "succeeded"
                | "exhausted"
                | "cancelled"
        )
    }

    fn is_bounded_text(value: &str, max_chars: usize) -> bool {
        !Text::py_strip(value).is_empty()
            && value.chars().count() <= max_chars
            && !value.chars().any(|ch| (ch as u32) < 32)
    }

    fn is_hex32(value: &str) -> bool {
        value.len() == 32
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn is_read_route(command: &str) -> bool {
        matches!(
            command,
            "ambiguity" | "analysis" | "docs-review" | "review" | "triage" | "plan" | "planning"
        )
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }
}

#[cfg(test)]
#[path = "loop_lifecycle_policy_tests.rs"]
mod tests;
