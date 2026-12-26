//! owner: Muse gate failure responses; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_muse_hook_adapter_policy_native;
//! verification: focused Muse adapter tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn response(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    match payload.get("event")?.as_str()? {
        "PreToolUse" => Some(json!({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "The Moru workflow gate did not return a usable verdict."
        }})),
        "Stop" => Some(json!({
            "systemMessage": "The Moru finish gate did not return a usable verdict."
        })),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pretool_fails_closed_and_unknown_events_decline() {
        let verdict = response(&json!({"event":"PreToolUse"})).unwrap();
        assert_eq!(verdict["hookSpecificOutput"]["permissionDecision"], "deny");
        assert_eq!(response(&json!({"event":"PostToolUse"})), None);
        assert_eq!(response(&json!({"event":"Stop","extra":true})), None);
    }
}
