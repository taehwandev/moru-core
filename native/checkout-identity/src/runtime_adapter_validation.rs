//! Owner: read-only runtime adapter diagnostics. Allowed: serde_json.
//! Forbidden: provider execution, capability grants, state and receipt writes.
//! Callers/tests: agent_os_api; test_workflow_metadata_native_callers.
//! Verification: ordered field diagnostics and Python fallback.
use serde_json::{json, Map, Value};

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "runtime-adapter-validate" => {
            Some(json!({"failures": failures(payload.get("contract")?.as_object()?)?}))
        }
        "runtime-adapter-catalog-validate" => catalog(payload),
        _ => None,
    }
}

fn catalog(payload: &Value) -> Option<Value> {
    let adapters = payload.get("catalog")?.as_array()?;
    let supported = payload.get("supported_runtimes")?.as_array()?;
    let mut diagnostics = Vec::new();
    for runtime in supported {
        let name = runtime.as_str()?;
        if !adapters
            .iter()
            .any(|adapter| adapter.get("runtime") == Some(runtime))
        {
            diagnostics.push(format!("runtime adapter missing: {name}"));
        }
    }
    for adapter in adapters {
        diagnostics.extend(
            failures(adapter.as_object()?)?
                .into_iter()
                .map(str::to_owned),
        );
        let status = nullable_text(adapter.get("integration_status")?)?;
        if !matches!(status, Some("bridge-contract" | "connected")) {
            let runtime = nullable_text(adapter.get("runtime")?)?.unwrap_or("None");
            diagnostics.push(format!("runtime adapter status is unsupported: {runtime}"));
        }
    }
    Some(json!({"failures": diagnostics}))
}

fn nullable_text(value: &Value) -> Option<Option<&str>> {
    if value.is_null() {
        return Some(None);
    }
    value.as_str().map(Some)
}

fn failures(contract: &Map<String, Value>) -> Option<Vec<&'static str>> {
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
    Some(failures)
}
