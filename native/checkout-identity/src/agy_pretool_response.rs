//! owner: AGY PreToolUse response selection; allowed imports: serde_json;
//! forbidden imports: process, filesystem, environment, enforcement policy;
//! callers/tests: agy_hook_adapter.py, test_agy_hook_adapter.py;
//! verification: rustfmt and focused AGY hook tests.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let decision = match fields.get("decision")?.as_str()? {
        value @ ("deny" | "ask" | "allow") => value,
        _ => return None,
    };
    let reason = fields.get("has_reason")?.as_bool()?;
    let context = fields.get("has_context")?.as_bool()?;
    let source = if reason {
        Some("permissionDecisionReason")
    } else if context {
        Some("additionalContext")
    } else {
        None
    };
    Some(json!({"policy": decision != "allow", "source": source}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ask_requires_policy_and_prefers_reason() {
        let mut input = json!({"decision":"ask","has_reason":true,"has_context":true});
        assert_eq!(
            select(&input),
            Some(json!({"policy":true,"source":"permissionDecisionReason"}))
        );
        input["has_context"] = json!(1);
        assert!(select(&input).is_none());
    }
}
