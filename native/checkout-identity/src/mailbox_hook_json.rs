//! owner: mailbox UserPromptSubmit JSON line rendering.
//! allowed imports: serde_json and std; forbidden imports: storage, delivery, processes and I/O.
//! callers/tests: completion_process and test_agent_mailbox_hook_policy_native.
//! verification: rustfmt and focused Python wire format tests.

use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let context = fields.get("context")?.as_str()?;
    if fields.len() != 1 || context.is_empty() || context.len() > 64 * 1024 {
        return None;
    }
    // Preserve Python's field order and default separators independently of map order.
    let quoted = serde_json::to_string(context).ok()?;
    let line = [
        r#"{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "#,
        &quoted,
        "}}\n",
    ]
    .concat();
    Some(json!({"line": line}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn context_cannot_inject_another_record() {
        let reply = render(&json!({"context":"한\"\n\\\u{1f}"})).unwrap();
        assert_eq!(
            reply["line"],
            "{\"hookSpecificOutput\": {\"hookEventName\": \"UserPromptSubmit\", \"additionalContext\": \"한\\\"\\n\\\\\\u001f\"}}\n"
        );
        assert!(render(&json!({"context":"x", "event":"Stop"})).is_none());
        assert!(render(&json!({"context":false})).is_none());
    }
}
