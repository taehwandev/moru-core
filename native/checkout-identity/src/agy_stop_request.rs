//! owner: AGY Stop request flags; allowed imports: serde_json;
//! forbidden imports: files, environment, subprocesses;
//! callers/tests: agy_hook_adapter.py, test_agy_hook_adapter.py;
//! verification: rustfmt and focused AGY tests.

use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 2 {
        return None;
    }
    let repeated = payload.get("repeated")?.as_bool()?;
    let continued = payload.get("continued")?.as_bool()?;
    Some(json!({"hook_event_name": "Stop", "stop_hook_active": repeated || continued}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn either_signal_activates_stop() {
        for repeated in [false, true] {
            for continued in [false, true] {
                let request = json!({"repeated": repeated, "continued": continued});
                assert_eq!(
                    project(&request).unwrap()["stop_hook_active"],
                    repeated || continued
                );
            }
        }
        assert!(project(&json!({"repeated":true,"continued":1})).is_none());
    }
}
