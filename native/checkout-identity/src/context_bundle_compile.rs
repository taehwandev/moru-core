//! owner: Full context bundle assembly; allowed imports: existing bundle reads, JSON and text;
//! forbidden imports: workflow writes, dispatch and network;
//! callers/tests: memory probe and test_agent_context_bundle; verification: bundle parity.
use super::context_bundle_reads::evaluate;
use crate::python_text::PythonText;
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
        )?["worker"]
            .clone()
    };
    if terms.is_empty() {
        if let Some(scope) = worker["owned_scope"].as_array() {
            for item in scope.iter().take(4) {
                let term = item.as_str()?;
                if !term.trim_matches(PythonText::whitespace).is_empty() {
                    terms.push(item.clone());
                }
            }
        }
    }
    let memories = evaluate(
        "bundle-memory",
        &json!({
            "path": root.join(".moru/project-memory.json").to_str()?,
            "terms": terms,
            "today": payload.get("today")?.as_str()?
        }),
    )?;
    Some(json!({"bundle": {
        "schema_version": 1,
        "stage": if worker_id.is_empty() { "lead_pre_execution" } else { "subagent_slice" },
        "project": root.to_str()?,
        "route": payload.get("route")?.as_str()?,
        "required_docs": payload.get("required_docs")?.as_array()?,
        "project_memory": memories["items"],
        "memory_limits": {"max_items": 3, "max_chars": 1200},
        "worker_slice": worker
    }}))
}
