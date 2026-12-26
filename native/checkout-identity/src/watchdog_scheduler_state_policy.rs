//! owner: WatchdogSchedulerStatePolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_scheduler.py, watchdog_scheduler_state_policy_tests.rs, test_agent_os_watchdog_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_watchdog_phase2_native tests.test_agent_scheduler.

use serde_json::{json, Map, Value};

const SCHEMA_VERSION: i64 = 1;

pub(super) struct WatchdogSchedulerStatePolicy;

impl WatchdogSchedulerStatePolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "plan_enqueue" => plan_enqueue(obj),
            "plan_checkpoint" => plan_checkpoint(obj),
            "normalize_state" => normalize_state(obj),
            _ => None,
        }
    }
}

fn plan_enqueue(obj: &Map<String, Value>) -> Option<Value> {
    let run_id = match obj.get("run_id") {
        Some(Value::String(s)) if !s.is_empty() => s.as_str(),
        _ => {
            return Some(json!({
                "ok": false,
                "error": "run_id is required",
                "record_fields": Value::Null,
                "keep_from_index": 0,
            }));
        }
    };
    let priority = obj.get("priority")?.as_i64()?;
    let slices = obj.get("independent_slices")?.as_i64()?.max(0);
    let workers = obj.get("requested_workers")?.as_i64()?.max(1);
    let max_retries = obj.get("max_retries")?.as_i64()?;
    let max_attempts = max_retries.checked_add(1)?.max(1);
    let partial = match obj.get("partial_result_id") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) if s.is_empty() => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    let existing_count = usize::try_from(obj.get("existing_count")?.as_u64()?).ok()?;
    let max_tasks = usize::try_from(obj.get("max_tasks")?.as_u64()?).ok()?;
    if max_tasks == 0 {
        return None;
    }
    let keep_from = existing_count.checked_add(1)?.saturating_sub(max_tasks);
    Some(json!({
        "ok": true,
        "error": "",
        "record_fields": {
            "run_id": run_id,
            "priority": priority,
            "independent_slices": slices,
            "requested_workers": workers,
            "attempt": 1,
            "max_attempts": max_attempts,
            "state": "queued",
            "partial_result_id": partial,
        },
        "keep_from_index": keep_from,
    }))
}

fn plan_checkpoint(obj: &Map<String, Value>) -> Option<Value> {
    let result_id = match obj.get("result_id") {
        Some(Value::String(s)) if !s.is_empty() => s.as_str(),
        _ => {
            return Some(json!({
                "ok": false,
                "error": "result_id is required",
                "target_index": Value::Null,
            }));
        }
    };
    let task_id = obj.get("task_id")?.as_str()?;
    let tasks = obj.get("tasks")?.as_array()?;
    if tasks.len() > 512 {
        return None;
    }
    let mut found: Option<usize> = None;
    for (idx, item) in tasks.iter().enumerate() {
        let row = item.as_object()?;
        let row_id = row.get("task_id").and_then(Value::as_str);
        let state = row.get("state").and_then(Value::as_str);
        if row_id == Some(task_id) && state == Some("running") {
            found = Some(idx);
            break;
        }
    }
    let _ = result_id;
    Some(json!({
        "ok": true,
        "error": "",
        "target_index": found,
    }))
}

fn normalize_state(obj: &Map<String, Value>) -> Option<Value> {
    let version = obj.get("schema_version").and_then(Value::as_i64);
    let tasks_is_list = obj.get("tasks_is_list")?.as_bool()?;
    let valid = version == Some(SCHEMA_VERSION) && tasks_is_list;
    Some(json!({"valid": valid, "reset_empty": !valid}))
}

#[cfg(test)]
#[path = "watchdog_scheduler_state_policy_tests.rs"]
mod tests;
