// owner: Muse gate failure envelopes; allowed imports: serde_json;
// forbidden imports: filesystem, subprocess, network, environment;
// callers/tests: completion_process.rs, test_muse_hook_adapter_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_muse_hook_adapter*.py'

use serde_json::{json, Value};

pub(super) struct MuseGateFailure;

impl MuseGateFailure {
    pub(super) fn envelope(payload: &Value) -> Option<Value> {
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
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deny_only_pretool_and_decline_unknown_requests() {
        let pre = MuseGateFailure::envelope(&json!({"event":"PreToolUse"})).unwrap();
        assert_eq!(pre["hookSpecificOutput"]["permissionDecision"], "deny");
        let stop = MuseGateFailure::envelope(&json!({"event":"Stop"})).unwrap();
        assert!(stop["systemMessage"].is_string());
        assert!(stop.get("decision").is_none());
        assert!(MuseGateFailure::envelope(&json!({"event":"stop"})).is_none());
        assert!(MuseGateFailure::envelope(&json!({"event":"Stop","extra":true})).is_none());
    }
}
