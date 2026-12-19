//! Owner: workflow route lifecycle and validator coverage diagnostics.
//! Allowed imports: prepared JSON, ordered plan checks and set membership.
//! Forbidden imports: state, dispatch, filesystem, process or gate mutation.
//! Callers/tests: workflow_validate, test_workflow_route_policies.
//! Verification: ordered violations, malformed plans and typed decline.
use super::parallel_plan_validation;
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let routes = payload.get("routes")?.as_array()?;
    if !(1..=64).contains(&routes.len()) {
        return None;
    }
    let expected = payload.get("expected")?;
    let validators: HashSet<_> = names(payload, "validators")?.into_iter().collect();
    let mut reports = Vec::with_capacity(routes.len());
    for route in routes {
        match check_route(route, expected, &validators) {
            Some(report) => reports.push(report),
            None if payload.get("allow_decline") == Some(&Value::Bool(true)) => {
                reports.push(Value::Null)
            }
            None => return None,
        }
    }
    Some(json!({"routes": reports}))
}

fn check_route(route: &Value, expected: &Value, validators: &HashSet<&str>) -> Option<Value> {
    let gates: HashSet<_> = names(route, "gates")?.into_iter().collect();
    let mut lifecycle = Vec::new();
    let limit = expected.get("repair_cycle_limit")?.as_u64()?;
    if route.get("repair_cycle_limit")?.as_u64()? != limit {
        lifecycle.push(format!("repair_cycle_limit must be {limit}"));
    }
    for key in ["repair_policy", "resume_scope", "stop_condition"] {
        let value = expected.get(key)?.as_str()?;
        if route.get(key)?.as_str()? != value {
            lifecycle.push(format!("{key} must be {value}"));
        }
    }
    let plan = parallel_plan_validation::validate(route)?;
    for failure in plan.get("failures")?.as_array()? {
        lifecycle.push(failure.as_str()?.to_owned());
    }
    let mut automatic = Vec::new();
    for gate in names(route, "automatic")? {
        if !gates.contains(gate) {
            automatic.push(format!("automatic gate `{gate}` is missing"));
        }
        if !validators.contains(gate) {
            automatic.push(format!(
                "automatic gate `{gate}` has no finish evidence validator"
            ));
        }
    }
    let mut required = Vec::new();
    if route.get("review_required")?.as_bool()? && !gates.contains("review hook") {
        required.push("required review hook is missing from route gates".to_owned());
    }
    let missing: Vec<_> = names(route, "required_validators")?
        .into_iter()
        .filter(|gate| !validators.contains(gate))
        .collect();
    if !missing.is_empty() {
        required.push(format!(
            "missing finish evidence validators for {}",
            missing.join(", ")
        ));
    }
    for gate in names(route, "profile")? {
        if !gates.contains(gate) {
            required.push(format!(
                "validated profile gate `{gate}` is not in route gates"
            ));
        }
        if !validators.contains(gate) {
            required.push(format!(
                "validated profile gate `{gate}` has no finish evidence validator"
            ));
        }
    }
    Some(json!({
        "command": route.get("command")?.as_str()?, "lifecycle": lifecycle,
        "automatic": automatic, "required": required,
    }))
}

fn names<'a>(object: &'a Value, key: &str) -> Option<Vec<&'a str>> {
    let items = object.get(key)?.as_array()?;
    if items.len() > 256 {
        return None;
    }
    items.iter().map(Value::as_str).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_all_groups_in_caller_order_and_declines_invalid_rows() {
        let mut payload = json!({
            "validators": ["known"],
            "expected": {"repair_cycle_limit":1, "repair_policy":"repair",
                "resume_scope":"checkpoint", "stop_condition":"stop"},
            "routes": [{
                "command":"fixture", "repair_cycle_limit":2, "repair_policy":"skip",
                "resume_scope":"all", "stop_condition":"", "gates":["known"],
                "automatic":["known", "unknown"], "review_required":true,
                "required_validators":["a", "known", "z"], "profile":["other"],
                "plan":{"schema_version":1, "strategy":"serial", "phases":[],
                    "delegation_policy":{
                        "mode":"serial","default_execution":"same_session",
                        "cross_runtime_policy":"optional_existing_access",
                        "explicit_user_request_required":false,
                        "minimum_independent_slices":0,"maximum_workers":0,
                        "required_preconditions":["scope"],"serial_fallbacks":["local"]
                    }}
            }]
        });
        assert_eq!(
            validate(&payload).unwrap()["routes"][0],
            json!({
                "command":"fixture",
                "lifecycle":["repair_cycle_limit must be 1","repair_policy must be repair",
                    "resume_scope must be checkpoint","stop_condition must be stop",
                    "parallel_execution.phases must be a non-empty list"],
                "automatic":["automatic gate `unknown` is missing",
                    "automatic gate `unknown` has no finish evidence validator"],
                "required":["required review hook is missing from route gates",
                    "missing finish evidence validators for a, z",
                    "validated profile gate `other` is not in route gates",
                    "validated profile gate `other` has no finish evidence validator"]
            })
        );
        payload["routes"][0]["repair_cycle_limit"] = json!(true);
        assert!(validate(&payload).is_none());
        payload["allow_decline"] = json!(true);
        let mut valid = payload["routes"][0].clone();
        valid["repair_cycle_limit"] = json!(1);
        payload["routes"].as_array_mut().unwrap().push(valid);
        let rows = validate(&payload).unwrap();
        assert!(rows["routes"][0].is_null());
        assert_eq!(rows["routes"][1]["command"], "fixture");
    }
}
