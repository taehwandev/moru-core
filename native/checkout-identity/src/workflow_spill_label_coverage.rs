//! owner: static workflow action and route label coverage.
//! allowed imports: bounded JSON and in-memory command identifiers.
//! forbidden imports: Spill state, filesystem, processes, network and metering.
//! callers/tests: workflow_spill.py and workflow policy tests.
//! verification: stable route/action coverage differences and strict request fields.
use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(crate) fn validate(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 4 {
        return None;
    }
    let commands = names(input.get("commands")?)?;
    let routes = names(input.get("routes")?)?;
    let actions = names(input.get("actions")?)?;
    let required = names(input.get("required_actions")?)?;
    Some(json!({
        "missing_route": commands.difference(&routes).collect::<Vec<_>>(),
        "extra_route": routes.difference(&commands).collect::<Vec<_>>(),
        "missing_action": required.difference(&actions).collect::<Vec<_>>(),
    }))
}

fn names(value: &Value) -> Option<BTreeSet<&str>> {
    let items = value.as_array()?;
    if items.len() > 256 {
        return None;
    }
    items.iter().map(Value::as_str).collect()
}
