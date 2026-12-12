//! Owner: equality verdict for two completed loop input captures.
//! Allowed: serde_json and the existing loop identity comparator.
//! Forbidden: file access, writes, execution and authorization.
//! Callers/tests: LoopInputs.capture, LoopRun.begin/reserve and test_loop_scan_repair_native_callers.
//! Verification: exact scan equality precedes checkpoint scope or restoration checks.
use super::loop_input_verification;
use serde_json::{json, Value};

pub(crate) fn compare(payload: &Value) -> Option<Value> {
    let result = loop_input_verification::verify(payload, true)?;
    let stable = result.get("status")?.as_str()? == "ok";
    match payload.as_object()?.len() {
        2 => Some(json!({"stable": stable})),
        4 => {
            let restored = payload.get("restored")?.as_bool()?;
            let checkpoint = payload.get("checkpoint")?;
            if !stable {
                return Some(json!({"status":"unstable"}));
            }
            loop_input_verification::verify(
                &json!({"current":payload.get("current")?, "accepted":checkpoint}),
                restored,
            )
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "loop_scan_consistency_tests.rs"]
mod tests;
