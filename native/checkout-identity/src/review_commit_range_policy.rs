//! owner: commit-range ref validation, NUL/line diff path parsing, merge parent extraction, and authored/integrated split.
//! allowed imports: PythonText, serde_json, std::collections::BTreeSet.
//! forbidden imports: filesystem, git/process execution, and network.
//! callers/tests: scripts/agent_review_commit_range.py and focused commit-range tests.
//! verification: exact ref/SHA checks, merge-parent order preservation, and set-intersection classification.

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_OUTPUT_BYTES: usize = 512 * 1024;
const MAX_PARENTS: usize = 256;

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-commit-range-parse" => parse_inputs(payload),
        "review-commit-range-classify" => classify_from_outputs(payload),
        _ => None,
    }
}

fn is_git_sha(value: &str) -> bool {
    matches!(value.len(), 40 | 64)
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn nul_paths(output: &str) -> Option<Vec<String>> {
    if output.len() > MAX_OUTPUT_BYTES {
        return None;
    }
    if output.contains('\0') {
        return Some(
            output
                .split('\0')
                .filter(|p| !p.is_empty())
                .map(ToString::to_string)
                .collect(),
        );
    }
    Some(
        PythonText::splitlines(output)
            .into_iter()
            .map(|line| line.trim_matches(PythonText::whitespace))
            .filter(|line| !line.is_empty())
            .map(ToString::to_string)
            .collect(),
    )
}

fn parse_merge_sources(output: &str) -> Option<Vec<String>> {
    if output.len() > MAX_OUTPUT_BYTES {
        return None;
    }
    let mut seen = BTreeSet::new();
    let mut sources = Vec::new();
    for line in PythonText::splitlines(output) {
        for parent in line
            .split(PythonText::whitespace)
            .filter(|word| !word.is_empty())
            .skip(2)
        {
            if seen.insert(parent) {
                sources.push(parent.to_string());
                if sources.len() > MAX_PARENTS {
                    return None;
                }
            }
        }
    }
    Some(sources)
}

fn parse_inputs(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    let mode = map.get("mode")?.as_str()?;
    match mode {
        "validate-refs" => {
            if map.len() != 3 {
                return None;
            }
            let base = map
                .get("base_ref")?
                .as_str()?
                .trim_matches(PythonText::whitespace);
            let head = map
                .get("head_ref")?
                .as_str()?
                .trim_matches(PythonText::whitespace);
            if base.is_empty() || base.starts_with('-') {
                return Some(
                    json!({"ok": false, "error": "commit-range base ref is missing or unsafe"}),
                );
            }
            if head.is_empty() || head.starts_with('-') {
                return Some(
                    json!({"ok": false, "error": "commit-range head ref is missing or unsafe"}),
                );
            }
            Some(json!({"ok": true, "base_ref": base, "head_ref": head}))
        }
        "validate-shas" => {
            if map.len() != 3 {
                return None;
            }
            let base = map
                .get("base_sha")?
                .as_str()?
                .trim_matches(PythonText::whitespace);
            let head = map
                .get("head_sha")?
                .as_str()?
                .trim_matches(PythonText::whitespace);
            Some(json!({
                "base_valid": is_git_sha(base),
                "head_valid": is_git_sha(head),
                "base_sha": base,
                "head_sha": head,
            }))
        }
        "parse-subject" => {
            let subject = map.get("subject")?.as_object()?;
            if map.len() != 3 || subject.len() != 4 {
                return None;
            }
            // Only accept the exact normalized values that were used in Git commands.
            for key in ["base_ref", "head_ref"] {
                let text = subject.get(key)?.as_str()?;
                if text.is_empty()
                    || text.starts_with('-')
                    || text.trim_matches(PythonText::whitespace) != text
                {
                    return None;
                }
            }
            for key in ["base_sha", "head_sha"] {
                if !is_git_sha(subject.get(key)?.as_str()?) {
                    return None;
                }
            }
            let paths = nul_paths(map.get("stdout")?.as_str()?)?;
            Some(json!({"subject": subject, "paths": paths}))
        }
        "parse-discovery" => {
            if map.len() != 2 {
                return None;
            }
            let paths = nul_paths(map.get("stdout")?.as_str()?)?;
            Some(json!({"paths": paths}))
        }
        "parse-merges" => {
            if map.len() != 2 {
                return None;
            }
            let sources = parse_merge_sources(map.get("stdout")?.as_str()?)?;
            Some(json!({"sources": sources}))
        }
        _ => None,
    }
}

fn classify_from_outputs(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    if map.len() != 2 {
        return None;
    }
    let changed_arr = map.get("changed_paths")?.as_array()?;
    let outputs_arr = map.get("parent_diff_outputs")?.as_array()?;
    if outputs_arr.len() > MAX_PARENTS {
        return None;
    }
    let mut changed = Vec::with_capacity(changed_arr.len());
    for item in changed_arr {
        changed.push(item.as_str()?.to_string());
    }
    let mut authored_set: BTreeSet<&str> = changed.iter().map(String::as_str).collect();
    let mut parsed_rows = Vec::with_capacity(outputs_arr.len());
    for raw in outputs_arr {
        parsed_rows.push(nul_paths(raw.as_str()?)?);
    }
    for row in &parsed_rows {
        let row_set: BTreeSet<&str> = row.iter().map(String::as_str).collect();
        authored_set.retain(|p| row_set.contains(p));
    }
    let mut authored = Vec::new();
    let mut integrated = Vec::new();
    for path in &changed {
        if authored_set.contains(path.as_str()) {
            authored.push(path.as_str());
        } else {
            integrated.push(path.as_str());
        }
    }
    let integration_only = authored.is_empty();
    Some(json!({
        "authored": authored,
        "integrated": integrated,
        "integration_only": integration_only,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_merges_and_classifies_authored_vs_integrated() {
        let merges = "m1 p1 p2 p3\nm2 p4 p2\n";
        assert_eq!(
            evaluate(
                "review-commit-range-parse",
                &json!({"mode": "parse-merges", "stdout": merges})
            ),
            Some(json!({"sources": ["p2", "p3"]}))
        );
        let classified = evaluate(
            "review-commit-range-classify",
            &json!({
                "changed_paths": ["a.py", "b.py", "c.py"],
                "parent_diff_outputs": ["a.py\0c.py\0", "a.py\0b.py\0"],
            }),
        )
        .unwrap();
        assert_eq!(
            classified,
            json!({"authored": ["a.py"], "integrated": ["b.py", "c.py"], "integration_only": false})
        );
    }

    #[test]
    fn projects_one_bound_subject_and_preserves_duplicate_paths() {
        let subject = json!({
            "base_ref":"main", "head_ref":"HEAD",
            "base_sha":"a".repeat(40), "head_sha":"b".repeat(64)
        });
        let mut request = json!({
            "mode":"parse-subject", "subject":subject,
            "stdout":"foo\0\nbar\u{1f}\0foo\0"
        });
        assert_eq!(
            parse_inputs(&request),
            Some(json!({
                "subject":subject, "paths":["foo","\nbar\u{1f}","foo"]
            }))
        );
        for (key, bad) in [
            ("head_ref", "-bad"),
            ("base_ref", "\u{1c}main"),
            ("head_sha", "abc"),
            ("base_sha", "not-a-commit"),
        ] {
            request["subject"][key] = json!(bad);
            assert!(parse_inputs(&request).is_none());
            request["subject"] = subject.clone();
        }
    }

    #[test]
    fn legacy_modes_match_python_whitespace_and_line_boundaries() {
        let invalid = json!({"mode":"validate-refs", "base_ref":"\u{1c}-bad", "head_ref":"HEAD"});
        assert_eq!(parse_inputs(&invalid).unwrap()["ok"], false);
        let sha = "a".repeat(40);
        let pair =
            json!({"mode":"validate-shas", "base_sha":format!("\u{1f}{sha}"), "head_sha":sha});
        assert_eq!(parse_inputs(&pair).unwrap()["base_sha"], sha);
        assert_eq!(nul_paths("\u{1f}a\u{1c}b\r\nc").unwrap(), ["a", "b", "c"]);
        assert_eq!(
            parse_merge_sources("m p\u{1f}a\u{1c}m p b").unwrap(),
            ["a", "b"]
        );
    }

    #[test]
    fn validates_refs_and_rejects_flag_injection() {
        assert_eq!(
            evaluate(
                "review-commit-range-parse",
                &json!({"mode": "validate-refs", "base_ref": "-bad", "head_ref": "HEAD"})
            ),
            Some(json!({"ok": false, "error": "commit-range base ref is missing or unsafe"}))
        );
    }
}
