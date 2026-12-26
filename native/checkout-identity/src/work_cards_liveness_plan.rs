//! owner: work-card liveness candidate selection; allowed imports: serde_json;
//! forbidden imports: filesystem, SQLite, subprocesses;
//! callers/tests: agent_work_cards.py, test_agent_work_cards_policy_native.py;
//! verification: rustfmt and focused work-card tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let current = payload.get("current_work_id")?.as_str()?;
    let ids = payload.get("work_ids")?.as_array()?;
    let limit = usize::try_from(payload.get("limit")?.as_u64()?).ok()?;
    let mut indices = Vec::new();
    let mut unchecked = 0usize;
    for (index, id) in ids.iter().enumerate() {
        if id.as_str()? == current {
            continue;
        }
        if indices.len() < limit {
            indices.push(index);
        } else {
            unchecked += 1;
        }
    }
    Some(json!({"indices": indices, "unchecked": unchecked}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn excludes_current_before_limiting_and_checks_tail_types() {
        let mut input = json!({"current_work_id":"a","work_ids":["a","b","a","c","d"],"limit":2});
        assert_eq!(plan(&input), Some(json!({"indices":[1,3],"unchecked":1})));
        input["work_ids"][4] = Value::Null;
        assert_eq!(plan(&input), None);
    }
}
