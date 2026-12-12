//! Owner: rechecking the candidate against accepted and observed loop identities.
//! Allowed: serde_json, the existing identity comparator and frozen verdict.
//! Forbidden: filesystem access, execution, state writes and lifecycle authority.
//! Callers/tests: loop resolve and test_agent_loop_state.
//! Verification: preserve scope-error precedence and exact observed identity.
use super::{loop_input_verification, loop_verdict::LoopVerdict};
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
    if !passed || matched.get("status")?.as_str()? != "ok" {
        return Some(json!({"status":"changed"}));
    }

    // Original callers request only the recheck. Never evaluate a criterion
    // until both the input identity and the regression check have passed.
    if payload.as_object()?.len() == 4 {
        return Some(scope);
    }
    let criterion = payload.get("criterion")?;
    if payload.as_object()?.len() != 5
        || criterion.as_object()?.len() != 6
        || !criterion.get("timely")?.as_bool()?
        || criterion.get("regression")?.as_bool()? != passed
        || criterion.get("value").is_none()
        || criterion.get("baseline").is_none()
    {
        return None;
    }
    let verdict = LoopVerdict::decide(criterion)?;
    Some(json!({"status":"ok", "verdict": verdict}))
}

#[cfg(test)]
#[path = "loop_candidate_acceptance_tests.rs"]
mod tests;
