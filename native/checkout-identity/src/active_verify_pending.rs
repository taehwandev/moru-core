//! owner: pending selector partition and verification advice rendering.
//! allowed imports: serde_json, NextVerifyAdvicePolicy. forbidden imports: evidence access, I/O and execution.
//! callers/tests: active_verify_batch, VerificationCoverage, test_agent_next_verification.
//! verification: standalone versus indexed plans, malformed commands and ordered batch limits.
use super::super::next_verify_advice_policy::NextVerifyAdvicePolicy;
use serde_json::{json, Value};

pub(crate) fn plan<'a>(
    payload: &Value,
    selectors: impl ExactSizeIterator<Item = Option<&'a str>>,
    covered: impl Fn(&str) -> bool,
) -> Option<Value> {
    let total = selectors.len();
    if total > 8192 {
        return None;
    }
    let mut pending = Vec::new();
    for selector in selectors {
        let label = selector?;
        if !covered(label) {
            pending.push(label);
        }
    }
    let (next, remaining) = pending.split_at(pending.len().min(64));
    let mut result = json!({"next": next, "remaining": remaining});
    let mut suggested = None;
    if let Some(commands) = payload.get("commands") {
        let mut kept = Vec::new();
        for command in commands.as_array()? {
            let command = command.as_str()?;
            if !command.starts_with("PYTHONPATH=tests:scripts python3 -B -m unittest ") {
                kept.push(command);
            }
        }
        result["commands"] = json!(kept);
        suggested = Some(kept);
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
            let advice = NextVerifyAdvicePolicy::batch_advice(
                context.as_object()?,
                next,
                remaining.len(),
                total,
                suggested?,
            )?;
            result["advice"] = advice;
        }
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn advice_keeps_original_total_and_rejects_missing_commands() {
        let context = json!({"project":"p","rules":"r","evidence_path":"e","launcher":"tool"});
        let mut payload = json!({"advice":context,"commands":["keep"]});
        let mut labels = vec!["a"; 65];
        labels.push("done");
        let batch = plan(&payload, labels.iter().copied().map(Some), |s| s == "done").unwrap();
        assert!(batch["advice"]["batch_status"]
            .as_str()
            .unwrap()
            .contains("64 of 66 selectors"));
        assert_eq!(batch["advice"]["suggested_commands"][0], "keep");
        payload.as_object_mut().unwrap().remove("commands");
        assert!(plan(&payload, labels.into_iter().map(Some), |_| false).is_none());
    }
}
