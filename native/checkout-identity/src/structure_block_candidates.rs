//! owner: structural block baseline eligibility; allowed imports: serde_json;
//! forbidden imports: filesystem, Git, subprocesses;
//! callers/tests: agent_review_structure.py, test_agent_structure_check_policy_native.py;
//! verification: rustfmt and focused structure tests.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=2048).contains(&rows.len()) {
        return None;
    }
    let mut indices = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        if row.is_null() {
            continue;
        }
        let [initial, added] = row.as_array()?.as_slice() else {
            return None;
        };
        let (initial, added) = (initial.as_bool()?, added.as_bool()?);
        if !initial && !added {
            indices.push(index);
        }
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_existing_noninitial_sources_in_input_order() {
        let mut batch =
            json!({"rows":[[false,false],null,[true,false],[false,true],[false,false]]});
        assert_eq!(select(&batch), Some(json!({"indices":[0,4]})));
        batch["rows"][2][1] = json!(0);
        assert!(select(&batch).is_none());
    }
}
