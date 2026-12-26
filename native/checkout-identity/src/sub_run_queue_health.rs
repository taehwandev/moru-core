//! owner: sub-run dispatcher health; allowed imports: serde_json;
//! forbidden imports: filesystem, clock, environment, subprocesses;
//! callers/tests: agent_sub_run.py, test_agent_sub_run_policy_native.py;
//! verification: rustfmt and focused queue tests.

use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    let age = payload.get("request_age")?.as_f64()?;
    let limit = payload.get("limit")?.as_f64()?;
    if payload.as_object()?.len() != 3 || age < 0.0 || limit <= 0.0 {
        return None;
    }
    let elapsed = match payload.get("heartbeat_age")? {
        Value::Null => age,
        value => value.as_f64()?,
    };
    if elapsed >= limit {
        Some(
            json!({"state":"stalled", "reason":"dispatcher_unresponsive",
            "detail":"The dispatcher heartbeat has stopped updating."}),
        )
    } else {
        Some(json!({"state":"queued", "waitingSeconds":age as u64,
            "detail":"배정기가 앞 작업을 처리 중이에요"}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn heartbeat_overrides_request_age() {
        let mut row = json!({"request_age":180.9,"heartbeat_age":null,"limit":180});
        assert_eq!(classify(&row).unwrap()["state"], "stalled");
        row["heartbeat_age"] = json!(179.99);
        assert_eq!(classify(&row).unwrap()["waitingSeconds"], 180);
        row["heartbeat_age"] = json!(180);
        assert_eq!(classify(&row).unwrap()["state"], "stalled");
        row["heartbeat_age"] = json!(false);
        assert!(classify(&row).is_none());
    }
}
