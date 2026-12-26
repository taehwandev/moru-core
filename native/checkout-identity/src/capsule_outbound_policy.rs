//! owner: CapsuleOutboundPolicy; allowed imports: serde_json and std collections;
//! forbidden imports: filesystem, process, environment, clocks, or capsule/artifact writers;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_continuation_outbound.py, capsule_outbound_policy_tests.rs, tests/test_agent_execution_capsule_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Value};
use std::collections::BTreeSet;

const CONTINUATION_STORAGE_CLASS: &str = "project_local_never_sync";
const OUTBOUND_BOUNDARIES: &[&str] = &[
    "artifact",
    "diagnostic",
    "execution_capsule",
    "export",
    "global_lesson",
    "ipc",
    "publish",
    "sync",
    "telemetry",
];
const MAX_JSON_DEPTH: usize = 64;

pub(super) struct CapsuleOutboundPolicy;

impl CapsuleOutboundPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let boundary = obj.get("boundary")?.as_str()?;
        match obj.get("mode")?.as_str()? {
            "evaluate_strings" => {
                let strings = obj
                    .get("strings")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                Some(evaluate_strings(boundary, &strings))
            }
            "inspect_json" => {
                let value = obj.get("value")?;
                Some(inspect_json_value(boundary, value))
            }
            _ => None,
        }
    }
}

fn is_known_boundary(boundary: &str) -> bool {
    OUTBOUND_BOUNDARIES.contains(&boundary)
}

fn is_lower_hex32(bytes: &[u8]) -> bool {
    bytes.len() == 32 && bytes.iter().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn contains_continuation_packet_path(text: &str) -> bool {
    let normalized = text.replace('\\', "/");
    let bytes = normalized.as_bytes();
    let prefix = b".moru/runs/";
    let suffix = b"/continuation.json";
    let mut offset = 0usize;
    while offset + prefix.len() + 32 + suffix.len() <= bytes.len() {
        let Some(pos) = normalized[offset..].find(".moru/runs/") else {
            break;
        };
        let idx = offset + pos;
        let left_ok = idx == 0 || bytes[idx - 1] == b'/';
        let id_start = idx + prefix.len();
        let id_end = id_start + 32;
        let suf_end = id_end + suffix.len();
        if left_ok
            && suf_end <= bytes.len()
            && is_lower_hex32(&bytes[id_start..id_end])
            && &bytes[id_end..suf_end] == suffix
            && (suf_end == bytes.len() || matches!(bytes[suf_end], b'?' | b'#'))
        {
            return true;
        }
        offset = idx + 1;
    }
    false
}

fn inspect_str(candidate: &str, failures: &mut BTreeSet<&'static str>) {
    if candidate == CONTINUATION_STORAGE_CLASS {
        failures.insert("continuation_schema_marker");
    }
    if contains_continuation_packet_path(candidate) {
        failures.insert("continuation_packet_path");
    }
}

fn walk_json(value: &Value, depth: usize, failures: &mut BTreeSet<&'static str>) -> bool {
    if depth > MAX_JSON_DEPTH {
        return false;
    }
    match value {
        Value::String(s) => inspect_str(s, failures),
        Value::Array(items) => {
            for item in items {
                if !walk_json(item, depth + 1, failures) {
                    return false;
                }
            }
        }
        Value::Object(map) => {
            for (k, v) in map {
                inspect_str(k, failures);
                if !walk_json(v, depth + 1, failures) {
                    return false;
                }
            }
        }
        _ => {}
    }
    true
}

fn format_verdict(boundary: &str, failures: BTreeSet<&'static str>) -> Value {
    if !is_known_boundary(boundary) {
        return json!({
            "allowed": false,
            "error_kind": "unknown_boundary",
            "failures": [],
            "message": "unknown continuation outbound boundary",
        });
    }
    if failures.is_empty() {
        return json!({
            "allowed": true,
            "error_kind": "ok",
            "failures": [],
            "message": Value::Null,
        });
    }
    let list: Vec<&str> = failures.into_iter().collect();
    let rules = list.join(",");
    json!({
        "allowed": false,
        "error_kind": "denied",
        "failures": list,
        "message": format!("continuation outbound denied at {boundary}: {rules}"),
    })
}

fn evaluate_strings(boundary: &str, strings: &[&str]) -> Value {
    if !is_known_boundary(boundary) {
        return format_verdict(boundary, BTreeSet::new());
    }
    let mut failures = BTreeSet::new();
    for item in strings {
        inspect_str(item, &mut failures);
    }
    format_verdict(boundary, failures)
}

fn inspect_json_value(boundary: &str, value: &Value) -> Value {
    if !is_known_boundary(boundary) {
        return format_verdict(boundary, BTreeSet::new());
    }
    let mut failures = BTreeSet::new();
    if !walk_json(value, 0, &mut failures) {
        return json!({
            "allowed": false,
            "error_kind": "denied",
            "failures": ["max_depth_exceeded"],
            "message": format!("continuation outbound denied at {boundary}: max_depth_exceeded"),
        });
    }
    format_verdict(boundary, failures)
}

#[cfg(test)]
#[path = "capsule_outbound_policy_tests.rs"]
mod tests;
