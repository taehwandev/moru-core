//! owner: raw and expanded workflow query token normalization;
//! allowed imports: PythonText, JSON and std collections;
//! forbidden imports: document reads, environment, writes and ranking;
//! callers/tests: workflow_query_process and test_workflow_search_facets;
//! verification: delimiter, Unicode case, first occurrence and decline parity.
use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::HashSet;

fn tokens(text: &str) -> Vec<String> {
    let mut seen = HashSet::new();
    text.split(|c| PythonText::whitespace(c) || matches!(c, ',' | '/' | '|' | '(' | ')'))
        .filter(|term| !term.is_empty())
        // Contextual casing (notably final sigma) applies to each split token.
        .map(PythonText::lowercase)
        .filter(|term| seen.insert(term.clone()))
        .collect()
}

pub(super) fn normalize(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let raw = fields.get("raw")?.as_str()?;
    let expanded = fields.get("expanded")?.as_str()?;
    let version = fields.get("unicode_version")?.as_str()?;
    if fields.len() != 3 || raw.len() + expanded.len() > 32768 {
        return None;
    }
    if !(raw.is_ascii() && expanded.is_ascii()) && !PythonText::matches_unicode_version(version) {
        return None;
    }
    Some(json!({"raw": tokens(raw), "expanded": tokens(expanded)}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_before_case_and_keep_first_position() {
        assert_eq!(
            tokens("ΟΣ/Α|İ,(한글)\u{1c}ος\u{a0}A-B"),
            ["ος", "α", "i\u{307}", "한글", "a-b"]
        );
        assert!(tokens(" /,|() ").is_empty());
    }

    #[test]
    fn independent_groups_and_bounded_unicode_profile() {
        let mut data = json!({"raw":"A/B,a","expanded":"b a C","unicode_version":"0.0.0"});
        assert_eq!(
            normalize(&data),
            Some(json!({"raw":["a","b"],"expanded":["b","a","c"]}))
        );
        data["raw"] = json!("한글");
        assert!(normalize(&data).is_none());
        data["raw"] = json!("x".repeat(32768));
        assert!(normalize(&data).is_none());
    }
}
