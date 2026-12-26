//! owner: validated publication receipt matching; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_agent_pending_publication_policy_native;
//! verification: focused publication status tests and rustfmt.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn project(payload: &Value) -> Option<Value> {
    let items = payload.get("items")?.as_array()?;
    let declared = payload.get("declared")?.as_array()?;
    let limit = items.len() + declared.len();
    if payload.as_object()?.len() != 2 || limit > 512 {
        return None;
    }
    let id = |v: &Value| v.as_u64().filter(|n| *n < limit as u64);
    let mut seen = HashSet::new();
    let mut owed = Vec::new();
    for item in items {
        let pair = item.as_array()?;
        if pair.len() != 2 {
            return None;
        }
        let key = id(&pair[0])?;
        seen.insert(key);
        if pair[1].as_bool()? {
            owed.push(key);
        }
    }
    for entry in declared {
        let key = id(entry)?;
        if seen.insert(key) {
            owed.push(key);
        }
    }
    Some(json!({"owed": owed}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_missing_declarations_are_deduplicated() {
        let data = json!({"items":[[0,true],[1,false],[0,true]],"declared":[1,2,2]});
        assert_eq!(project(&data), Some(json!({"owed":[0,0,2]})));
        assert_eq!(project(&json!({"items":[[0,1]],"declared":[]})), None);
    }
}
