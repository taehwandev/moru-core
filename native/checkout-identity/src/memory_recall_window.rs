//! owner: ranked recall prefix admission; allowed imports: serde_json;
//! forbidden imports: filesystem, network, environment, subprocesses;
//! callers/tests: agent_project_memory.py, test_agent_project_memory_policy_native.py;
//! verification: rustfmt and project memory tests.
use serde_json::{json, Value};

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let start = usize::try_from(payload.get("start")?.as_u64()?).ok()?;
    let costs = payload.get("costs")?.as_array()?;
    let widths = payload.get("widths")?.as_array()?;
    let budget = payload.get("budget")?.as_u64()?;
    if start > costs.len() || costs.len() != widths.len() {
        return None;
    }
    let mut used = 0u64;
    for (index, (cost, width)) in costs.iter().zip(widths).enumerate() {
        let cost = cost.as_u64()?;
        if cost != width.as_u64()? {
            return Some(json!({"prefix": null}));
        }
        if index < start {
            used = used.checked_add(cost)?;
        }
    }
    Some(json!({"prefix": (used <= budget).then_some(start)}))
}
