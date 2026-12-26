//! owner: owned evidence selection; allowed imports: serde_json;
//! forbidden imports: filesystem, process, clocks;
//! callers/tests: agent_runtime_session.py, test_agent_next_action_phase2_native.py;
//! verification: rustfmt and next action tests.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let count = payload.get("count")?.as_u64()?;
    let times = payload.get("mtimes")?;
    if count > 1024 || payload.as_object()?.len() != 2 {
        return None;
    }
    let mut selected = None;
    if times.is_null() {
        if count == 1 {
            selected = Some(0);
        }
    } else {
        let times = times.as_array()?;
        if times.len() != count as usize {
            return None;
        }
        let mut best = f64::NEG_INFINITY;
        for (index, value) in times.iter().enumerate() {
            let stamp = if value.is_null() {
                f64::NEG_INFINITY
            } else {
                value.as_f64()?
            };
            if selected.is_none() || stamp > best {
                selected = Some(index);
                best = stamp;
            }
        }
    }
    Some(json!({"index": selected}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ambiguity_and_first_maximum() {
        assert_eq!(
            select(&json!({"count":2,"mtimes":null})),
            Some(json!({"index":null}))
        );
        assert_eq!(
            select(&json!({"count":3,"mtimes":[null,-1,-1]})),
            Some(json!({"index":1}))
        );
        assert!(select(&json!({"count":2,"mtimes":[0]})).is_none());
    }
}
