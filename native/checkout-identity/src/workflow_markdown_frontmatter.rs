//! owner: Markdown envelope and required frontmatter fields for workflow validation.
//! allowed imports: bounded JSON and prepared Markdown.
//! forbidden imports: filesystem, Git, network and diagnostics.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: missing and unterminated envelopes, substring field checks, strict marker.
#[path = "workflow_markdown_document.rs"]
pub(super) mod document;
use document::Document;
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
        .map(|text| Some(Document::new(text.as_str()?, long)?.frontmatter()))
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_envelope_and_ordered_missing_fields() {
        let result = validate(&json!({"texts": [
            "# no envelope", "---\nstatus: ok", "---\nstatus: ok\n---tail",
            "---\nkeyflow_id: café\nstatus: ok\ntype: guide\nmoru_card_contract: strict\n---"
        ]}));
        assert_eq!(
            result,
            Some(json!({"rows": [[1, 0, false], [2, 0, false], [0, 5, false], [0, 0, true]]}))
        );
        assert!(validate(&json!({"texts": [true]})).is_none());
    }
}
