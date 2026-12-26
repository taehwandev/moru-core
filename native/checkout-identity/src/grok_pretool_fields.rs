//! owner: Grok PreToolUse tool name and input alias selection.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, environment, subprocesses and state writes.
//! callers/tests: completion_process, grok_hook_adapter, test_grok_hook_policy_native.
//! verification: focused Grok adapter tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 4 {
        return None;
    }
    let preferred = |first: &str, second: &str| {
        let primary = fields.get(first)?.as_bool()?;
        let fallback = fields.get(second)?.as_bool()?;
        Some(if primary {
            first.to_owned()
        } else if fallback {
            second.to_owned()
        } else {
            String::new()
        })
    };
    let name = preferred("toolName", "tool_name")?;
    let input = preferred("toolInput", "tool_input")?;
    Some(json!({"name": name, "input": input}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn independent_precedence_and_strict_flags() {
        let mut flags = json!({
            "toolName": false, "tool_name": true, "toolInput": true, "tool_input": true
        });
        assert_eq!(
            select(&flags),
            Some(json!({"name":"tool_name", "input":"toolInput"}))
        );
        flags["tool_input"] = json!(1);
        assert_eq!(select(&flags), None);
    }
}
