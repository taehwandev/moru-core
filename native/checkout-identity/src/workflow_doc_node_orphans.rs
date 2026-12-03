//! owner: orphan guidance nodes against resolved inbound references.
//! allowed imports: bounded JSON and in-memory document identities.
//! forbidden imports: path resolution, filesystem, Git, network.
//! callers/tests: workflow_doc_node_rules.py and node graph validation tests.
//! verification: stable node order, exact identities, and missing reachability.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let nodes = input.get("nodes")?.as_array()?;
    let referenced = input.get("referenced")?.as_array()?;
    if input.as_object()?.len() != 2 || nodes.len() > 1024 || referenced.len() > 2048 {
        return None;
    }
    let reached = referenced
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut orphans = Vec::new();
    for (index, node) in nodes.iter().enumerate() {
        if !reached.contains(node.as_str()?) {
            orphans.push(index);
        }
    }
    Some(json!({"orphans": orphans}))
}
