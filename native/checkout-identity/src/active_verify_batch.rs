//! Owner: next-batch selection over selectors and already verified coverage.
//! Allowed: serde_json and std collections. Forbidden: reading or admitting evidence.
//! Callers/tests: reconcile_verify_batches and test_native_verification_owners_and_batches.
//! Verification: original order, fixed runner limit and exclusion of covered selectors.
use serde_json::{json, Value};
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
    let mut pending = Vec::new();
    for selector in selectors {
        let selector = selector.as_str()?;
        if !covered.contains(selector) {
            pending.push(selector);
        }
    }
    let (next, remaining) = pending.split_at(pending.len().min(64));
    Some(json!({"next": next, "remaining": remaining}))
}
