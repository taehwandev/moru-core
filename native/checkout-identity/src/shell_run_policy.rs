//! owner: shell-run label validation, admission/wait-phase policy, exit/memory verdict classification, and CLI argument validation.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_shell_run, shell_run_policy_tests, and test_agent_shell_run_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const LABEL_ERROR: &str =
    "use a short public label (letters, digits, spaces, dot, dash, underscore)";

pub(super) struct ShellRunPolicy;

impl ShellRunPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "shell-run-label-validate" => Self::label_validate(payload),
            "shell-run-admission-plan" => Self::admission_plan(payload),
            "shell-run-exit-classify" => Self::exit_classify(payload),
            "shell-run-cli-validate" => Self::cli_validate(payload),
            _ => None,
        }
    }

    fn label_validate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let value = obj.get("value")?.as_str()?;
        let mut chars = value.chars();
        let first_ok = chars
            .next()
            .is_some_and(|ch| PythonText::word(ch) || ch == '-');
        let mut count = usize::from(first_ok);
        let mut rest_ok = true;
        for ch in chars {
            count += 1;
            if count > 48 || !(PythonText::word(ch) || matches!(ch, ' ' | '.' | '-')) {
                rest_ok = false;
                break;
            }
        }
        let valid = first_ok && rest_ok;
        let error = (!valid).then_some(LABEL_ERROR);
        Some(json!({"valid": valid, "error": error}))
    }

    fn admission_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "plan" if obj.len() == 4 => {
                let workload = opt_str(obj.get("workload")?)?;
                let detected_lane = opt_str(obj.get("detected_lane")?)?;
                let heavy = obj.get("heavy")?.as_bool()?;
                let slot_kind = match workload {
                    Some("single") => None,
                    Some("build" | "suite") => Some("build"),
                    _ => detected_lane.filter(|s| !s.is_empty()),
                };
                let has_workload = workload.is_some_and(|s| !s.is_empty());
                let needs_memory_limit = has_workload || slot_kind.is_some() || heavy;
                let memory_test_mode = matches!(workload, Some("single" | "suite"));
                let ticket_env = slot_kind.map(|kind| {
                    if kind == "check" {
                        "MORU_CHECK_TICKET"
                    } else {
                        "MORU_BUILD_TICKET"
                    }
                });
                Some(json!({
                    "slot_kind": slot_kind,
                    "needs_memory_limit": needs_memory_limit,
                    "memory_test_mode": memory_test_mode,
                    "ticket_env": ticket_env,
                }))
            }
            "wait_phase" if obj.len() == 7 => {
                let slot_kind = obj.get("slot_kind")?.as_str().filter(|s| !s.is_empty())?;
                let position = obj.get("position")?.as_i64()?;
                let limit = obj.get("limit")?.as_i64()?;
                let reason = obj.get("reason")?.as_str()?;
                let disk_free_bytes = opt_i64(obj.get("disk_free_bytes")?)?;
                let disk_status = opt_str(obj.get("disk_status")?)?;
                let detail = match reason {
                    "queue" => format!("queue #{}", position.checked_sub(limit)?),
                    "memory_low" => "low memory".to_owned(),
                    "disk_low" => {
                        let free = disk_free_bytes?;
                        let mut text = format!("disk_low, {free} bytes free");
                        if disk_status == Some("disk_emergency") {
                            text.push_str(", disk_emergency");
                        }
                        text
                    }
                    _ => return None,
                };
                Some(json!({
                    "phase": format!("Waiting for {slot_kind} slot ({detail})"),
                    "log_on_change": reason == "disk_low",
                }))
            }
            _ => None,
        }
    }

    fn exit_classify(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "child_exit" if obj.len() == 3 => {
                let code = obj.get("code")?.as_i64()?;
                let quota_exit_code = opt_i64(obj.get("quota_exit_code")?)?;
                if quota_exit_code == Some(code) {
                    return Some(json!({"state": "quota_limited", "exit_code": code}));
                }
                let state = if code == 0 { "done" } else { "failed" };
                let exit_code = if code < 0 {
                    128i64.checked_sub(code)?
                } else {
                    code
                };
                Some(json!({"state": state, "exit_code": exit_code}))
            }
            "memory_sample" if obj.len() == 5 => {
                let footprint_bytes = obj.get("footprint_bytes")?.as_u64()?;
                let limit_bytes = obj.get("limit_bytes")?.as_u64()?;
                let largest_pid = obj.get("largest_pid")?.as_i64()?;
                let largest_bytes = obj.get("largest_bytes")?.as_u64()?;
                let exceeded = footprint_bytes > limit_bytes;
                let reason = if exceeded {
                    "memory limit exceeded"
                } else {
                    "memory"
                };
                let message = format!(
                    "{reason}: {footprint_bytes} / {limit_bytes} bytes, largest PID {largest_pid} ({largest_bytes} bytes)"
                );
                let exit_code = if exceeded { 137 } else { 0 };
                Some(json!({
                    "exceeded": exceeded,
                    "message": message,
                    "exit_code": exit_code,
                }))
            }
            _ => None,
        }
    }

    fn cli_validate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "run_args" if obj.len() == 11 => Self::validate_run_args(obj),
            "stop_wait_args" if obj.len() == 4 => Self::validate_stop_wait_args(obj),
            "step_env" if obj.len() == 4 => {
                let name = obj.get("name")?.as_str()?;
                let tail = obj
                    .get("parent_parts_tail")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                let is_resolved_same = obj.get("is_resolved_same")?.as_bool()?;
                let is_hex_id = name.len() == 32
                    && name.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
                let tail_ok = matches!(tail.as_slice(), [".moru", "shell-runs"]);
                let valid = is_hex_id && tail_ok && is_resolved_same;
                let error = (!valid).then_some("step must run inside a wrapped command");
                Some(json!({"valid": valid, "error": error}))
            }
            _ => None,
        }
    }

    fn validate_run_args(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let action = obj.get("action")?.as_str()?;
        if !matches!(action, "run" | "start") {
            return None;
        }
        let passthrough = obj.get("passthrough")?.as_bool()?;
        let heavy = obj.get("heavy")?.as_bool()?;
        let command = obj
            .get("command")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let timeout = opt_i64(obj.get("timeout")?)?;
        let quota_exit_code = opt_i64(obj.get("quota_exit_code")?)?;
        let detected_lane = opt_str(obj.get("detected_lane")?)?;
        let workload = opt_str(obj.get("workload")?)?;
        let project_is_dir = obj.get("project_is_dir")?.as_bool()?;
        let has_hq_run_id = obj.get("has_hq_run_id")?.as_bool()?;
        let stripped = if command.first().copied() == Some("--") {
            &command[1..]
        } else {
            &command[..]
        };
        let error = if action == "start" && passthrough {
            Some("--passthrough requires a foreground run")
        } else if stripped.is_empty() || timeout.is_some_and(|t| t < 1) {
            Some("provide a command and a positive timeout if used")
        } else if quota_exit_code.is_some_and(|q| !(1..=255).contains(&q)) {
            Some("quota exit code must be in 1..255")
        } else {
            None
        };
        let has_lane = detected_lane.is_some_and(|s| !s.is_empty());
        let has_workload = workload.is_some_and(|s| !s.is_empty());
        let timeout_fits = timeout.unwrap_or(0) <= 0xffff_ffff;
        let can_exec_native = error.is_none()
            && !heavy
            && !passthrough
            && !has_lane
            && !has_workload
            && project_is_dir
            && timeout_fits
            && !has_hq_run_id;
        Some(json!({
            "valid": error.is_none(),
            "error": error,
            "command": stripped,
            "can_exec_native": can_exec_native,
        }))
    }

    fn validate_stop_wait_args(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let action = obj.get("action")?.as_str()?;
        let classification = obj.get("classification")?.as_str()?;
        let value = match (classification, obj.get("value")?) {
            ("finite", Value::Number(num)) => {
                let v = num.as_f64()?;
                if !v.is_finite() {
                    return None;
                }
                Some(v)
            }
            ("pos_inf" | "neg_inf" | "nan", Value::Null) => None,
            _ => return None,
        };
        let (valid, error) = match action {
            "stop" => {
                let ok = classification != "neg_inf" && !value.is_some_and(|v| v < 0.0);
                (ok, (!ok).then_some("wait must be non-negative"))
            }
            "wait" => {
                let ok = classification == "finite" && value.is_some_and(|v| v >= 0.0);
                (
                    ok,
                    (!ok).then_some("timeout must be finite and non-negative"),
                )
            }
            _ => return None,
        };
        Some(json!({"valid": valid, "error": error}))
    }
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn opt_i64(value: &Value) -> Option<Option<i64>> {
    match value {
        Value::Null => Some(None),
        Value::Number(num) => Some(Some(num.as_i64()?)),
        _ => None,
    }
}

#[cfg(test)]
#[path = "shell_run_policy_tests.rs"]
mod tests;
