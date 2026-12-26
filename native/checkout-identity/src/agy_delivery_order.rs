//! owner: AGY multi-workspace required-doc delivery order; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocesses, session lookup, marker writes;
//! callers/tests: agy_required_docs_hook.py, test_agy_required_docs_hook.py;
//! verification: rustfmt and focused AGY delivery tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let states = payload.get("states")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=8).contains(&states.len()) {
        return None;
    }
    let mut indices = Vec::new();
    for (index, state) in states.iter().enumerate() {
        match state.as_str()? {
            "absent" => continue,
            "resolve" | "bound" => indices.push(index),
            _ => return None,
        }
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retains_unresolved_and_repeated_slots() {
        let input = json!({"states":["resolve","absent","bound","resolve"]});
        assert_eq!(plan(&input), Some(json!({"indices":[0,2,3]})));
        assert!(plan(&json!({"states":["bound","unknown"]})).is_none());
    }
}
