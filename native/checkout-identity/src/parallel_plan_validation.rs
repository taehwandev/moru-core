//! Owner: read-only parallel plan diagnostics. Allowed: serde_json and Python whitespace.
//! Forbidden: dispatch execution, authority changes, state and receipt writes.
//! Callers/tests: workflow_parallel_validate; test_workflow_metadata_native_callers.
//! Verification: ordered diagnostics and typed decline.
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

pub(crate) fn validate(payload: &Value) -> Option<Value> {
    let plan = payload.get("plan")?.as_object()?;
    let route_gates = payload
        .get("gates")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut failures = Vec::new();
    let version = plan.get("schema_version").unwrap_or(&Value::Null);
    if version.as_f64() != Some(1.0) && version.as_bool() != Some(true) {
        failures.push("parallel_execution.schema_version must be 1".into());
    }
    if !nonblank(plan.get("strategy")) {
        failures.push("parallel_execution.strategy must be a non-empty string".into());
    }
    delegation(plan.get("delegation_policy")?.as_object()?, &mut failures)?;
    let phases = plan.get("phases")?.as_array()?;
    if phases.is_empty() {
        failures.push("parallel_execution.phases must be a non-empty list".into());
    }
    let mut ids = HashSet::new();
    for (index, phase) in phases.iter().enumerate() {
        let phase = phase.as_object()?;
        let id = phase.get("id")?.as_str()?;
        let number = (index + 1).to_string();
        let label = if id.is_empty() { number.as_str() } else { id };
        if !nonblank(phase.get("id")) {
            failures.push(format!("parallel_execution phase {number} missing id"));
        } else if !ids.insert(id) {
            failures.push(format!("parallel_execution phase id `{id}` is duplicated"));
        }
        let mode = phase.get("mode")?.as_str()?;
        if !matches!(mode, "serial" | "parallel" | "conditional_parallel") {
            failures.push(format!(
                "parallel_execution phase `{label}` has invalid mode `{mode}`"
            ));
        }
        for key in ["after", "gates", "tasks", "constraints"] {
            if !string_list(phase.get(key)?, key == "after") {
                failures.push(format!(
                    "parallel_execution phase `{label}` requires non-empty string list `{key}`"
                ));
            }
        }
        let unknown = phase
            .get("gates")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?
            .into_iter()
            .filter(|gate| !route_gates.contains(*gate))
            .collect::<Vec<_>>();
        if !unknown.is_empty() {
            failures.push(format!(
                "parallel_execution phase `{label}` references unknown gate(s): {}",
                unknown.join(", ")
            ));
        }
    }
    Some(json!({"failures": failures}))
}

fn delegation(policy: &Map<String, Value>, failures: &mut Vec<String>) -> Option<()> {
    let mode = policy.get("mode")?.as_str()?;
    if !matches!(mode, "on_demand" | "serial") {
        failures
            .push("parallel_execution.delegation_policy.mode must be on_demand or serial".into());
    }
    for (key, expected) in [
        ("default_execution", "same_session"),
        ("cross_runtime_policy", "optional_existing_access"),
    ] {
        if policy.get(key).and_then(Value::as_str) != Some(expected) {
            failures.push(format!(
                "parallel_execution.delegation_policy.{key} must be {expected}"
            ));
        }
    }
    if policy
        .get("explicit_user_request_required")
        .and_then(Value::as_bool)
        != Some(false)
    {
        failures.push(
            "parallel_execution.delegation_policy.explicit_user_request_required must be false"
                .into(),
        );
    }
    let minimum = policy.get("minimum_independent_slices");
    let maximum = policy.get("maximum_workers");
    if mode == "serial" {
        if !zero(minimum) || !zero(maximum) {
            failures.push("serial parallel_execution policy must set minimum_independent_slices and maximum_workers to 0".into());
        }
    } else {
        if !minimum
            .and_then(Value::as_u64)
            .is_some_and(|value| value >= 2)
        {
            failures.push("parallel_execution.delegation_policy.minimum_independent_slices must be at least 2".into());
        } else if !maximum
            .and_then(Value::as_u64)
            .is_some_and(|value| (2..=3).contains(&value))
        {
            failures.push(
                "parallel_execution.delegation_policy.maximum_workers must be between 2 and 3"
                    .into(),
            );
        }
    }
    for key in ["required_preconditions", "serial_fallbacks"] {
        if !string_list(policy.get(key)?, false) {
            failures.push(format!(
                "parallel_execution.delegation_policy.{key} must be a non-empty string list"
            ));
        }
    }
    Some(())
}

fn zero(value: Option<&Value>) -> bool {
    value.and_then(Value::as_f64) == Some(0.0) || value.and_then(Value::as_bool) == Some(false)
}

fn nonblank(value: Option<&Value>) -> bool {
    value
        .and_then(Value::as_str)
        .is_some_and(|text| !text.trim_matches(PythonText::whitespace).is_empty())
}

fn string_list(value: &Value, allow_empty: bool) -> bool {
    value.as_array().is_some_and(|items| {
        (allow_empty || !items.is_empty()) && items.iter().all(|item| nonblank(Some(item)))
    })
}
