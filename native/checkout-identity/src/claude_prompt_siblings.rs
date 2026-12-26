//! owner: Claude sibling claim index for primary receipt filtering;
//! allowed imports: serde_json; forbidden imports: filesystem, environment, receipt writes;
//! callers/tests: agent_mailbox_hook, test_claude_prompt_hook_policy_native;
//! verification: focused prompt hook tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn index(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let ids = fields.get("ids")?.as_array()?;
    if fields.len() != 1 || !(1..=4096).contains(&ids.len()) {
        return None;
    }
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for (position, id) in ids.iter().enumerate() {
        let slot = usize::try_from(id.as_u64()?).ok()?;
        // Slots must be dense in order of first occurrence.
        if slot == groups.len() {
            groups.push(Vec::new());
        }
        groups.get_mut(slot)?.push(position);
    }
    Some(json!({"groups": groups}))
}
