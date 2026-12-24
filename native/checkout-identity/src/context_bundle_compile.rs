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
    let memories = evaluate(
        "bundle-memory",
        &json!({
            "path": root.join(".moru/project-memory.json").to_str()?,
            "terms": terms,
            "today": payload.get("today")?.as_str()?
        }),
    );
    // The installed CLI and older callers must never print a partial bundle.
    let deferred = memories.is_none()
        && worker.is_object()
        && payload.get("allow_deferred_memory") == Some(&Value::Bool(true));
    if memories.is_none() && !deferred {
        return None;
    }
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
    if let Some(mut memories) = memories {
        result["bundle"]["project_memory"] = memories.get_mut("items")?.take();
    } else {
        result["memory_deferred"] = Value::Bool(true);
    }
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
    fn only_the_opted_in_worker_probe_can_defer_an_oversized_memory() {
        let root = std::env::temp_dir().join(format!("bundle-defer-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let dir = root.join(".moru");
        std::fs::create_dir(&dir).unwrap();
        std::fs::write(
            dir.join("agent-delegation-plan.json"),
            br#"{"workers":[{"id":"build","owned_scope":["src"]}]}"#,
        )
        .unwrap();
        let memory = dir.join("project-memory.json");
        std::fs::File::create(&memory)
            .unwrap()
            .set_len(1024 * 1024 + 1)
            .unwrap();
        let mut args = json!({"path":root,"route":"feature","worker_id":"build",
            "required_docs":["a"],"query":"","today":"2026-12-24"});
        assert!(compile(&args).is_none());
        args["allow_deferred_memory"] = json!(1);
        assert!(compile(&args).is_none());
        args["allow_deferred_memory"] = json!(true);
        let reply = compile(&args).unwrap();
        assert_eq!(reply["memory_deferred"], true);
        assert!(reply["bundle"]["project_memory"].is_null());
        assert_eq!(reply["bundle"]["worker_slice"]["id"], "build");
        args["worker_id"] = json!("other");
        assert!(compile(&args).is_none());
        args["worker_id"] = json!("build");
        std::fs::write(&memory, b"[]").unwrap();
        let full = compile(&args).unwrap();
        assert!(full.get("memory_deferred").is_none());
        assert_eq!(full["bundle"]["project_memory"], json!([]));
        std::fs::remove_dir_all(root).unwrap();
    }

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
