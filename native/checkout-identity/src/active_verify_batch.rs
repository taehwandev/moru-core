//! Owner: next-batch selection over selectors and already verified coverage.
//! Allowed: serde_json, std collections and NextVerifyAdvicePolicy. Forbidden: reading or admitting evidence.
//! Callers/tests: reconcile_verify_batches and test_native_verification_owners_and_batches.
//! Verification: original order, fixed runner limit and exclusion of covered selectors.
use super::next_verify_advice_policy::NextVerifyAdvicePolicy;
use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn plan(payload: &Value) -> Option<Value> {
    let selectors = payload.get("selectors")?.as_array()?;
    let covered = payload.get("covered")?.as_array()?;
    if selectors.len() > 8192 || covered.len() > selectors.len() {
        return None;
    }
    let covered = covered
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut pending = Vec::new();
    for selector in selectors {
        let selector = selector.as_str()?;
        if !covered.contains(selector) {
            pending.push(selector);
        }
    }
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
