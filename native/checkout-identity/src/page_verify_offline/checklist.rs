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
        let mut evidence = Vec::new();
        if let Some(value) = row.get("evidence") {
            for kind in value.as_array()? {
                let kind = match kind {
                    Value::String(name) => name.as_str(),
                    Value::Array(_) | Value::Object(_) => return None,
                    _ => continue,
                };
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
