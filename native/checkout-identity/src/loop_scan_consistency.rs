//! Owner: equality verdict for two completed loop input captures.
//! Allowed: serde_json and the existing loop identity comparator.
//! Forbidden: file access, writes, execution and authorization.
//! Callers/tests: LoopInputs.capture and test_loop_scan_repair_native_callers.
//! Verification: exact equality for canonical snapshots, compatibility decline otherwise.
use super::loop_input_verification;
use serde_json::{json, Value};

pub(crate) fn compare(payload: &Value) -> Option<Value> {
    let result = loop_input_verification::verify(payload, true)?;
    Some(json!({"stable": result.get("status")?.as_str()? == "ok"}))
}
