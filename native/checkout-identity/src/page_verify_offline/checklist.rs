//! owner: parsed checklist items; allowed imports: typed JSON, answer spelling and pure normalization;
//! forbidden imports: request routing, prompts, browser, provider and filesystem I/O;
//! callers/tests: derive_checklist through clean_items and offline caller fixtures;
//! verification: evidence vocabulary, default fields, Unicode lowercase before ASCII filtering and row/claim caps.

use super::{AnswerSource, Row};
use serde_json::{json, Value};

pub(crate) struct DerivedItems {
    source: AnswerSource,
    rows: Vec<Row>,
}

impl DerivedItems {
    pub(crate) fn new(source: AnswerSource) -> Self {
        Self {
            source,
            rows: Vec::new(),
        }
    }

    pub(super) fn clean(entries: &[Value]) -> Option<Vec<Row>> {
        let mut items = Self::new(AnswerSource::Projected);
        for entry in entries {
            items.push(entry)?;
        }
        Some(items.into_rows())
    }

    pub(crate) fn into_rows(self) -> Vec<Row> {
        self.rows
    }

    pub(crate) fn push(&mut self, entry: &Value) -> Option<()> {
        let Some(row) = entry.as_object() else {
            return Some(());
        };
        let id = self.source.text(entry, "id")?;
        let claim = self.source.text(entry, "claim")?;
        if id.is_empty() || claim.is_empty() {
            return Some(());
        }
        // Python slices after cleaning the whole array. An invalid evidence
        // list beyond the display limit must still reach its exception path.
        let phase = self.source.text(entry, "phase")?;
        let evidence = evidence_kinds(row.get("evidence"), self.source)?;
        if self.rows.len() < 10 {
            self.rows.push(Row::from_iter([
                ("id".into(), json!(slug(&id))),
                (
                    "claim".into(),
                    json!(claim.chars().take(300).collect::<String>()),
                ),
                (
                    "phase".into(),
                    json!(if phase.is_empty() {
                        "any"
                    } else {
                        phase.as_ref()
                    }),
                ),
                ("evidence".into(), json!(evidence)),
                ("source".into(), json!("derived")),
            ]));
        }
        Some(())
    }
}

fn evidence_kinds(value: Option<&Value>, source: AnswerSource) -> Option<Vec<&str>> {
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
            // Python iterates dictionary keys, ignoring their values.
            for name in fields.keys().filter(|key| known(key)) {
                if source == AnswerSource::Projected && !evidence.is_empty() {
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
    let projected = AnswerSource::Projected;
    assert_eq!(
        evidence_kinds(Some(&json!("code")), projected),
        Some(vec!["screenshots"])
    );
    assert_eq!(
        evidence_kinds(Some(&json!({"other":1,"code":false})), projected),
        Some(vec!["code"])
    );
    assert_eq!(
        evidence_kinds(Some(&json!(["code", "text", "code"])), projected),
        Some(vec!["code", "text", "code"])
    );
    for bad in [
        json!({"text":1,"code":2}),
        json!(null),
        json!(1),
        json!([{}]),
    ] {
        assert!(evidence_kinds(Some(&bad), projected).is_none());
    }
}

#[test]
fn standalone_items_use_the_same_spelling_as_answer_batches() {
    let items = DerivedItems::clean(&[
        json!({"id":0,"claim":"skip"}),
        json!({"id":-7,"claim":["화면",false,null],"phase":true}),
        json!({"id":true,"claim":{"a":1},"phase":[]}),
    ])
    .unwrap();
    assert_eq!(items.len(), 2);
    assert_eq!(items[0]["id"], "7");
    assert_eq!(items[0]["claim"], "['화면', False, None]");
    assert_eq!(items[0]["phase"], "True");
    assert_eq!(items[1]["claim"], "{'a': 1}");
    assert_eq!(items[1]["phase"], "any");
    assert!(DerivedItems::clean(&[json!({"id":"a","claim":{"a":1,"b":2}})]).is_none());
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
