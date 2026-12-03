//! Owner: rechecking the candidate against accepted and observed loop identities.
//! Allowed: serde_json and the existing identity comparator.
//! Forbidden: filesystem access, execution, state writes and lifecycle authority.
//! Callers/tests: loop resolve and test_agent_loop_state.
//! Verification: preserve scope-error precedence and exact observed identity.
use super::loop_input_verification;
use serde_json::{json, Value};

pub(crate) fn verify(payload: &Value) -> Option<Value> {
    let scope = loop_input_verification::verify(payload, false)?;
    if scope.get("status")?.as_str()? != "ok" {
        return Some(scope);
    }
    let passed = payload.get("passed")?.as_bool()?;
    let matched = loop_input_verification::verify(
        &json!({"current": payload.get("current")?, "accepted": payload.get("candidate")?}),
        true,
    )?;
    let status = if passed && matched.get("status")?.as_str()? == "ok" {
        "ok"
    } else {
        "changed"
    };
    Some(json!({"status": status}))
}
