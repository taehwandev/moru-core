//! owner: required-doc row projection; allowed imports: serde_json;
//! forbidden imports: paths, file data, resolution, admissions, and permissions;
//! callers/tests: WorkflowQueryProcess and test_workflow_doc_node_graph;
//! verification: bounded Boolean input and ordered row selection.

use serde_json::{json, Value};

pub(super) fn required_rows(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    let flags = payload.get("promoting")?.as_array()?;
    if flags.len() > 4096 {
        return None;
    }
    let mut rows = Vec::new();
    for (ordinal, flag) in flags.iter().enumerate() {
        if flag.as_bool()? {
            rows.push(ordinal);
        }
    }
    Some(json!({"rows": rows}))
}
