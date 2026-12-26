//! owner: smoke hook argument planning; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocess, environment;
//! callers/tests: run_smoke_checks.py, test_run_smoke_checks_policy_native;
//! verification: focused smoke policy tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let (stage, flag, value) = match payload.get("batch")? {
        Value::Null => (
            "finish",
            "--allow-vibeguard-review",
            "E2E testing in temporary directory",
        ),
        Value::String(path) => ("gate-batch", "--gate-json", path.as_str()),
        _ => return None,
    };
    let project = payload.get("project")?.as_str()?;
    let rules = payload.get("rules")?.as_str()?;
    let evidence = payload.get("evidence")?.as_str()?;
    Some(
        json!({"args": [stage, "--project", project, "--rules", rules, "--evidence", evidence, flag, value]}),
    )
}
