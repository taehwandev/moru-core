//! owner: parsed checklist item validation; allowed imports: typed JSON and pure normalization;
//! forbidden imports: request routing, prompts, browser, provider and filesystem I/O;
//! callers/tests: derive_checklist through clean_items and offline caller fixtures;
//! verification: evidence vocabulary, default fields, Unicode lowercase before ASCII filtering and row/claim caps.

use super::Row;
use serde_json::{json, Value};

pub(super) fn clean(entries: &[Value]) -> Option<Vec<Row>> {
    let mut items = Vec::new();
    for entry in entries {
        let Some(row) = entry.as_object() else {
            continue;
        };
        let id = text(row, "id")?;
        let claim = text(row, "claim")?;
        if id.is_empty() || claim.is_empty() {
            continue;
        }
        let phase = text(row, "phase")?;
        let evidence = evidence_kinds(row.get("evidence"))?;
        if items.len() < 10 {
            items.push(Row::from_iter([
                ("id".into(), json!(slug(id))),
                (
                    "claim".into(),
                    json!(claim.chars().take(300).collect::<String>()),
                ),
                (
                    "phase".into(),
                    json!(if phase.is_empty() { "any" } else { phase }),
                ),
                ("evidence".into(), json!(evidence)),
                ("source".into(), json!("derived")),
            ]));
        }
    }
    Some(items)
}

fn evidence_kinds(value: Option<&Value>) -> Option<Vec<&str>> {
    let known = |name: &str| matches!(name, "screenshots" | "text" | "console" | "code");
    let mut evidence = Vec::new();
    match value {
        // Python iterates a string one character at a time. No single
        // character can name a supported source, even for the string "code".
        None | Some(Value::String(_)) => {}
        Some(Value::Array(kinds)) => {
            for kind in kinds {
                match kind {
                    Value::String(name) if known(name) => evidence.push(name.as_str()),
                    Value::Array(_) | Value::Object(_) => return None,
                    _ => {}
                }
            }
        }
        Some(Value::Object(fields)) => {
            // Iterating a dict yields keys. Multiple surviving keys need
            // insertion order, which the JSON map does not guarantee.
            for name in fields.keys().filter(|key| known(key)) {
                if !evidence.is_empty() {
                    return None;
                }
                evidence.push(name.as_str());
            }
        }
        _ => return None,
    }
    if evidence.is_empty() {
        evidence.push("screenshots");
    }
    Some(evidence)
}

#[test]
fn iterable_evidence_preserves_python_iteration_and_declines_lost_order() {
    assert_eq!(
        evidence_kinds(Some(&json!("code"))),
        Some(vec!["screenshots"])
    );
    assert_eq!(
        evidence_kinds(Some(&json!({"other":1,"code":false}))),
        Some(vec!["code"])
    );
    assert_eq!(
        evidence_kinds(Some(&json!(["code", "text", "code"]))),
        Some(vec!["code", "text", "code"])
    );
    for bad in [
        json!({"text":1,"code":2}),
        json!(null),
        json!(1),
        json!([{}]),
    ] {
        assert!(evidence_kinds(Some(&bad)).is_none());
    }
}

fn text<'a>(row: &'a Row, key: &str) -> Option<&'a str> {
    match row.get(key) {
        None | Some(Value::Null) => Some(""),
        Some(value) => value.as_str(),
    }
}

fn slug(id: &str) -> String {
    let mut normalized = String::new();
    let mut gap = false;
    // Lowercase before replacing non-slug runs. İ expands to i and a combining dot.
    for ch in id.chars().flat_map(char::to_lowercase) {
        if ch.is_ascii_alphanumeric() || ch == '-' {
            normalized.push(ch);
            gap = false;
        } else if !gap {
            normalized.push('-');
            gap = true;
        }
    }
    normalized.trim_matches('-').chars().take(48).collect()
}
