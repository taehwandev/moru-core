//! owner: ordered unknown document-set references in workflow surface rules.
//! allowed imports: bounded JSON and in-memory names.
//! forbidden imports: document resolution, filesystem, Git, network.
//! callers/tests: workflow_doc_surface_rules.py and workflow validator tests.
//! verification: duplicate unknown references retain their source order.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let defined = input.get("defined")?.as_array()?;
    let references = input.get("references")?.as_array()?;
    if input.as_object()?.len() != 2 || defined.len() > 1024 || references.len() > 2048 {
        return None;
    }
    let defined = defined
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut unknown = Vec::new();
    for (index, reference) in references.iter().enumerate() {
        if !defined.contains(reference.as_str()?) {
            unknown.push(index);
        }
    }
    Some(json!({"unknown": unknown}))
}
