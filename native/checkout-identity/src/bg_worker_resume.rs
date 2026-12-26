//! owner: admitted background follow-up transition; allowed imports: serde_json;
//! forbidden imports: clock, filesystem, subprocesses;
//! callers/tests: support/bg_worker.py, test_bg_worker_policy_native.py;
//! verification: rustfmt and focused background worker tests.

use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    let turn = payload.get("turn")?.as_i64()?.checked_add(1)?;
    Some(json!({
        "state": "starting", "turn": turn, "pid": null,
        "lastStep": "Resuming", "finishedAt": null, "drop_reply": true
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reset_completed_turn_and_decline_invalid_counts() {
        let plan = project(&json!({"turn": 2})).unwrap();
        assert_eq!(plan["turn"], 3);
        assert_eq!(plan["drop_reply"], true);
        assert!(plan["pid"].is_null() && plan["finishedAt"].is_null());
        for turn in [json!(true), json!(i64::MAX), json!("2")] {
            assert!(project(&json!({"turn":turn})).is_none());
        }
    }
}
