//! Owner: worker check provenance classification.
//! Allowed: serde_json. Forbidden: receipts, gate authority, execution and writes.
//! Callers/tests: guarded completion dispatch, workflow_dispatch_verification, stub tests.
//! Verification: classification uses only provenance and command.

use serde_json::{json, Value};

pub(crate) fn classify(payload: &Value) -> Option<Value> {
    let checks = payload.get("checks")?.as_array()?;
    if checks.is_empty() {
        return None;
    }
    let process_only = checks.iter().all(|row| {
        row.get("provenance").and_then(Value::as_str) == Some("process_completion")
            && row.get("cmd").and_then(Value::as_str) == Some("worker process exit")
    });
    Some(
        json!({"classification": if process_only { "process_completion" } else { "caller_report" }}),
    )
}
