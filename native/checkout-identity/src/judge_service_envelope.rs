//! owner: judge success response envelopes; allowed imports: serde_json;
//! forbidden imports: network, environment, filesystem, subprocesses;
//! callers/tests: judge_service.py, test_judge_service_policy_native.py;
//! verification: rustfmt and offline judge service tests.
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let field = match payload.get("kind")?.as_str()? {
        "derive" => "items",
        "judge" => "results",
        "state_ack" => "ok",
        "state_read" => "value",
        _ => return None,
    };
    Some(json!({"status": 200, "field": field}))
}
