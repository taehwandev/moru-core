//! owner: visible Lab worker wait actions; allowed imports: serde_json;
//! forbidden imports: subprocesses, clock, filesystem;
//! callers/tests: agent_lab_worker.py, test_agent_lab_worker_policy_native.py;
//! verification: rustfmt and focused Lab worker tests.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let state = payload.get("state")?.as_str()?;
    let reply = payload.get("has_reply")?.as_bool()?;
    let question = payload.get("has_question")?.as_bool()?;
    let repeated = payload.get("repeated")?.as_bool()?;
    let action = match state {
        "idle" if reply => "read",
        "waiting" if question && !repeated => "notify",
        "idle" | "waiting" => "poll",
        _ => return None,
    };
    Some(json!({"action": action}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stale_reply_cannot_end_a_question() {
        let mut row =
            json!({"state":"waiting","has_reply":true,"has_question":true,"repeated":false});
        assert_eq!(select(&row), Some(json!({"action":"notify"})));
        row["repeated"] = json!(true);
        assert_eq!(select(&row), Some(json!({"action":"poll"})));
        row["state"] = json!("idle");
        assert_eq!(select(&row), Some(json!({"action":"read"})));
        row["has_reply"] = json!(1);
        assert!(select(&row).is_none());
    }
}
