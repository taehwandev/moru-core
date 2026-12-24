//! owner: Full context bundle assembly; allowed imports: existing bundle reads, JSON and text;
//! forbidden imports: workflow writes, dispatch and network;
//! callers/tests: memory probe and test_agent_context_bundle; verification: bundle parity.
use super::context_bundle_reads::evaluate;
use crate::{
    python_json::{PythonJson, Value as PyValue},
    python_text::PythonText,
};
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn compile(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("path")?.as_str()?);
    let query = payload.get("query")?.as_str()?;
    let worker_id = match payload.get("worker_id")? {
        Value::Null => "",
        value => value.as_str()?,
    };
    let mut terms: Vec<Value> = query
        .split(PythonText::whitespace)
        .filter(|term| term.chars().count() >= 2)
        .map(|term| json!(term))
        .collect();
    let worker = if worker_id.is_empty() {
        Value::Null
    } else {
        evaluate(
            "bundle-worker",
            &json!({
                "path": root.join(".moru/agent-delegation-plan.json").to_str()?,
                "id": worker_id
            }),
        )?
        .get_mut("worker")?
        .take()
    };
    if terms.is_empty() {
        terms = scope_terms(&worker);
    }
    let mut memories = evaluate(
        "bundle-memory",
        &json!({
            "path": root.join(".moru/project-memory.json").to_str()?,
            "terms": terms,
            "today": payload.get("today")?.as_str()?
        }),
    )?;
    let mut result = json!({"bundle": {
        "schema_version": 1,
        "stage": if worker_id.is_empty() { "lead_pre_execution" } else { "subagent_slice" },
        "project": root.to_str()?,
        "route": payload.get("route")?.as_str()?,
        "required_docs": payload.get("required_docs")?.as_array()?,
        "project_memory": null,
        "memory_limits": {"max_items": 3, "max_chars": 1200},
        "worker_slice": null
    }});
    result["bundle"]["project_memory"] = memories.get_mut("items")?.take();
    result["bundle"]["worker_slice"] = worker;
    Some(result)
}

fn scope_terms(worker: &Value) -> Vec<Value> {
    // Python applies str() before dropping whitespace-only terms, and only
    // examines the first four entries, regardless of how many remain.
    worker["owned_scope"]
        .as_array()
        .into_iter()
        .flatten()
        .take(4)
        .map(|item| match item {
            Value::String(text) => text.clone(),
            _ => PythonJson::string(&PyValue::from(item.clone())),
        })
        .filter(|term| !term.trim_matches(PythonText::whitespace).is_empty())
        .map(Value::String)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scope_uses_python_repr_before_search_and_keeps_positions() {
        let worker = json!({"owned_scope":[{"a":true},["경로",null], "  ", false, "extra"]});
        assert_eq!(
            scope_terms(&worker),
            vec![
                json!("{'a': True}"),
                json!("['경로', None]"),
                json!("False")
            ]
        );
        assert!(scope_terms(&Value::Null).is_empty());
    }
}
