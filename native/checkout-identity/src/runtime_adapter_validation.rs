//! Owner: read-only runtime adapter diagnostics. Allowed: serde_json.
//! Forbidden: provider execution, capability grants, state and receipt writes.
//! Callers/tests: agent_os_api; test_workflow_metadata_native_callers.
//! Verification: ordered field diagnostics and Python fallback.
use serde_json::{json, Value};

pub(crate) fn validate(payload: &Value) -> Option<Value> {
    let contract = payload.get("contract")?.as_object()?;
    let mut failures = Vec::new();
    let version = contract.get("contract_version")?;
    if version.as_f64() != Some(1.0) && version.as_bool() != Some(true) {
        failures.push("runtime adapter contract version is unsupported");
    }
    let valid_name = contract
        .get("runtime")
        .and_then(Value::as_str)
        .is_some_and(|name| {
            let mut bytes = name.bytes();
            name.len() <= 32
                && bytes.next().is_some_and(|byte| byte.is_ascii_lowercase())
                && bytes.all(|byte| {
                    byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"_.-".contains(&byte)
                })
        });
    if !valid_name {
        failures.push("runtime adapter name is malformed");
    }
    match contract.get("capabilities").and_then(Value::as_array) {
        Some(values) if !values.is_empty() => {
            if values.iter().any(|value| !value.is_boolean()) {
                failures.push("runtime adapter capabilities must be boolean");
            }
        }
        _ => failures.push("runtime adapter capabilities are missing"),
    }
    if !contract
        .get("enforcement")
        .and_then(Value::as_str)
        .is_some_and(|text| !text.is_empty())
    {
        failures.push("runtime adapter enforcement is missing");
    }
    Some(json!({"failures": failures}))
}
