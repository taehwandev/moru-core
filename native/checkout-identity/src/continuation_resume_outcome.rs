//! owner: Claude resume outcome policy; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_claude_continuation_hook_policy_native;
//! verification: focused continuation tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let result = payload.get("result")?.as_str()?;
    if payload.as_object()?.len() != 1 || result.len() > 128 || !result.is_ascii() {
        return None;
    }
    Some(match result {
        "ready" => json!({"action":"bind"}),
        "not_found" => json!({"action":"ignore"}),
        _ => json!({"action":"refuse","message":format!(
            "Moru continuation was not resumed: {result}. Resolve the named refusal before continuing this run."
        )}),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_ready_binds() {
        assert_eq!(plan(&json!({"result":"ready"})).unwrap()["action"], "bind");
        assert_eq!(
            plan(&json!({"result":"Ready"})).unwrap()["action"],
            "refuse"
        );
        assert_eq!(plan(&json!({"result":true})), None);
    }
}
