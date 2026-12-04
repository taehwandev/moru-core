//! Owner: documentation review metadata classification.
//! Allowed imports: JSON. Forbidden imports: filesystem, subprocesses, review state.
//! Callers/tests: agent_review_doc_references and its offline fixtures.
//! Verification: synthetic transport fixtures and static routing checks.

use serde_json::{json, Value};

pub(super) fn classify(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-doc-path-roles" => path_roles(payload),
        "review-doc-frontmatter" => frontmatter(payload),
        _ => None,
    }
}

fn path_roles(payload: &Value) -> Option<Value> {
    let mut roles = Vec::new();
    for row in payload.get("rows")?.as_array()? {
        let [markdown, deleted, renamed] = row.as_array()?.as_slice() else {
            return None;
        };
        let current = match (markdown.as_bool()?, deleted.as_bool()?) {
            (false, _) => 0,
            (true, false) => 1,
            (true, true) => 2,
        };
        roles.push(current | if renamed.as_bool()? { 4 } else { 0 });
    }
    Some(json!({"roles": roles}))
}

fn frontmatter(payload: &Value) -> Option<Value> {
    let mut invalid = Vec::new();
    if !matches!(
        payload.get("status")?.as_str(),
        Some("review" | "stable" | "draft")
    ) {
        invalid.push("status");
    }
    if !matches!(
        payload.get("kind")?.as_str(),
        Some("ai-generated" | "human-reviewed-needed" | "human-reviewed" | "planning")
    ) {
        invalid.push("type");
    }
    if !payload.get("identifier")?.as_bool()? {
        invalid.push("keyflow_id");
    }
    Some(json!({"invalid": invalid}))
}
