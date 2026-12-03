//! owner: parsed checklist item validation; allowed imports: typed JSON and pure normalization;
//! forbidden imports: request routing, prompts, browser, provider and filesystem I/O;
//! callers/tests: derive_checklist through clean_items and offline caller fixtures;
//! verification: evidence vocabulary, default fields, ASCII id normalization and row/claim caps.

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
        if !id.is_ascii() {
            return None;
        }
        let phase = text(row, "phase")?;
        let mut evidence = Vec::new();
        if let Some(value) = row.get("evidence") {
            for kind in value.as_array()? {
                let kind = kind.as_str()?;
                if matches!(kind, "screenshots" | "text" | "console" | "code") {
                    evidence.push(kind);
                }
            }
        }
        if evidence.is_empty() {
            evidence.push("screenshots");
        }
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

fn text<'a>(row: &'a Row, key: &str) -> Option<&'a str> {
    match row.get(key) {
        None | Some(Value::Null) => Some(""),
        Some(value) => value.as_str(),
    }
}

fn slug(id: &str) -> String {
    let mut normalized = String::new();
    let mut gap = false;
    for byte in id.bytes().map(|byte| byte.to_ascii_lowercase()) {
        if byte.is_ascii_alphanumeric() || byte == b'-' {
            normalized.push(char::from(byte));
            gap = false;
        } else if !gap {
            normalized.push('-');
            gap = true;
        }
    }
    normalized.trim_matches('-').chars().take(48).collect()
}
