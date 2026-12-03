//! Owner: repair unittest selector eligibility. Allowed: serde_json.
//! Forbidden: creating commands, starting processes, filesystem access or grants.
//! Callers/tests: verification_command and test_loop_scan_repair_native_callers.
//! Verification: exact ASCII allowlist, including the existing dot grammar.
use serde_json::{json, Value};

pub(crate) fn validate(payload: &Value) -> Option<Value> {
    if payload.get("kind")?.as_str()? != "unittest" {
        return None;
    }
    let selector = payload.get("selector")?.as_str()?;
    let mut bytes = selector.bytes();
    let valid = selector.len() <= 201
        && bytes
            .next()
            .is_some_and(|byte| byte == b'_' || byte.is_ascii_alphabetic())
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.'));
    Some(json!({"valid": valid}))
}
