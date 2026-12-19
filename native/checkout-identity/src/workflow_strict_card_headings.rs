//! owner: required strict-card heading checks.
//! allowed imports: bounded JSON and prepared Markdown.
//! forbidden imports: filesystem, Git, network and diagnostics.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ordered missing headings and Python whitespace boundaries.
use super::markdown_frontmatter::document::Document;
use serde_json::{json, Value};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let long = input.get("long_texts").is_some();
    let texts = input
        .get(if long { "long_texts" } else { "texts" })?
        .as_array()?;
    if input.as_object()?.len() != 1 || texts.len() > 16 {
        return None;
    }
    let rows = texts
        .iter()
        .map(|text| Some(Document::new(text.as_str()?, long)?.missing_headings()))
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_unicode_whitespace_and_rejects_heading_prefixes() {
        let result = validate(&json!({"texts": [
            "## Use When\u{a0}more\n## VerificationExtra\n ## Decision Rule"
        ]}));
        assert_eq!(result, Some(json!({"rows": [126]})));
        assert!(validate(&json!({"texts": ["a".repeat(8193)]})).is_none());
    }
}
