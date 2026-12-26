//! owner: persisted loop attempt accounting; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process, environment and verifier execution;
//! callers/tests: completion_process and test_agent_loop_contract;
//! verification: focused loop contract tests and rustfmt.

use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn project(payload: &Value) -> Option<Value> {
    let attempts = payload.get("attempts")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=1000).contains(&attempts.len()) {
        return None;
    }
    let mut ids = HashSet::new();
    let mut calls = 0u64;
    for attempt in attempts {
        let [id, count] = attempt.as_array()?.as_slice() else {
            return None;
        };
        let id = id.as_str()?;
        let count = count.as_u64()?;
        if id.chars().count() != 32 || !(1..=10000).contains(&count) {
            return None;
        }
        ids.insert(id);
        calls += count;
    }
    Some(json!({"iterations": attempts.len(), "calls": calls, "distinct": ids.len()}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_calls_even_for_duplicate_ids() {
        let id = "a".repeat(32);
        assert_eq!(
            project(&json!({"attempts":[[id,2],[id,3]]})),
            Some(json!({"iterations":2,"calls":5,"distinct":1}))
        );
        assert_eq!(project(&json!({"attempts":[[id,true]]})), None);
        assert_eq!(project(&json!({"attempts":[[id,0]]})), None);
    }
}
