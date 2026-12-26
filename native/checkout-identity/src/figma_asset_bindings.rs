//! owner: Figma export bindings; allowed imports: serde_json, std::collections;
//! forbidden imports: filesystem, environment, network, processes;
//! callers/tests: figma_cli.py, test_figma_handoff_policy_native.py;
//! verification: rustfmt and offline Figma handoff tests.
use serde_json::{json, Value};
use std::collections::HashMap;

pub(super) fn project(payload: &Value) -> Option<Value> {
    let exports = payload.get("exports")?.as_array()?;
    let candidates = payload.get("candidates")?.as_array()?;
    if exports.len() + candidates.len() > 16384 {
        return None;
    }
    let mut positions = HashMap::new();
    for (index, id) in exports.iter().enumerate() {
        if positions.insert(id.as_u64()?, index).is_some() {
            return None;
        }
    }
    let mut bindings = Vec::new();
    for (index, id) in candidates.iter().enumerate() {
        if let Some(&position) = positions.get(&id.as_u64()?) {
            bindings.push([index, position]);
        }
    }
    Some(json!({"bindings": bindings}))
}
