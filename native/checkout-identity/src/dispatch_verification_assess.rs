//! owner: dispatch completion verification planning, best-candidate verdict selection, and retry-command policy.
//! allowed imports: serde_json, standard collections, dispatch_verification_probe and dispatch_verification_spec.
//! forbidden imports: filesystem reads, process execution, lifecycle writes, and approval bypasses.
//! callers/tests: workflow_dispatch_verification, test_workflow_dispatch_verification, test_native_verification_receipts_and_dispatch.
//! verification: exact early verdicts, worker_owned_verification key selection, deduplicated execution_ids, and forbidden-retry suppression.

use serde_json::{json, Map, Value};
use std::collections::HashSet;

const OBSERVED_VERIFICATION: &str = "observed_verification";
const FORBIDDEN_RETRY_REASONS: &[&str] = &[
    "foreign_verification_path",
    "foreign_preflight_binding",
    "noncanonical_verification_path",
    "mismatched_test_directory",
];

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "dispatch-verification-plan" if payload.get("declaration").is_some() => {
            let mut input = super::dispatch_verification_spec::spec(payload)?;
            let checks = super::dispatch_verification_probe::classify(payload)?;
            input["classification"] = checks["classification"].clone();
            input["prepared"] = payload["prepared"].clone();
            input["working_dir"] = payload["working_dir"].clone();
            let result = plan(&input)?;
            Some(
                json!({"classification": checks["classification"], "required": input["required"],
                "spec": input["spec"], "plan": result}),
            )
        }
        "dispatch-verification-plan" => plan(payload),
        "dispatch-verification-verdict" => verdict(payload),
        _ => None,
    }
}

fn plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let classification = obj.get("classification")?.as_str()?;
    let required = obj.get("required")?.as_bool()?;
    let spec = obj.get("spec")?.as_object()?;
    let base = json!({
        "verification_required": required,
        "satisfied": !required,
        "classification": classification,
        "reason": "verification_not_required",
    });
    if !required {
        return Some(json!({"early_verdict": base}));
    }
    if spec.get("invalid").is_some_and(py_truthy) {
        return Some(json!({"early_verdict": with_reason(&base, "invalid_required_verification")}));
    }
    let has_working_dir = obj
        .get("working_dir")
        .and_then(Value::as_str)
        .is_some_and(|s| !s.is_empty());
    let prepared = obj.get("prepared").and_then(Value::as_object);
    let has_rules = prepared.and_then(|p| p.get("rules")).is_some_and(py_truthy);
    if !has_working_dir || !has_rules {
        return Some(
            json!({"early_verdict": with_reason(&base, "missing_handoff_evidence_context")}),
        );
    }
    let prepared = prepared?;
    let worker_owned = prepared.get("worker_owned_verification") == Some(&Value::Bool(true));
    let keys: &[&str] = if worker_owned {
        &["worker_preflight_evidence"]
    } else {
        &["worker_preflight_evidence", "preflight_evidence"]
    };
    let mut evidence_paths = Vec::new();
    for &key in keys {
        if let Some(val) = prepared.get(key) {
            if py_truthy(val) {
                let s = match val {
                    Value::String(s) => s.clone(),
                    _ => return None,
                };
                evidence_paths.push(s);
            }
        }
    }
    Some(json!({"evidence_paths": evidence_paths}))
}

fn verdict(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let classification = obj.get("classification")?.as_str()?;
    let candidates = obj.get("candidates")?.as_array()?;
    let base = json!({
        "verification_required": true,
        "satisfied": false,
        "classification": classification,
        "reason": "verification_not_required",
    });

    let mut best_missing_len: Option<usize> = None;
    let mut best_reason = String::new();
    let mut best_missing: Vec<String> = Vec::new();
    let mut best_retry_evidence: Option<String> = None;

    for item in candidates {
        let row = item.as_object()?;
        let evidence_path = row.get("evidence_path")?.as_str()?;
        let observed = row.get("observed")?.as_object()?;
        let ok = observed.get("ok")?.as_bool()?;
        let reason = observed.get("reason")?.as_str()?;
        if ok {
            let execution_ids = extract_execution_ids(observed)?;
            let mut out = base.as_object()?.clone();
            out.insert("satisfied".into(), Value::Bool(true));
            out.insert("classification".into(), json!(OBSERVED_VERIFICATION));
            out.insert("reason".into(), json!(reason));
            out.insert("execution_ids".into(), json!(execution_ids));
            if execution_ids.len() == 1 {
                out.insert("execution_id".into(), json!(execution_ids[0]));
            }
            return Some(json!({"verdict": Value::Object(out)}));
        }
        let missing: Vec<String> = match observed.get("missing_selectors") {
            Some(Value::Array(arr)) => arr
                .iter()
                .map(|v| v.as_str().map(str::to_owned))
                .collect::<Option<Vec<_>>>()?,
            None => Vec::new(),
            _ => return None,
        };
        if best_missing_len.map_or(true, |prev| missing.len() < prev) {
            best_missing_len = Some(missing.len());
            best_reason = reason.to_owned();
            best_missing = missing;
            best_retry_evidence =
                if !best_missing.is_empty() && !FORBIDDEN_RETRY_REASONS.contains(&reason) {
                    Some(evidence_path.to_owned())
                } else {
                    None
                };
        }
    }

    let mut out = base.as_object()?.clone();
    if best_missing_len.is_none() {
        out.insert("reason".into(), json!("missing_canonical_preflight"));
        return Some(json!({"verdict": Value::Object(out)}));
    }
    out.insert("reason".into(), json!(best_reason));
    out.insert("missing_selectors".into(), json!(best_missing));
    let mut result = Map::new();
    result.insert("verdict".into(), Value::Object(out));
    if let Some(evidence_path) = best_retry_evidence {
        result.insert("retry_evidence_path".into(), json!(evidence_path));
    }
    Some(Value::Object(result))
}

fn extract_execution_ids(observed: &Map<String, Value>) -> Option<Vec<String>> {
    if let Some(ids) = observed.get("execution_ids").and_then(Value::as_array) {
        if !ids.is_empty() {
            let mut seen = HashSet::new();
            let mut out = Vec::with_capacity(ids.len());
            for item in ids {
                let s = item.as_str()?;
                if seen.insert(s) {
                    out.push(s.to_owned());
                }
            }
            return Some(out);
        }
    }
    let single = observed.get("id")?.as_str()?;
    Some(vec![single.to_owned()])
}

fn with_reason(base: &Value, reason: &str) -> Value {
    let mut map = base.as_object().cloned().unwrap_or_default();
    map.insert("reason".into(), json!(reason));
    Value::Object(map)
}

fn py_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn picks_fewest_missing_selectors_and_blocks_retry_on_foreign_binding() {
        let out = verdict(&json!({
            "classification": "process_completion",
            "candidates": [
                {"evidence_path": "/a/preflight.json", "observed": {"ok": false, "reason": "missing_required_selector", "missing_selectors": ["t1", "t2"]}},
                {"evidence_path": "/b/preflight.json", "observed": {"ok": false, "reason": "foreign_verification_path", "missing_selectors": ["t1"]}}
            ]
        }))
        .unwrap();
        assert_eq!(out["verdict"]["reason"], "foreign_verification_path");
        assert!(out.get("retry_evidence_path").is_none());

        let win = verdict(&json!({
            "classification": "process_completion",
            "candidates": [
                {"evidence_path": "/a/preflight.json", "observed": {"ok": true, "reason": "observed_verification_verified", "execution_ids": ["e1"]}}
            ]
        }))
        .unwrap();
        assert_eq!(win["verdict"]["satisfied"], true);
        assert_eq!(win["verdict"]["execution_id"], "e1");
        assert_eq!(win["verdict"]["classification"], OBSERVED_VERIFICATION);
    }
}
