//! Owner: next-batch selection over selectors and already verified coverage.
//! Allowed: serde_json, std collections and NextVerifyAdvicePolicy. Forbidden: reading or admitting evidence.
//! Callers/tests: reconcile_verify_batches and test_native_verification_owners_and_batches.
//! Verification: original order, fixed runner limit and exclusion of covered selectors.
#[path = "active_verify_pending.rs"]
pub(super) mod pending;
use serde_json::Value;
use std::collections::HashSet;

pub(crate) fn plan(payload: &Value) -> Option<Value> {
    let selectors = payload.get("selectors")?.as_array()?;
    let covered = payload.get("covered")?.as_array()?;
    if selectors.len() > 8192 || covered.len() > selectors.len() {
        return None;
    }
    let covered = covered
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let selectors = selectors
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    pending::plan(payload, &selectors, |selector| covered.contains(selector))
}
