//! owner: watchdog scheduler worker capacity, priority claim selection, and task transition admission policy.
//! allowed imports: serde_json only.
//! forbidden imports: filesystem, process execution, environment reads, clocks, locks, and writes.
//! callers/tests: watchdog_policy_probe, agent_scheduler, and watchdog parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_TASKS: usize = 512;

pub(super) struct WatchdogSchedulerPolicy;

impl WatchdogSchedulerPolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "capacity" if obj.len() == 3 => {
                let slices = obj.get("independent_slices")?.as_i64()?;
                let workers = obj.get("requested_workers")?.as_i64()?;
                let cap = if slices < 2 { 1 } else { workers.clamp(2, 3) };
                Some(json!({"capacity": cap}))
            }
            "claim_next" if obj.len() == 3 => Self::claim_next(obj),
            "guard_transition" if obj.len() == 9 => Self::guard_transition(obj),
            _ => None,
        }
    }

    fn claim_next(obj: &Map<String, Value>) -> Option<Value> {
        let cap = obj.get("capacity")?.as_i64()?;
        if cap < 1 {
            return Some(json!({
                "ok": false,
                "error": "capacity must be positive",
                "selected_index": null,
            }));
        }
        let tasks = obj.get("tasks")?.as_array()?;
        if tasks.len() > MAX_TASKS {
            return None;
        }
        let mut running = 0i64;
        let mut best: Option<(usize, i64, &str)> = None;
        for (idx, item) in tasks.iter().enumerate() {
            let m = item.as_object()?;
            if m.len() != 3 {
                return None;
            }
            let state = m.get("state")?.as_str()?;
            let priority = m.get("priority")?.as_i64()?;
            let queued_at = m.get("queued_at")?.as_str()?;
            if state == "running" {
                running += 1;
            } else if state == "queued" {
                let better = best.map_or(true, |(_, bp, bq)| (priority, queued_at) > (bp, bq));
                if better {
                    best = Some((idx, priority, queued_at));
                }
            }
        }
        let selected = if running >= cap {
            None
        } else {
            best.map(|(i, _, _)| i)
        };
        Some(json!({"ok": true, "error": "", "selected_index": selected}))
    }

    fn guard_transition(obj: &Map<String, Value>) -> Option<Value> {
        let action = obj.get("action")?.as_str()?;
        let task_state = obj.get("task_state")?.as_str()?;
        let attempt = obj.get("attempt")?.as_i64()?;
        let capacity = Self::opt_i64(obj.get("capacity")?)?;
        let running = obj.get("running_count")?.as_i64().filter(|&v| v >= 0)?;
        let target_state = Self::opt_str(obj.get("target_state")?)?;
        let exp_state = Self::opt_str(obj.get("expected_state")?)?;
        let exp_attempt = Self::opt_i64(obj.get("expected_attempt")?)?;
        let attempt_ok = exp_attempt.map_or(true, |e| e == attempt);
        let (admit, next) = match action {
            "claim" => {
                let cap = capacity?;
                if cap < 1 {
                    return Some(json!({
                        "ok": false,
                        "error": "capacity must be positive",
                        "admit": false,
                        "next_state": null,
                    }));
                }
                (
                    running < cap && task_state == "queued" && attempt_ok,
                    "running",
                )
            }
            "transition" => {
                let ts = target_state?;
                if !matches!(
                    ts,
                    "queued" | "running" | "completed" | "failed" | "cancelled"
                ) {
                    return Some(json!({
                        "ok": false,
                        "error": format!("unsupported task state: {ts}"),
                        "admit": false,
                        "next_state": null,
                    }));
                }
                (
                    exp_state.map_or(true, |s| s == task_state) && attempt_ok,
                    ts,
                )
            }
            "heartbeat" => (task_state == "running" && attempt_ok, "running"),
            "cancel" => (matches!(task_state, "queued" | "running"), "cancelled"),
            _ => return None,
        };
        Some(json!({
            "ok": true,
            "error": "",
            "admit": admit,
            "next_state": if admit { json!(next) } else { Value::Null },
        }))
    }

    fn opt_str(v: &Value) -> Option<Option<&str>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_str()?))
        }
    }

    fn opt_i64(v: &Value) -> Option<Option<i64>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_i64()?))
        }
    }
}
