//! owner: BehaviorTracePolicy; allowed imports: serde_json, std::collections::BTreeSet, crate::behavior_trace::BehaviorTrace, and child behavior_trace_cli_policy;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: scripts/agent_behavior_trace.py, behavior_trace_policy_tests.rs, test_agent_behavior_trace_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_behavior_trace tests.test_agent_behavior_trace_policy_native.

use crate::behavior_trace::BehaviorTrace;
use serde_json::{json, Value};
use std::collections::BTreeSet;

#[path = "behavior_trace_cli_policy.rs"]
mod cli;

const API_ERRORS: &[&str] = &[
    "review_record_too_large",
    "review_evidence_incomplete",
    "review_receipt_mismatch",
    "review_event_schema_invalid",
    "review_trace_too_large",
    "native_trace_rejected",
];

const FORBIDDEN_PRIVACY_KEYS: &[&str] = &[
    "api_key",
    "authorization",
    "content",
    "prompt",
    "request_digest",
    "response",
    "runtime_digest",
    "runtime_path",
    "secret",
    "session_id",
    "stderr",
    "stdout",
    "token",
];

pub(super) struct BehaviorTracePolicy;

impl BehaviorTracePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "behavior-trace-cli-parse" => cli::BehaviorTraceCliPolicy::parse(payload),
            "behavior-trace-validate-journal" => validate_journal(payload),
            "behavior-trace-normalize-export" => normalize_export(payload),
            "behavior-trace-privacy-guard" => evaluate_privacy_guard(payload),
            _ => None,
        }
    }
}

fn is_truthy_json(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|v| v != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(m)) => !m.is_empty(),
    }
}

fn validate_journal(payload: &Value) -> Option<Value> {
    let journal = payload.as_object()?.get("journal")?;
    let Some(obj) = journal.as_object() else {
        return Some(journal_err("review_evidence_incomplete"));
    };
    let phase_ok = obj.get("phase").and_then(Value::as_str) == Some("finished");
    let runtime_ok =
        is_truthy_json(obj.get("runtime_path")) && is_truthy_json(obj.get("runtime_digest"));
    let Some(events) = obj.get("events").and_then(Value::as_array) else {
        return Some(journal_err("review_evidence_incomplete"));
    };
    if !phase_ok || !runtime_ok {
        return Some(journal_err("review_evidence_incomplete"));
    }
    let Some(last) = events.last().and_then(Value::as_object) else {
        return Some(journal_err("review_receipt_mismatch"));
    };
    let last_type_ok = last.get("event_type").and_then(Value::as_str) == Some("review.finished");
    let last_status = last.get("status").unwrap_or(&Value::Null);
    let journal_status = obj.get("status").unwrap_or(&Value::Null);
    if !last_type_ok || last_status != journal_status {
        return Some(journal_err("review_receipt_mismatch"));
    }
    for item in events {
        let Some(ev) = item.as_object() else {
            return Some(journal_err("review_event_schema_invalid"));
        };
        if !ev.keys().all(|k| k == "event_type" || k == "status") {
            return Some(journal_err("review_event_schema_invalid"));
        }
    }
    let stripped: Vec<&str> = obj
        .keys()
        .map(String::as_str)
        .filter(|&k| k != "events")
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    Some(json!({
        "valid": true,
        "error": Value::Null,
        "event_count": events.len(),
        "final_status": last_status,
        "stripped_private_keys": stripped,
    }))
}

fn journal_err(code: &str) -> Value {
    json!({
        "valid": false,
        "error": code,
        "event_count": 0,
        "final_status": Value::Null,
        "stripped_private_keys": [],
    })
}

fn normalize_export(payload: &Value) -> Option<Value> {
    let input = payload.as_object()?.get("input")?;
    match BehaviorTrace::normalize(input) {
        Ok(trace) => Some(json!({"valid": true, "error": Value::Null, "trace": trace})),
        Err(code) => Some(json!({"valid": false, "error": code, "trace": Value::Null})),
    }
}

fn collect_forbidden(value: &Value, found: &mut BTreeSet<String>) {
    match value {
        Value::Object(map) => {
            for (key, child) in map {
                let lowered = key.to_ascii_lowercase();
                if FORBIDDEN_PRIVACY_KEYS.contains(&lowered.as_str()) {
                    found.insert(key.clone());
                }
                collect_forbidden(child, found);
            }
        }
        Value::Array(items) => {
            for child in items {
                collect_forbidden(child, found);
            }
        }
        _ => {}
    }
}

fn evaluate_privacy_guard(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "outbound_payload" => {
            let doc = obj.get("payload")?;
            let schema_ok = doc.as_object().is_some_and(|map| {
                let is_probe = map.len() == 4
                    && ["schema_version", "provider", "case_id", "events"]
                        .iter()
                        .all(|k| map.contains_key(*k));
                let is_export = map.len() == 2
                    && map.contains_key("schema_version")
                    && map.contains_key("runs");
                is_probe || is_export
            });
            let mut found = BTreeSet::new();
            collect_forbidden(doc, &mut found);
            let forbidden: Vec<String> = found.into_iter().collect();
            Some(json!({
                "safe": schema_ok && forbidden.is_empty(),
                "schema_ok": schema_ok,
                "forbidden_keys": forbidden,
            }))
        }
        "api_error" => {
            let rc = obj.get("returncode")?.as_i64()?;
            let stdout = obj.get("stdout")?.as_str()?;
            let stderr = obj.get("stderr")?.as_str()?;
            let max_bytes = obj.get("max_bytes")?.as_u64()?;
            if rc == 0 && stderr.is_empty() && (stdout.len() as u64) <= max_bytes {
                return Some(json!({"action": "accept", "error": Value::Null}));
            }
            if rc == 65 && stderr.is_empty() && API_ERRORS.contains(&stdout) {
                return Some(json!({"action": "raise_api_error", "error": stdout}));
            }
            Some(json!({"action": "fallback", "error": Value::Null}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "behavior_trace_policy_tests.rs"]
mod tests;
