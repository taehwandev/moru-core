//! owner: active device selection; allowed imports: std and serde_json; forbidden imports: filesystem, process, network; callers/tests: completion_process and test_live_device_policy_native; verification: live device tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    let mut indices = Vec::new();
    for (index, stopped) in payload.get("stopped")?.as_array()?.iter().enumerate() {
        if !stopped.as_bool()? {
            indices.push(index);
        }
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retains_order_and_rejects_numeric_flags() {
        assert_eq!(
            select(&json!({"stopped": [false, true, false]})),
            Some(json!({"indices": [0, 2]}))
        );
        assert!(select(&json!({"stopped": [false, 1]})).is_none());
    }
}
