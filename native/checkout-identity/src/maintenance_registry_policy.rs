//! owner: MaintenanceRegistryPolicy; allowed imports: serde_json, std::collections::HashMap, crate::overhead_stamp::OverheadStamp;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_run_registry.py, maintenance_registry_policy_tests.rs, test_agent_os_maintenance_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_maintenance_phase2_native tests.test_agent_run_registry.

use crate::overhead_stamp::OverheadStamp;
use serde_json::{json, Map, Value};
use std::collections::HashMap;

const CLAIM_HOLDING_STATES: &[&str] = &["claiming", "running", "paused", "resuming"];
const SETTLED_STATES: &[&str] = &["completed", "cancelled"];
const TERMINAL_HQ_OUTCOMES: &[&str] = &["done", "failed", "stopped", "superseded", "cancelled"];

pub(super) struct MaintenanceRegistryPolicy;

impl MaintenanceRegistryPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "bounded_history" => bounded_history(obj),
            "resume_holder_state" => resume_holder_state(obj),
            "scoped_stale_sweep" => scoped_stale_sweep(obj),
            "settle_checkout_runs" => settle_checkout_runs(obj),
            _ => None,
        }
    }
}

fn bounded_history(obj: &Map<String, Value>) -> Option<Value> {
    let states = obj.get("states")?.as_array()?;
    let max_runs = usize::try_from(obj.get("max_runs")?.as_u64()?).ok()?;
    if max_runs == 0 {
        return None;
    }
    if states.len() <= max_runs {
        let keep_indexes: Vec<usize> = (0..states.len()).collect();
        return Some(json!({"keep_indexes": keep_indexes}));
    }
    let mut excess = states.len() - max_runs;
    let mut kept: Vec<usize> = Vec::with_capacity(states.len());
    for (idx, value) in states.iter().enumerate() {
        let state_str = match value {
            Value::Null => "",
            Value::String(s) => s.as_str(),
            _ => return None,
        };
        if excess > 0 && SETTLED_STATES.contains(&state_str) {
            excess -= 1;
            continue;
        }
        kept.push(idx);
    }
    if kept.len() > max_runs {
        let drop_front = kept.len() - max_runs;
        kept.drain(..drop_front);
    }
    Some(json!({"keep_indexes": kept}))
}

fn parse_stamp_opt(value: Option<&Value>) -> Option<Option<OverheadStamp>> {
    match value {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(raw)) => OverheadStamp::parse(raw),
        _ => None,
    }
}

fn classify_holder(
    updated: Option<&OverheadStamp>,
    now: &OverheadStamp,
    stale_after_seconds: i64,
    grace_multiplier: i64,
    owner_death_proven: bool,
    owner_gone: bool,
) -> Option<&'static str> {
    if owner_death_proven {
        return Some("dead_proven");
    }
    let Some(stamp) = updated else {
        return Some(if owner_gone { "unproven_wait" } else { "live" });
    };
    if stamp.aware() != now.aware() {
        return None;
    }
    let stale_us = stale_after_seconds.checked_mul(1_000_000)?;
    let cutoff = now.ticks().checked_sub(stale_us)?;
    if stamp.ticks() >= cutoff {
        return Some(if owner_gone { "unproven_wait" } else { "live" });
    }
    let grace_seconds = stale_after_seconds.checked_mul(grace_multiplier)?;
    let grace_us = grace_seconds.checked_mul(1_000_000)?;
    let ceiling = now.ticks().checked_sub(grace_us)?;
    if stamp.ticks() >= ceiling && !owner_gone {
        Some("live")
    } else {
        Some("unproven_expired")
    }
}

fn resume_holder_state(obj: &Map<String, Value>) -> Option<Value> {
    let now_raw = obj.get("now")?.as_str()?;
    let now = OverheadStamp::parse(now_raw)??;
    let stale_after = obj.get("stale_after_seconds")?.as_i64()?;
    let grace_mult = obj.get("grace_multiplier")?.as_i64()?;
    if stale_after < 1 || grace_mult < 1 {
        return None;
    }
    let owner_death_proven = obj.get("owner_death_proven")?.as_bool()?;
    let owner_gone = obj.get("owner_gone")?.as_bool()?;
    let updated = parse_stamp_opt(obj.get("updated_at"))?;
    let holder = classify_holder(
        updated.as_ref(),
        &now,
        stale_after,
        grace_mult,
        owner_death_proven,
        owner_gone,
    )?;
    Some(json!({"holder": holder}))
}

fn scoped_stale_sweep(obj: &Map<String, Value>) -> Option<Value> {
    let sweep_dead_owners = obj.get("sweep_dead_owners")?.as_bool()?;
    let now_raw = obj.get("now")?.as_str()?;
    let now = OverheadStamp::parse(now_raw)??;
    let stale_after = obj.get("stale_after_seconds")?.as_i64()?;
    let grace_mult = obj.get("grace_multiplier")?.as_i64()?;
    if stale_after < 1 || grace_mult < 1 {
        return None;
    }
    let cutoff = now
        .ticks()
        .checked_sub(stale_after.checked_mul(1_000_000)?)?;
    let runs = obj.get("runs")?.as_array()?;
    let mut recovered: Vec<usize> = Vec::new();
    let mut held: Vec<usize> = Vec::new();
    for (idx, item) in runs.iter().enumerate() {
        let row = item.as_object()?;
        let state = match row.get("state") {
            Some(Value::String(s)) => s.as_str(),
            None | Some(Value::Null) => continue,
            _ => return None,
        };
        if !CLAIM_HOLDING_STATES.contains(&state) {
            continue;
        }
        let same_path = row.get("same_path")?.as_bool()?;
        if !same_path && !sweep_dead_owners {
            continue;
        }
        let owner_death_proven = row.get("owner_death_proven")?.as_bool()?;
        let owner_gone = row.get("owner_gone")?.as_bool()?;
        let updated = parse_stamp_opt(row.get("updated_at"))?;
        let holder = classify_holder(
            updated.as_ref(),
            &now,
            stale_after,
            grace_mult,
            owner_death_proven,
            owner_gone,
        )?;
        if !same_path {
            if holder != "dead_proven" {
                continue;
            }
        } else if holder != "dead_proven" && holder != "unproven_expired" {
            if holder == "live" {
                if let Some(stamp) = updated.as_ref() {
                    if stamp.aware() != now.aware() {
                        return None;
                    }
                    if stamp.ticks() < cutoff {
                        held.push(idx);
                    }
                }
            }
            continue;
        }
        recovered.push(idx);
    }
    Some(json!({"recovered": recovered, "held": held}))
}

fn settle_checkout_runs(obj: &Map<String, Value>) -> Option<Value> {
    let runs = obj.get("runs")?.as_array()?;
    let attempts_map = obj.get("hq_attempts")?.as_object()?;
    let cwd_in_project = obj.get("cwd_in_project")?.as_bool()?;
    let mut attempts: HashMap<&str, &str> = HashMap::with_capacity(attempts_map.len());
    for (k, v) in attempts_map {
        attempts.insert(k.as_str(), v.as_str()?);
    }
    let mut candidates: Vec<(usize, &str, bool)> = Vec::new();
    for (idx, item) in runs.iter().enumerate() {
        let row = item.as_object()?;
        let state = match row.get("state") {
            Some(Value::String(s)) => s.as_str(),
            None | Some(Value::Null) => "",
            _ => return None,
        };
        if SETTLED_STATES.contains(&state) {
            continue;
        }
        let hq_id = match row.get("hq_run_id") {
            Some(Value::String(s)) => s.as_str(),
            None | Some(Value::Null) => continue,
            _ => return None,
        };
        if let Some(&outcome) = attempts.get(hq_id) {
            let owners_gone = row.get("owners_gone")?.as_bool()?;
            candidates.push((idx, outcome, owners_gone));
        }
    }
    if candidates.is_empty() {
        return Some(json!({"status": "noop", "error": "", "updates": []}));
    }
    if cwd_in_project || candidates.iter().any(|&(_, _, gone)| !gone) {
        return Some(json!({
            "status": "error",
            "error": "a live process is using this worktree",
            "updates": [],
        }));
    }
    let mut updates: Vec<Value> = Vec::with_capacity(candidates.len());
    for (idx, outcome, _) in candidates {
        if !TERMINAL_HQ_OUTCOMES.contains(&outcome) {
            return Some(json!({
                "status": "error",
                "error": "HQ attempt is not terminal",
                "updates": [],
            }));
        }
        let next_state = if outcome == "done" {
            "completed"
        } else {
            "cancelled"
        };
        updates.push(json!({
            "index": idx,
            "state": next_state,
            "hq_terminal_state": outcome,
            "settled_reason": "hq_closeout",
        }));
    }
    Some(json!({"status": "ok", "error": "", "updates": updates}))
}

#[cfg(test)]
#[path = "maintenance_registry_policy_tests.rs"]
mod tests;
