//! owner: extract Markdown fields for offline workflow query.
//! allowed imports: prepared JSON, string handling and the offline field scorer.
//! forbidden imports: filesystem, ranking, process and state writes.
//! callers/tests: WorkflowQueryProcess and test_workflow_query_text.
//! verification: frontmatter, headings and Unicode body cutoff.
use crate::workflow_offline_score::OfflineScore;
use serde_json::{json, Value};

pub(super) fn batch(payload: &Value) -> Option<Value> {
    let fields = payload
        .get("texts")?
        .as_array()?
        .iter()
        .map(|text| {
            let row = if let Some(source) = text.as_str() {
                extract([source])
            } else {
                let parts = text.get("segments")?.as_array()?;
                if text.as_object()?.len() != 1 || parts.is_empty() {
                    return None;
                }
                let segments = parts
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                extract(segments)
            };
            Some(Value::Array(Vec::from(row.map(Value::String))))
        })
        .collect::<Option<Vec<_>>>()?;
    let count = fields.len();
    match payload.get("scoring") {
        Some(scoring) => OfflineScore::score_rows(scoring, fields, count),
        None => {
            let mut reply = json!({});
            reply["fields"] = Value::Array(fields);
            Some(reply)
        }
    }
}

fn extract<'a>(segments: impl IntoIterator<Item = &'a str>) -> [String; 3] {
    let mut title = "";
    let mut headings = Vec::new();
    let mut body = String::new();
    let mut remaining = 2000;
    let mut first_body = true;
    let mut frontmatter = false;
    // A boundary resumes at the start of a line. Keep the same title,
    // frontmatter state and body budget throughout all retained spans.
    let lines = segments.into_iter().flat_map(|part| part.split('\n'));
    for (index, line) in lines.enumerate() {
        if index == 0 && strip(line) == "---" {
            frontmatter = true;
        } else if frontmatter {
            frontmatter = strip(line) != "---";
        } else if title.is_empty() && line.starts_with("# ") {
            title = strip(&line[2..]);
        } else if line.starts_with("## ") || line.starts_with("### ") {
            headings.push(strip(line.trim_start_matches('#')));
        } else if remaining > 0 {
            // Count separators for empty lines too. Later headings still
            // participate even after the body prefix has filled.
            if !first_body {
                body.push(' ');
                remaining -= 1;
            }
            first_body = false;
            for ch in line.chars().take(remaining) {
                body.push(ch);
                remaining -= 1;
            }
        }
    }
    [title.to_owned(), headings.join(" "), body]
}

fn strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

#[cfg(test)]
mod tests {
    use super::extract;
    use serde_json::json;

    #[test]
    fn text_batch_scores_matching_metadata_and_keeps_unsupported_fields() {
        let mut input = json!({
            "texts": ["# One\nprivate", "# Σ\nprivate"],
            "scoring": {"raw": [["one"], 2], "expanded": [["private"], 1],
                        "metadata": [["One", -3], ["", 0]]}
        });
        assert_eq!(
            super::batch(&input),
            Some(json!({"scored": [["One", 12], ["Σ", "", "private"]]}))
        );
        for invalid in [json!([]), json!([["", 0], ["", true]]), json!([["", 0]])] {
            input["scoring"]["metadata"] = invalid;
            assert!(super::batch(&input).is_none());
        }
        input.as_object_mut().unwrap().remove("scoring");
        assert_eq!(
            super::batch(&input),
            Some(json!({"fields": [["One", "", "private"], ["Σ", "", "private"]]}))
        );
    }

    #[test]
    fn offline_fields_preserve_markdown_and_character_boundaries() {
        let text = format!(
            "\u{1c}---\u{1f}\n# metadata\n---\n# \u{2003}\n# Title\n## Heading\n# Body\n{}",
            "한".repeat(2000)
        );
        let [title, headings, body] = extract([text.as_str()]);
        assert_eq!(title, "Title");
        assert_eq!(headings, "Heading");
        assert_eq!(body, format!("# Body {}", "한".repeat(1993)));
        assert_eq!(extract(["---\n# hidden"]), ["", "", ""]);
        let late = format!("\n{}\n## late\n# Last", "한".repeat(2000));
        let [title, headings, body] = extract([late.as_str()]);
        assert_eq!((title.as_str(), headings.as_str()), ("Last", "late"));
        assert_eq!(body, format!(" {}", "한".repeat(1999)));
    }
}
