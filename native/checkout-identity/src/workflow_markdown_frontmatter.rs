//! owner: Markdown envelope and required frontmatter fields for workflow validation.
//! allowed imports: bounded JSON and prepared Markdown.
//! forbidden imports: filesystem, Git, network and diagnostics.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: missing and unterminated envelopes, substring field checks, strict marker.
use serde_json::{json, Value};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let (texts, limit) = if let Some(values) = input.get("long_texts") {
        (values.as_array()?, 65_536)
    } else {
        (input.get("texts")?.as_array()?, 8192)
    };
    if input.as_object()?.len() != 1 || texts.len() > 16 {
        return None;
    }
    let rows = texts
        .iter()
        .map(|text| {
            let text = text.as_str()?;
            (text.chars().take(limit + 1).count() <= limit).then(|| frontmatter(text))
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}

fn frontmatter(text: &str) -> (u8, u8, bool) {
    let Some(body) = text.strip_prefix("---\n") else {
        return (1, 0, false);
    };
    let Some((header, _)) = body.split_once("\n---") else {
        return (2, 0, false);
    };
    let mut missing = 0;
    for (i, key) in ["keyflow_id:", "status:", "type:"].iter().enumerate() {
        if !header.contains(*key) {
            missing |= 1 << i;
        }
    }
    (0, missing, header.contains("moru_card_contract: strict"))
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
