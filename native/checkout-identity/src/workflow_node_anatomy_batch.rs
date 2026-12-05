//! owner: batched guidance node frontmatter/body boundaries and anatomy.
//! allowed imports: in-memory markup, JSON and the existing anatomy validator.
//! forbidden imports: filesystem, Git, network, diagnostics wording and authority.
//! callers/tests: workflow_doc_node_rules.py and workflow guidance node fixtures.
//! verification: source-order batch rows, input bounds and explicit fallback.

use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let input = payload.get("nodes")?.as_array()?;
    if input.len() > 16 {
        return None;
    }
    let rows = input
        .iter()
        .map(|row| {
            let text = row.as_str()?;
            if !text.is_ascii() || text.len() > 8192 {
                return None;
            }
            let (header, body) = text
                .strip_prefix("---\n")
                .and_then(|rest| rest.split_once("\n---"))
                .map_or(("", text), |(header, body)| {
                    (header, body.trim_start_matches('\n'))
                });
            let facts =
                super::doc_node_anatomy::validate(&json!({"header": header, "body": body}))?;
            Some(json!([text.len() - body.len(), facts]))
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}
