//! owner: pending selector partition and verification advice rendering.
//! allowed imports: serde_json, NextVerifyAdvicePolicy. forbidden imports: evidence access, I/O and execution.
//! callers/tests: active_verify_batch, VerificationCoverage, test_agent_next_verification.
//! verification: standalone versus indexed plans, malformed commands and ordered batch limits.
use super::super::next_verify_advice_policy::NextVerifyAdvicePolicy;
use serde_json::{json, Value};

pub(crate) fn plan(
    payload: &Value,
    selectors: &[&str],
    covered: impl Fn(&str) -> bool,
) -> Option<Value> {
    if selectors.len() > 8192 {
        return None;
    }
    let pending: Vec<_> = selectors
        .iter()
        .copied()
        .filter(|selector| !covered(selector))
        .collect();
    let (next, remaining) = pending.split_at(pending.len().min(64));
    let mut result = json!({"next": next, "remaining": remaining});
    if let Some(commands) = payload.get("commands") {
        let mut kept = Vec::new();
        for command in commands.as_array()? {
            let command = command.as_str()?;
            if !command.starts_with("PYTHONPATH=tests:scripts python3 -B -m unittest ") {
                kept.push(command);
            }
        }
        result["commands"] = json!(kept);
        result["complete"] = json!(pending.is_empty());
        result["limit"] = if remaining.is_empty() {
            Value::Null
        } else {
            json!({"kind": "batch_limit", "path": "",
                "reason": "exceeds_runner_64_selector_limit", "count": remaining.len()})
        };
    }
    if let Some(context) = payload.get("advice") {
        if !next.is_empty() {
            let advice = NextVerifyAdvicePolicy::evaluate(&json!({
                "kind":"apply_active_verify_advice",
                "launcher":context.get("launcher")?,
                "project":context.get("project")?,
                "rules":context.get("rules")?,
                "evidence_path":context.get("evidence_path")?,
                "next_verify_batch":next,
                "remaining_test_selectors":remaining,
                "test_selectors_count":selectors.len(),
                "suggested_commands":result.get("commands")?,
            }))?;
            result["advice"] = advice;
        }
    }
    Some(result)
}
