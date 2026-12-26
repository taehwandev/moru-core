//! owner: review packet adjacent line index packing; allowed imports: serde_json;
//! forbidden imports: Git, filesystem, provider calls;
//! callers/tests: agent_review_packet_assembly.py, test_agent_review_packet_policy_native.py;
//! verification: rustfmt and review packet tests.

use serde_json::{json, Value};

pub(super) fn pack(payload: &Value) -> Option<Value> {
    let groups = payload.get("groups")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=512).contains(&groups.len()) {
        return None;
    }
    let mut budget = 65536usize;
    let mut packed = Vec::new();
    for group in groups {
        let slots = group.as_array()?;
        budget = budget.checked_sub(slots.len())?;
        let mut out = Vec::new();
        let mut start = 0;
        while start < slots.len() {
            let slot = u32::try_from(slots[start].as_u64()?).ok()?;
            let mut end = start + 1;
            while end < slots.len() && slots[end] == slots[start] {
                end += 1;
            }
            if end - start >= 3 {
                out.push(json!([slot, end - start]));
            } else {
                out.extend_from_slice(&slots[start..end]);
            }
            start = end;
        }
        packed.push(out);
    }
    Some(json!({"groups": packed}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn never_join_across_diffs() {
        let rows = json!({"groups":[[0,0],[0,0,0,1],[]]});
        assert_eq!(pack(&rows), Some(json!({"groups":[[0,0],[[0,3],1],[]]})));
        assert!(pack(&json!({"groups":[[false]]})).is_none());
    }
}
