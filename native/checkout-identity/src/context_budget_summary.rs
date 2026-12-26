// owner: context budget CLI summary; allowed imports: serde_json, std;
// forbidden imports: filesystem, environment, network, subprocess;
// callers/tests: context_budget.rs, completion_process.rs, test_agent_context_budget_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_context_budget*.py'

use serde_json::{json, Value};

pub(crate) struct ContextBudgetSummary;

impl ContextBudgetSummary {
    // Both CLI paths count UTF-8 bytes after universal newline conversion.
    pub(crate) fn render(size: u64) -> String {
        format!(r#"{{"originalBytes": {size}, "injectedBytes": {size}}}"#)
    }

    pub(super) fn probe(payload: &Value) -> Option<Value> {
        if payload.as_object()?.len() != 1 {
            return None;
        }
        let size = payload.get("normalized_bytes")?.as_u64()?;
        Some(json!({"line": Self::render(size)}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_one_unsigned_count() {
        assert_eq!(
            ContextBudgetSummary::probe(&json!({"normalized_bytes": 0})),
            Some(json!({"line": r#"{"originalBytes": 0, "injectedBytes": 0}"#}))
        );
        for input in [
            json!({"normalized_bytes": -1}),
            json!({"normalized_bytes": true}),
            json!({"normalized_bytes": 1, "text": "unexpected"}),
        ] {
            assert!(ContextBudgetSummary::probe(&input).is_none());
        }
    }
}
