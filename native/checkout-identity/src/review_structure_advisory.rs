//! owner: pre-review structure advisory formatting including review-file threshold notices.
//! allowed imports: serde_json and standard-library formatting.
//! forbidden imports: git execution, filesystem reads, approval logic, and lifecycle state.
//! callers/tests: agent_review_structure_preview, test_agent_review_structure_preview.
//! verification: exact advisory lines for changed path limits, failures, warnings, and structure-review files.

use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let changed_count = obj.get("changed_count")?.as_u64()?;
    let path_limit = obj.get("path_limit")?.as_u64()?;
    let item_limit = usize::try_from(obj.get("item_limit")?.as_u64()?).ok()?;
    let failures = string_list(obj.get("failures")?)?;
    let warnings = string_list(obj.get("warnings")?)?;
    let review_files = parse_review_files(obj.get("review_files")?)?;

    if failures.is_empty()
        && warnings.is_empty()
        && review_files.is_empty()
        && changed_count <= path_limit
    {
        return Some(json!({"lines": []}));
    }

    let mut lines = Vec::new();
    if changed_count > path_limit {
        lines.push(format!(
            "Review preview: working tree has {changed_count} changed paths \
             (default limit {path_limit}); pass --max-changed-paths {changed_count} \
             (or narrow scope with --review-scope pathspec --review-path <owned-path>) on review."
        ));
    }
    if !failures.is_empty() {
        lines.push(format!(
            "Review preview: structure review will fail on {}; fix before review.",
            summary(&failures, item_limit)
        ));
    }
    if !warnings.is_empty() || !review_files.is_empty() {
        let files_note = if review_files.is_empty() {
            String::new()
        } else {
            let joined = review_files
                .iter()
                .map(|(path, count, limit)| format!("{path} ({count} lines, >{limit})"))
                .collect::<Vec<_>>()
                .join(", ");
            format!(" Structure-review files: {joined}.")
        };
        let reason = if warnings.is_empty() {
            String::new()
        } else {
            format!(" because {}", summary(&warnings, item_limit))
        };
        lines.push(format!(
            "Review preview: review will require --structure-review-evidence\
             {reason}.{files_note} In it, state per file whether the change expands its public \
             owner surface and why the code stays there."
        ));
    }
    Some(json!({"lines": lines}))
}

fn string_list(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn parse_review_files(value: &Value) -> Option<Vec<(&str, i64, i64)>> {
    value
        .as_array()?
        .iter()
        .map(|item| {
            let obj = item.as_object()?;
            Some((
                obj.get("path")?.as_str()?,
                obj.get("line_count")?.as_i64()?,
                obj.get("limit")?.as_i64()?,
            ))
        })
        .collect()
}

fn summary(items: &[&str], limit: usize) -> String {
    let shown = items[..items.len().min(limit)].join("; ");
    if items.len() > limit {
        format!("{shown}; and {} more", items.len() - limit)
    } else {
        shown
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_advisory_with_review_files_and_truncation() {
        let payload = json!({
            "changed_count": 27,
            "path_limit": 25,
            "item_limit": 2,
            "failures": ["f1", "f2", "f3"],
            "warnings": ["w1"],
            "review_files": [{"path": "big.py", "line_count": 321, "limit": 300}]
        });
        let out = render(&payload).expect("rendered");
        let lines = out["lines"].as_array().unwrap();
        assert_eq!(lines.len(), 3);
        assert!(lines[0]
            .as_str()
            .unwrap()
            .contains("--max-changed-paths 27"));
        assert!(lines[1].as_str().unwrap().contains("f1; f2; and 1 more"));
        assert!(lines[2]
            .as_str()
            .unwrap()
            .contains("Structure-review files: big.py (321 lines, >300)."));
    }

    #[test]
    fn renders_empty_when_within_limits_and_no_findings() {
        let payload = json!({
            "changed_count": 3,
            "path_limit": 25,
            "item_limit": 3,
            "failures": [],
            "warnings": [],
            "review_files": []
        });
        assert_eq!(render(&payload), Some(json!({"lines": []})));
    }
}
