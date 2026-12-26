//! owner: combined mailbox status; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment;
//! callers/tests: completion_process and test_agent_mailbox_policy_native;
//! verification: rustfmt and offline mailbox fixtures.
use serde_json::{json, Value};

pub(super) fn combine(payload: &Value) -> Option<Value> {
    let local = payload.get("local")?.as_array()?;
    let reference = payload.get("reference")?.as_array()?;
    if payload.as_object()?.len() != 2 || local.len() != 4 || reference.len() != 4 {
        return None;
    }
    let mut totals = [0u64; 4];
    for (i, (left, right)) in local.iter().zip(reference).enumerate() {
        totals[i] = left.as_u64()?.checked_add(right.as_u64()?)?;
    }
    Some(json!({"totals": totals}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_columns_and_declines_overflow_or_boolean() {
        let mut p = json!({"local":[1,2,3,4],"reference":[4,0,1,2]});
        assert_eq!(combine(&p), Some(json!({"totals":[5,2,4,6]})));
        p["local"][0] = json!(u64::MAX);
        assert!(combine(&p).is_none());
        p["local"][0] = json!(true);
        assert!(combine(&p).is_none());
    }
}
