//! Owner: equality verdict for two completed loop input captures.
//! Allowed: serde_json and the existing loop identity comparator.
//! Forbidden: file access, writes, execution and authorization.
//! Callers/tests: LoopInputs.capture and assert_current, loop_scan_consistency_tests.
//! Verification: exact scan equality, checkpoint scope, then matching observed inputs.
use super::loop_input_verification;
use serde_json::{json, Value};

pub(crate) fn compare(payload: &Value) -> Option<Value> {
    let result = loop_input_verification::verify(payload, true)?;
    let stable = result.get("status")?.as_str()? == "ok";
    match payload.as_object()?.len() {
        2 => Some(json!({"stable": stable})),
        fields @ (4 | 6) => {
            let restored = payload.get("restored")?.as_bool()?;
            let checkpoint = payload.get("checkpoint")?;
            if !stable {
                return Some(json!({"status":"unstable"}));
            }
            let mut pair = json!({"current":payload.get("current")?, "accepted":checkpoint});
            let scope = loop_input_verification::verify(&pair, restored)?;
            if fields == 4 || scope["status"] != "ok" {
                return Some(scope);
            }
            if restored {
                return None;
            }
            let observed_stable = payload.get("stable")?.as_bool()?;
            pair["accepted"] = payload.get("after")?.clone();
            let exact = loop_input_verification::verify(&pair, true)?;
            // A checkpoint-only "ok" cannot attest to the post-verification identity.
            let status = if observed_stable && exact["status"] == "ok" {
                "observed"
            } else {
                "changed"
            };
            Some(json!({"status":status}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "loop_scan_consistency_tests.rs"]
mod tests;
