//! owner: batched guidance node frontmatter/body boundaries and anatomy.
//! allowed imports: in-memory markup, JSON and the existing anatomy validator.
//! forbidden imports: filesystem, Git, network, diagnostics wording and authority.
//! callers/tests: workflow_doc_node_rules.py and workflow guidance node fixtures.
//! verification: source-order batch rows, input bounds and explicit fallback.

use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let input = payload.get("nodes")?.as_array()?;
    let unicode = payload.get("unicode") == Some(&Value::Bool(true));
    if input.len() > 16 {
        return None;
    }
    let rows = input
        .iter()
        .map(|row| {
            let text = row.as_str()?;
            if (!unicode && !text.is_ascii()) || text.chars().take(8193).count() > 8192 {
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
            let start = text[..text.len() - body.len()].chars().count();
            Some(Value::Array(vec![json!(start), facts]))
        })
        .collect::<Option<Vec<_>>>()?;
    let mut result = json!({});
    result["rows"] = Value::Array(rows);
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_offsets_count_scalars_and_keep_python_line_breaks() {
        let header = "---\nuse_when: 한글🙂\nskip_when:\u{3000}\n---\n\n";
        let text = format!("{header}첫째\u{2028}둘째\r\n## Verification\u{a0}\n");
        assert!(validate(&json!({"nodes":[text]})).is_none());
        let value = validate(&json!({"nodes":[text], "unicode":true})).unwrap();
        assert_eq!(
            value["rows"][0],
            json!([header.chars().count(), {
                "use_when":true,"skip_when":false,"body_lines":3,"verification":true
            }])
        );
        assert!(validate(&json!({"nodes":["한".repeat(8193)],"unicode":true})).is_none());
    }
}
