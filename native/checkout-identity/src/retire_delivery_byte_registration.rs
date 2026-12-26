//! owner: delivery checkout selection for byte-only Git registrations;
//! allowed imports: serde_json; forbidden imports: filesystem, Git, environment and process execution;
//! callers/tests: agent_retire_delivery, test_agent_retire_delivery_policy_native;
//! verification: focused offline retirement tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let rows = fields.get("matches")?.as_array()?;
    if fields.len() != 1 || !(1..=4096).contains(&rows.len()) {
        return None;
    }
    let mut selected = None;
    for (index, row) in rows.iter().enumerate() {
        let [branch, tip] = row.as_array()?.as_slice() else {
            return None;
        };
        let at_tip = tip.as_bool()?;
        if branch.as_bool()? {
            // A second registration is ambiguous even if only one HEAD matches.
            if selected.is_some() || !at_tip {
                return Some(json!({"index": null}));
            }
            selected = Some(index);
        }
    }
    Some(json!({"index": selected}))
}
