//! owner: WatchdogIpcPolicy; allowed imports: serde_json and std::collections::BTreeMap;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_ipc.py, watchdog_ipc_policy_tests.rs, test_agent_os_watchdog_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_watchdog_phase2_native tests.test_agent_ipc.

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

const SCHEMA_VERSION: i64 = 1;

pub(super) struct WatchdogIpcPolicy;

impl WatchdogIpcPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_event" => validate_event(obj),
            "filter_events" => filter_events(obj),
            "summarize_events" => summarize_events(obj),
            "append_bounds" => append_bounds(obj),
            _ => None,
        }
    }
}

fn is_safe_enum(s: &str) -> bool {
    let bytes = s.as_bytes();
    if bytes.is_empty() || bytes.len() > 64 {
        return false;
    }
    if !bytes[0].is_ascii_lowercase() {
        return false;
    }
    bytes[1..]
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'.' | b'-'))
}

fn is_safe_opaque(s: &str) -> bool {
    let bytes = s.as_bytes();
    if bytes.is_empty() || bytes.len() > 128 {
        return false;
    }
    bytes
        .iter()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b':' | b'-'))
}

fn validate_event(obj: &Map<String, Value>) -> Option<Value> {
    for label in ["event_type", "state"] {
        match obj.get(label) {
            None | Some(Value::Null) => {
                if label == "event_type" {
                    return Some(
                        json!({"valid": false, "error": "event_type must be a safe enum"}),
                    );
                }
            }
            Some(Value::String(s)) if is_safe_enum(s) => {}
            _ => {
                return Some(json!({
                    "valid": false,
                    "error": format!("{label} must be a safe enum"),
                }));
            }
        }
    }
    for label in ["worker_id", "result_id"] {
        match obj.get(label) {
            None | Some(Value::Null) => {}
            Some(Value::String(s)) if is_safe_opaque(s) => {}
            _ => {
                return Some(json!({
                    "valid": false,
                    "error": format!("{label} must be an opaque identifier"),
                }));
            }
        }
    }
    match obj.get("attempt") {
        None | Some(Value::Null) => {}
        Some(Value::Number(n)) if n.as_i64().is_some_and(|v| v >= 1) => {}
        _ => {
            return Some(json!({
                "valid": false,
                "error": "attempt must be a positive integer",
            }));
        }
    }
    Some(json!({"valid": true, "error": ""}))
}

fn filter_events(obj: &Map<String, Value>) -> Option<Value> {
    let version = obj.get("schema_version").and_then(Value::as_i64);
    let wanted = match obj.get("event_type") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    if version != Some(SCHEMA_VERSION) {
        return Some(json!({"indexes": []}));
    }
    let Some(events) = obj.get("events").and_then(Value::as_array) else {
        return Some(json!({"indexes": []}));
    };
    let mut indexes: Vec<usize> = Vec::new();
    for (idx, item) in events.iter().enumerate() {
        let Some(row) = item.as_object() else {
            continue;
        };
        if let Some(target) = wanted {
            if row.get("event_type").and_then(Value::as_str) != Some(target) {
                continue;
            }
        }
        indexes.push(idx);
    }
    Some(json!({"indexes": indexes}))
}

fn summarize_events(obj: &Map<String, Value>) -> Option<Value> {
    let version = obj.get("schema_version").and_then(Value::as_i64);
    if version != Some(SCHEMA_VERSION) {
        return Some(json!({"counts": {}, "total": 0}));
    }
    let Some(events) = obj.get("events").and_then(Value::as_array) else {
        return Some(json!({"counts": {}, "total": 0}));
    };
    let mut counts: BTreeMap<String, u64> = BTreeMap::new();
    let mut total: usize = 0;
    for item in events {
        let Some(row) = item.as_object() else {
            continue;
        };
        let key = match row.get("event_type") {
            Some(Value::String(s)) if !s.is_empty() => s.clone(),
            _ => "unknown".to_owned(),
        };
        *counts.entry(key).or_insert(0) += 1;
        total += 1;
    }
    Some(json!({"counts": counts, "total": total}))
}

fn append_bounds(obj: &Map<String, Value>) -> Option<Value> {
    let schema_valid = obj.get("schema_version").and_then(Value::as_i64) == Some(SCHEMA_VERSION)
        && obj.get("events_is_list")?.as_bool()?;
    let existing = usize::try_from(obj.get("existing_count")?.as_u64()?).ok()?;
    let max_events = usize::try_from(obj.get("max_events")?.as_u64()?).ok()?;
    if max_events == 0 {
        return None;
    }
    if !schema_valid {
        return Some(json!({"reset_list": true, "keep_from_index": 0, "dropped_count": 0}));
    }
    let new_total = existing.checked_add(1)?;
    let keep_from = new_total.saturating_sub(max_events);
    Some(json!({
        "reset_list": false,
        "keep_from_index": keep_from,
        "dropped_count": keep_from,
    }))
}

#[cfg(test)]
#[path = "watchdog_ipc_policy_tests.rs"]
mod tests;
