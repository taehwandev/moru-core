//! Owner: compact UTF-8 HQ report encoding and field truncation.
//! Allowed: ordered JSON and Python whitespace classification.
//! Forbidden: files, clocks, environment, and report publication.
//! Callers/tests: completion probe and HQ finish and decision report tests.
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

// Only these texts shrink; runId, projectId and taskId are never touched.
const SHRINK: [&str; 4] = ["evidence", "result", "decisionNeeded", "operatorLabel"];
const ELLIPSIS: &str = "\u{2026}";
// A decision question keeps this many bytes until every option is gone.
const QUESTION_FLOOR_BYTES: usize = 180;

fn supported(value: &Value) -> bool {
    match value {
        Value::String(_) | Value::Null | Value::Bool(_) => true,
        Value::Number(number) => number.is_i64() || number.is_u64(),
        Value::Array(values) => values.iter().all(Value::is_string),
        Value::Object(_) => false,
    }
}

// Cut at a character boundary to at most max_bytes UTF-8 bytes plus an
// ellipsis, keeping at least the first character (Python `_trim_utf8`).
fn trim_utf8(text: &str, max_bytes: usize) -> String {
    if text.len() <= max_bytes {
        return text.to_owned();
    }
    let budget = max_bytes.saturating_sub(ELLIPSIS.len());
    let mut used = 0;
    let mut kept = String::new();
    for ch in text.chars() {
        if used + ch.len_utf8() > budget {
            break;
        }
        kept.push(ch);
        used += ch.len_utf8();
    }
    let mut prefix = kept.trim_end_matches(PythonText::whitespace).to_owned();
    if prefix.is_empty() {
        prefix = text.chars().next().map(String::from).unwrap_or_default();
    }
    prefix + ELLIPSIS
}

fn floor(floors: &[(&str, usize)], key: &str) -> usize {
    floors
        .iter()
        .find(|(name, _)| *name == key)
        .map_or(1, |(_, bytes)| *bytes)
}

fn shrink_to_fit(
    fields: &mut Map<String, Value>,
    max_bytes: usize,
    floors: &[(&str, usize)],
) -> Option<String> {
    let mut encoded = serde_json::to_string(fields).ok()?;
    while encoded.len() > max_bytes {
        let mut shrinkable: Vec<(&'static str, usize)> = Vec::new();
        for &key in &SHRINK {
            if let Some(text) = fields.get(key).and_then(Value::as_str) {
                if !text.is_empty() && trim_utf8(text, floor(floors, key)).len() < text.len() {
                    shrinkable.push((key, text.len()));
                }
            }
        }
        // Python max() keeps the first field with the most bytes.
        let mut selected: Option<(&'static str, usize)> = None;
        for &(key, size) in &shrinkable {
            if selected.map_or(true, |(_, best)| size > best) {
                selected = Some((key, size));
            }
        }
        let Some((key, current)) = selected else {
            break;
        };
        let others = shrinkable
            .iter()
            .filter(|(name, _)| *name != key)
            .map(|(_, size)| *size)
            .max()
            .unwrap_or(0);
        let overflow = encoded.len() - max_bytes;
        let target = floor(floors, key)
            .max(current.saturating_sub(overflow))
            .max(others.min(current - 1));
        let text = fields.get(key)?.as_str()?.to_owned();
        fields.insert(key.into(), Value::String(trim_utf8(&text, target)));
        encoded = serde_json::to_string(fields).ok()?;
    }
    Some(encoded)
}

pub(super) fn encode(request: &Value) -> Option<Value> {
    let max_bytes = usize::try_from(request.get("max_bytes")?.as_u64()?).ok()?;
    let mut fields = request.get("payload")?.as_object()?.clone();
    if !fields.values().all(supported)
        || SHRINK
            .iter()
            .chain(&["projectId", "taskId"])
            .any(|key| fields.get(*key).is_some_and(|v| !v.is_string()))
    {
        return None;
    }

    // preserve_order keeps the order of the Python caller's original dict.
    let decision = fields.get("status").and_then(Value::as_str) == Some("decision_needed");
    let floors: &[(&str, usize)] = if decision {
        &[("decisionNeeded", QUESTION_FLOOR_BYTES)]
    } else {
        &[]
    };
    let mut encoded = shrink_to_fit(&mut fields, max_bytes, floors)?;
    let no_options = fields
        .get("decisionOptions")
        .and_then(Value::as_array)
        .map_or(true, Vec::is_empty);
    if decision && no_options && encoded.len() > max_bytes {
        encoded = shrink_to_fit(&mut fields, max_bytes, &[])?;
    }
    Some(json!({"encoded": encoded}))
}
