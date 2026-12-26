//! owner: local context memory query multiplicity; allowed imports: serde_json;
//! forbidden imports: environment, filesystem and process execution;
//! callers/tests: agent_context_bundle, test_agent_context_bundle_policy_native;
//! verification: focused context bundle tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let ids = fields.get("ids")?.as_array()?;
    if fields.len() != 1 || !(2..=4096).contains(&ids.len()) {
        return None;
    }
    // IDs are dense and assigned in first-seen order. Reject gaps.
    let mut weights: Vec<usize> = Vec::new();
    for id in ids {
        let index = usize::try_from(id.as_u64()?).ok()?;
        if index == weights.len() {
            weights.push(1);
        } else {
            *weights.get_mut(index)? += 1;
        }
    }
    Some(json!({"weights": weights}))
}
