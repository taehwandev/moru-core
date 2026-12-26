//! owner: Claude PreToolUse denial output; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process, environment and policy evaluation;
//! callers/tests: completion_process and test_claude_pretool_scope_firewall;
//! verification: rustfmt and focused denial output parity tests.

use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let reason = payload.get("reason")?.as_str()?;
    if payload.as_object()?.len() != 1 || reason.is_empty() || reason.len() > 8192 {
        return None;
    }
    // Preserve json.dumps(ensure_ascii=False) field order and separator spaces.
    let mut line = String::from(
        r#"{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "#,
    );
    line.push_str(&serde_json::to_string(reason).ok()?);
    line.push_str("}}");
    Some(json!({"line": line}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn denial_is_fixed_and_reason_is_escaped() {
        let reply = render(&json!({"reason": "범위\n\""})).unwrap();
        assert_eq!(
            reply["line"],
            r#"{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "범위\n\""}}"#
        );
        assert!(render(&json!({"reason": "x", "allow": true})).is_none());
        assert!(render(&json!({"reason": false})).is_none());
    }
}
