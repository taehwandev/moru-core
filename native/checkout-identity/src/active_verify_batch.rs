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
    pending::plan(payload, selectors.iter().map(Value::as_str), |selector| {
        covered.contains(selector)
    })
}

#[cfg(test)]
mod tests {
    use serde_json::{json, Value};

    #[test]
    fn late_invalid_selectors_decline_even_after_a_full_batch() {
        let mut input = json!({"selectors":vec!["a"; 65], "covered":[]});
        let result = super::plan(&input).unwrap();
        assert_eq!(result["next"], json!(vec!["a"; 64]));
        assert_eq!(result["remaining"], json!(["a"]));
        input["selectors"][64] = Value::Null;
        assert!(super::plan(&input).is_none());
    }
}
