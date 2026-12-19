//! owner: verification hook unittest receipt validation, bounds enforcement, and execution verdict assembly.
//! allowed imports: serde_json and read-only filesystem/IO helpers and libc open flags.
//! forbidden imports: process execution, lifecycle writes, git mutations, and authority grants.
//! callers/tests: agent_verification_hook, test_agent_verification_hook, test_verification_admission_native_callers.
//! verification: symlink rejection, 256KiB cap, ID/selector bounds, and execution verdict serialization.

use serde_json::{json, Map, Value};
use std::{collections::HashSet, fs, io::Read, path::Path};

const MAX_RECEIPT_BYTES: usize = 262_144;
const MAX_IDS: usize = 1024;
const MAX_ID_BYTES: usize = 512;
const MAX_TOTAL_ID_BYTES: usize = 65_536;
const MAX_SELECTORS: usize = 64;

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "receipt_read" => receipt_read(obj),
        "evaluate_execution" => evaluate_execution(obj),
        _ => None,
    }
}

fn receipt_read(obj: &Map<String, Value>) -> Option<Value> {
    let receipt_path = Path::new(obj.get("receipt_path")?.as_str()?);
    let pattern = obj.get("pattern")?.as_str()?;
    let invalid = || Some(json!({"valid": false, "count": 0, "passed": false}));

    let Ok(meta) = fs::symlink_metadata(receipt_path) else {
        return invalid();
    };
    if !meta.is_file() || meta.len() > MAX_RECEIPT_BYTES as u64 {
        return invalid();
    }
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let Ok(file) = options.open(receipt_path) else {
        return invalid();
    };
    if !file.metadata().is_ok_and(|m| m.is_file()) {
        return invalid();
    }
    let mut raw = Vec::new();
    if file
        .take((MAX_RECEIPT_BYTES + 1) as u64)
        .read_to_end(&mut raw)
        .is_err()
        || raw.len() > MAX_RECEIPT_BYTES
    {
        return invalid();
    }
    let Ok(result) = serde_json::from_slice::<Value>(&raw) else {
        return invalid();
    };
    let Some(map) = result.as_object() else {
        return invalid();
    };
    let Some(count) = map.get("tests_run").and_then(Value::as_u64) else {
        return invalid();
    };
    let Some(passed) = map.get("successful").and_then(Value::as_bool) else {
        return invalid();
    };

    let mut observed = Map::new();
    for key in ["passed_ids", "failed_ids"] {
        observed.insert(key.into(), bounded_ids(map.get(key)));
    }
    observed.insert(
        "ids_complete".into(),
        Value::Bool(map.get("ids_complete") == Some(&Value::Bool(true))),
    );
    let allowed = allowed_selectors(pattern);
    for key in ["passed_selectors", "failed_selectors"] {
        observed.insert(key.into(), bounded_selectors(map.get(key), &allowed));
    }
    if let Some(passed_count) = map.get("passed_count").and_then(Value::as_u64) {
        if passed_count <= count {
            observed.insert("passed_count".into(), json!(passed_count));
        }
    }
    if let Some(skip_events) = map.get("skip_events").and_then(Value::as_u64) {
        observed.insert("skip_events".into(), json!(skip_events));
    }
    Some(json!({
        "valid": true,
        "count": count,
        "passed": passed,
        "observed": Value::Object(observed),
    }))
}

fn evaluate_execution(obj: &Map<String, Value>) -> Option<Value> {
    let binding = obj.get("binding")?.as_object()?;
    let code = obj.get("exit_code")?.as_i64()?;
    let count = obj.get("count")?.as_u64()?;
    let passed = obj.get("passed")?.as_bool()?;
    let stable = obj.get("stable")?.as_bool()?;
    let elapsed = obj.get("elapsed")?.as_f64()?;
    let observed = obj.get("observed")?.as_object()?;

    let success = code == 0 && passed && count > 0 && stable;
    let mut counts = String::new();
    for (label, key) in [("passed", "passed_count"), ("skip_events", "skip_events")] {
        if let Some(val) = observed.get(key).and_then(Value::as_u64) {
            counts.push_str(&format!("; {label}={val}"));
        }
    }
    let stable_py = if stable { "True" } else { "False" };
    let result = format!(
        "exit={code}; tests={count}{counts}; elapsed={elapsed:.3}s; inputs_unchanged={stable_py}"
    );

    let mut execution = binding.clone();
    execution.insert("exit_code".into(), json!(code));
    execution.insert("tests_run".into(), json!(count));
    execution.insert("successful".into(), json!(passed));
    execution.insert("inputs_unchanged".into(), json!(stable));
    for key in [
        "passed_ids",
        "failed_ids",
        "passed_selectors",
        "failed_selectors",
    ] {
        execution.insert(
            key.into(),
            observed.get(key).cloned().unwrap_or_else(|| json!([])),
        );
    }
    execution.insert(
        "ids_complete".into(),
        observed
            .get("ids_complete")
            .cloned()
            .unwrap_or_else(|| json!(false)),
    );
    for key in ["passed_count", "skip_events"] {
        if let Some(val) = observed.get(key) {
            execution.insert(key.into(), val.clone());
        }
    }
    let execution_json = serde_json::to_string(&Value::Object(execution)).ok()?;
    let failure_sig_input =
        format!("verify exit={code}; tests={count}; inputs_unchanged={stable_py}");
    let mut reply = json!({
        "success": success,
        "result": result,
        "execution_json": execution_json,
        "failure_signature_input": failure_sig_input,
    });
    if success && obj.get("include_fields") == Some(&Value::Bool(true)) {
        let skipped = observed.get("skip_events").map_or(Some(0), Value::as_u64)?;
        let passed_count = match observed.get("passed_count") {
            Some(value) => value.as_u64()?,
            None => count.checked_sub(skipped)?,
        };
        reply["fields"] = json!({
            "executed": count.to_string(), "passed": passed_count.to_string(),
            "failed": "0", "skipped": skipped.to_string(), "exit_code": code.to_string()
        });
    }
    Some(reply)
}

fn bounded_ids(value: Option<&Value>) -> Value {
    let Some(items) = value.and_then(Value::as_array) else {
        return json!([]);
    };
    if items.len() > MAX_IDS {
        return json!([]);
    }
    let mut total = 0usize;
    for item in items {
        let Some(text) = item.as_str() else {
            return json!([]);
        };
        if text.len() > MAX_ID_BYTES {
            return json!([]);
        }
        total += text.len();
        if total > MAX_TOTAL_ID_BYTES {
            return json!([]);
        }
    }
    Value::Array(items.clone())
}

fn allowed_selectors(pattern: &str) -> HashSet<String> {
    let Some(rest) = pattern.strip_prefix("@selectors:") else {
        return HashSet::new();
    };
    serde_json::from_str::<Vec<String>>(rest)
        .map(|items| items.into_iter().collect())
        .unwrap_or_default()
}

fn bounded_selectors(value: Option<&Value>, allowed: &HashSet<String>) -> Value {
    let Some(items) = value.and_then(Value::as_array) else {
        return json!([]);
    };
    if items.len() > MAX_SELECTORS {
        return json!([]);
    }
    if items
        .iter()
        .all(|item| item.as_str().is_some_and(|s| allowed.contains(s)))
    {
        Value::Array(items.clone())
    } else {
        json!([])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_bounded_receipt_and_formats_execution_verdict() {
        let path = std::env::temp_dir().join(format!("moru-vrec-{}.json", std::process::id()));
        fs::write(
            &path,
            r#"{"tests_run":2,"successful":true,"passed_ids":["t.Case.test_a"],"failed_ids":[],"ids_complete":true,"passed_selectors":["t.Case.test_a"],"failed_selectors":[],"passed_count":2,"skip_events":0}"#,
        )
        .unwrap();
        let read = evaluate(&json!({
            "mode": "receipt_read",
            "receipt_path": path.to_string_lossy(),
            "pattern": "@selectors:[\"t.Case.test_a\"]"
        }))
        .unwrap();
        let _ = fs::remove_file(&path);
        assert_eq!(read["valid"], true);
        assert_eq!(read["count"], 2);
        let verdict = evaluate(&json!({
            "mode": "evaluate_execution",
            "binding": {"schema_version": 1, "id": "abcd"},
            "exit_code": 0, "count": 2, "passed": true, "stable": true, "elapsed": 0.25,
            "observed": read["observed"]
        }))
        .unwrap();
        assert_eq!(verdict["success"], true);
        assert!(verdict["result"]
            .as_str()
            .unwrap()
            .contains("passed=2; skip_events=0; elapsed=0.250s; inputs_unchanged=True"));
    }
}
