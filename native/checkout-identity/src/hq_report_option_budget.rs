//! owner: HQ decision fallback option budget; allowed imports: serde_json;
//! forbidden imports: filesystem, environment and process execution;
//! callers/tests: agent_hq_report, test_agent_hq_report_policy_native;
//! verification: focused HQ report tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let cap = fields.get("cap")?.as_u64()?;
    let mut size = fields.get("base")?.as_u64()?;
    let mut keep = 0;
    for (index, item) in fields.get("sizes")?.as_array()?.iter().enumerate() {
        // The base includes the empty brackets. Only subsequent items add a comma.
        size = size.checked_add(item.as_u64()?)?;
        if index > 0 {
            size = size.checked_add(1)?;
        }
        if size <= cap {
            keep = index + 1;
        }
    }
    Some(json!({"keep": keep}))
}
