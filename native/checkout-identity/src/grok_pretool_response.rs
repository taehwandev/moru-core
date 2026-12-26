//! owner: Grok PreToolUse envelopes; allowed imports: std and serde_json;
//! forbidden imports: processes, filesystem and environment;
//! callers/tests: completion_process and test_grok_hook_policy_native;
//! verification: Grok adapter tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn compose(payload: &Value) -> Option<Value> {
    let decision = payload.get("decision")?.as_str()?;
    let reason = payload.get("reason")?.as_str()?;
    let guidance = payload.get("guidance")?.as_str()?;
    if payload.as_object()?.len() != 3 || reason.len() + guidance.len() > 65536 {
        return None;
    }
    match decision {
        "deny" | "ask" if guidance.is_empty() => Some(json!({"decision":decision,"reason":reason})),
        "allow" => {
            let context = [guidance, reason]
                .into_iter()
                .filter(|part| !part.is_empty())
                .collect::<Vec<_>>()
                .join("\n\n");
            if context.is_empty() {
                return Some(json!({}));
            }
            Some(json!({"hookSpecificOutput":{
                "hookEventName":"PreToolUse","additionalContext":context
            }}))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn advice_never_grants_permission() {
        let mut input = json!({"decision":"allow","guidance":"one","reason":"two"});
        assert_eq!(
            compose(&input),
            Some(json!({"hookSpecificOutput":{
                "hookEventName":"PreToolUse","additionalContext":"one\n\ntwo"
            }}))
        );
        input["decision"] = json!("deny");
        assert_eq!(compose(&input), None);
    }
}
