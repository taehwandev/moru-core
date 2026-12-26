// owner: Claude prompt delivery plan; allowed imports: serde_json;
// forbidden imports: environment, filesystem, subprocess, receipt writers;
// callers/tests: completion_process.rs, test_claude_prompt_hook_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_claude_prompt_hook*.py'

use serde_json::{json, Value};

pub(super) struct ClaudePromptDelivery;

impl ClaudePromptDelivery {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let flags = payload.as_object()?;
        if flags.len() != 4 {
            return None;
        }
        let mut parts = Vec::new();
        let mut receipts = Vec::new();
        for (name, key) in [
            ("advisory", "advisory_pending"),
            ("mailbox", "mailbox_pending"),
        ] {
            let visible = flags.get(name)?.as_bool()?;
            let pending = flags.get(key)?.as_bool()?;
            if visible {
                parts.push(name);
                if pending {
                    receipts.push(name);
                }
            }
        }
        Some(json!({"parts":parts,"receipts":receipts}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hidden_mailbox_never_acknowledged() {
        let mut flags = json!({"advisory":true,"mailbox":false,
            "advisory_pending":true,"mailbox_pending":true});
        assert_eq!(
            ClaudePromptDelivery::plan(&flags),
            Some(json!({"parts":["advisory"],"receipts":["advisory"]}))
        );
        flags["mailbox"] = json!(1);
        assert!(ClaudePromptDelivery::plan(&flags).is_none());
    }
}
