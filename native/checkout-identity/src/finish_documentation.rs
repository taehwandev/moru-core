//! Owner: finish-time required-document target validation.
//! Allowed imports: PythonText, serde_json and std collections.
//! Forbidden imports: shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_documentation; test_finish_docs_context_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(super) struct FinishDocumentation;

impl FinishDocumentation {
    pub(super) fn target_failures(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let target = obj.get("target")?.as_str()?;
        let required: BTreeSet<&str> = obj
            .get("required_docs")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<BTreeSet<_>>>()?;
        let normalized = target.trim_matches(PythonText::whitespace);
        if normalized.is_empty() || required.contains(normalized) {
            return Some(json!({"failures": []}));
        }
        let embedded: Vec<&str> = required
            .into_iter()
            .filter(|path| !path.is_empty() && Self::contains_standalone_path(normalized, path))
            .collect();
        if embedded.is_empty() {
            return Some(json!({"failures": []}));
        }
        Some(json!({
            "failures": [format!(
                "documentation target embeds route required_docs but is not one exact route-relative path: {}; record one documentation SUCCESS entry per required doc",
                embedded.join(", ")
            )]
        }))
    }

    fn is_path_char(c: char) -> bool {
        c.is_alphanumeric() || matches!(c, '_' | '.' | '/' | '\\' | '-')
    }

    fn contains_standalone_path(value: &str, path: &str) -> bool {
        let mut search_from = 0;
        while let Some(offset) = value[search_from..].find(path) {
            let start = search_from + offset;
            let end = start + path.len();
            let before_ok = value[..start]
                .chars()
                .next_back()
                .map_or(true, |c| !Self::is_path_char(c));
            let after_ok = value[end..]
                .chars()
                .next()
                .map_or(true, |c| !Self::is_path_char(c));
            if before_ok && after_ok {
                return true;
            }
            search_from = start + value[start..].chars().next().map_or(1, char::len_utf8);
        }
        false
    }
}
