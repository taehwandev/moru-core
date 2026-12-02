//! owner: extract Markdown fields for offline workflow query.
//! allowed imports: prepared JSON and string handling.
//! forbidden imports: filesystem, ranking, process and state writes.
//! callers/tests: WorkflowQueryProcess and test_workflow_query_text.
//! verification: frontmatter, headings and Unicode body cutoff.
use serde_json::{json, Value};

pub(super) fn batch(payload: &Value) -> Option<Value> {
    let fields = payload
        .get("texts")?
        .as_array()?
        .iter()
        .map(|text| text.as_str().map(extract))
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"fields": fields}))
}

fn extract(text: &str) -> [String; 3] {
    let mut title = "";
    let mut headings = Vec::new();
    let mut body = Vec::new();
    let mut frontmatter = false;
    for (index, line) in text.split('\n').enumerate() {
        if index == 0 && strip(line) == "---" {
            frontmatter = true;
        } else if frontmatter {
            frontmatter = strip(line) != "---";
        } else if title.is_empty() && line.starts_with("# ") {
            title = strip(&line[2..]);
        } else if line.starts_with("## ") || line.starts_with("### ") {
            headings.push(strip(line.trim_start_matches('#')));
        } else {
            body.push(line);
        }
    }
    [
        title.to_owned(),
        headings.join(" "),
        body.join(" ").chars().take(2000).collect(),
    ]
}

fn strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

#[cfg(test)]
mod tests {
    use super::extract;

    #[test]
    fn offline_fields_preserve_markdown_and_character_boundaries() {
        let text = format!(
            "\u{1c}---\u{1f}\n# metadata\n---\n# \u{2003}\n# Title\n## Heading\n# Body\n{}",
            "한".repeat(2000)
        );
        let [title, headings, body] = extract(&text);
        assert_eq!(title, "Title");
        assert_eq!(headings, "Heading");
        assert_eq!(body, format!("# Body {}", "한".repeat(1993)));
        assert_eq!(extract("---\n# hidden"), ["", "", ""]);
    }
}
