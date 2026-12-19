//! Owner: documentation review metadata classification.
//! Allowed imports: JSON. Forbidden imports: filesystem, subprocesses, review state.
//! Callers/tests: agent_review_doc_references and its offline fixtures.
//! Verification: synthetic transport fixtures and static routing checks.

use serde_json::{json, Value};

pub(super) fn classify(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-doc-path-roles" => path_roles(payload),
        "review-doc-frontmatter" => frontmatter(payload),
        "review-doc-frontmatter-batch" => frontmatter_batch(payload),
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

fn frontmatter_batch(payload: &Value) -> Option<Value> {
    let report = payload.get("report_limit").is_some();
    if payload.as_object()?.len() != (if report { 2 } else { 1 }) {
        return None;
    }
    let cards = payload.get("rows")?.as_array()?;
    if !(2..=4096).contains(&cards.len()) {
        return None;
    }
    let mut results = Vec::with_capacity(cards.len());
    let mut total = 0usize;
    let limit = if report {
        usize::try_from(payload.get("report_limit")?.as_u64()?).ok()?
    } else {
        usize::MAX
    };
    for card in cards {
        if report && card.is_null() {
            results.push(Value::Null);
            total += 1;
            continue;
        }
        if card.as_object()?.len() != 3 {
            return None;
        }
        let mut absent = Vec::new();
        match card.get("identifier")? {
            Value::Null => absent.push("keyflow_id"),
            Value::Bool(_) => {}
            _ => return None,
        }
        // Empty tokens are missing, null tokens are nonempty but outside the vocabulary.
        for (field, key) in [("status", "status"), ("kind", "type")] {
            match card.get(field)? {
                Value::String(value) if value.is_empty() => absent.push(key),
                Value::String(_) | Value::Null => {}
                _ => return None,
            }
        }
        if absent.is_empty() {
            let mut row = frontmatter(card)?;
            let invalid = row["invalid"].as_array_mut()?;
            let count = invalid.len();
            invalid.truncate(limit.saturating_sub(total));
            total += count;
            results.push(row);
        } else {
            total += 1;
            results.push(json!({"absent": absent}));
        }
    }
    let mut result = json!({"rows": results});
    if report {
        result["total"] = json!(total);
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_fields_suppress_invalid_values_in_that_card_only() {
        let cards = json!({"rows": [
            {"status": null, "kind": "", "identifier": null},
            {"status": "planning", "kind": null, "identifier": false},
            {"status": "stable", "kind": "planning", "identifier": true},
        ]});
        assert_eq!(
            frontmatter_batch(&cards),
            Some(json!({"rows": [
                {"absent": ["keyflow_id", "type"]},
                {"invalid": ["status", "type", "keyflow_id"]},
                {"invalid": []},
            ]}))
        );
        let limited = json!({"rows": [null, cards["rows"][1]], "report_limit": 2});
        assert_eq!(
            frontmatter_batch(&limited),
            Some(json!({"rows": [null, {"invalid": ["status"]}], "total": 4}))
        );
        let mut malformed = cards;
        malformed["rows"][2]["kind"] = json!(false);
        assert_eq!(frontmatter_batch(&malformed), None);
    }
}
