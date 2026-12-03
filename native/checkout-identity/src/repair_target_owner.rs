//! Owner: lexical ownership of already resolved verification targets.
//! Allowed: serde_json and path components. Forbidden: I/O, scope grants or Git.
//! Callers/tests: resolve_verification_target and test_native_verification_owners_and_batches.
//! Verification: deepest containing root, with rules winning ties.
use serde_json::{json, Value};
use std::path::{Component, Path};

pub(crate) fn select(payload: &Value) -> Option<Value> {
    let target = absolute(payload.get("resolved")?)?;
    let project = absolute(payload.get("project")?)?;
    let rules = absolute(payload.get("rules")?)?;
    let in_rules = target.starts_with(rules);
    let owner = if target.starts_with(project)
        && (!in_rules || project.components().count() > rules.components().count())
    {
        "project"
    } else if in_rules {
        "rules"
    } else {
        return None;
    };
    Some(json!({"owner": owner}))
}

fn absolute(value: &Value) -> Option<&Path> {
    let text = value.as_str()?;
    let path = Path::new(text);
    (path.is_absolute()
        && !text.starts_with("//")
        && !path.components().any(|part| part == Component::ParentDir))
    .then_some(path)
}
