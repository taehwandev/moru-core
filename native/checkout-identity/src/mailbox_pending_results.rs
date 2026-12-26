//! owner: targeted pending HQ result selection; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_agent_mailbox_phase2_native;
//! verification: focused delivery tests and rustfmt.

use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=4096).contains(&rows.len()) {
        return None;
    }
    let mut pending = BTreeSet::new();
    for row in rows {
        let [key, delivered, acked] = row.as_array()?.as_slice() else {
            return None;
        };
        let id = key.as_u64()?;
        let delivered = delivered.as_bool()?;
        let acked = acked.as_bool()?;
        if id >= rows.len() as u64 {
            return None;
        }
        if !delivered && !acked {
            pending.insert(id);
        }
    }
    Some(json!({"pending": pending}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filters_before_deduplication() {
        let rows = json!([
            [1, true, false],
            [1, false, false],
            [2, false, true],
            [0, false, false],
            [0, false, false]
        ]);
        assert_eq!(
            select(&json!({"rows":rows})),
            Some(json!({"pending":[0,1]}))
        );
        assert_eq!(select(&json!({"rows":[[0,false,false],[1,true,0]]})), None);
    }
}
