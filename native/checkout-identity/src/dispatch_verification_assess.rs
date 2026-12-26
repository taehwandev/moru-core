//! owner: dispatch completion verification planning for declared checks.
//! allowed imports: serde_json, dispatch_verification_probe and dispatch_verification_spec.
//! forbidden imports: filesystem reads, process execution, lifecycle writes, and approval bypasses.
//! callers/tests: workflow_dispatch_verification, test_workflow_dispatch_verification, test_native_verification_receipts_and_dispatch.
//! verification: exact early verdicts, worker_owned_verification key selection and declaration checks.

use serde_json::{json, Value};

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    payload.get("declaration")?;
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
