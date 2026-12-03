//! owner: decoded workflow document surface-map envelope validation.
//! allowed imports: bounded JSON and in-memory schema values.
//! forbidden imports: file reads, Git, processes, network and workflow mutation.
//! callers/tests: workflow_doc_surfaces.py and workflow surface schema tests.
//! verification: object shape, version and Python numeric equality.
use serde_json::{json, Value};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 1 {
        return None;
    }
    let state = match input.get("payload")?.as_object() {
        None => "not_object",
        Some(payload) => match payload.get("schema_version") {
            Some(Value::Bool(true)) => "valid",
            Some(Value::Number(version)) if version.as_f64() == Some(1.0) => "valid",
            _ => "unsupported",
        },
    };
    Some(json!({"state": state}))
}
