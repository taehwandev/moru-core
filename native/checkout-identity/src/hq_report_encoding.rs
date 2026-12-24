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

// Only called for a nonempty field and a strictly smaller target. Python
// strips whitespace after cutting at the last complete UTF-8 scalar, keeping
// at least the first scalar even if the target is smaller than the ellipsis.
fn prefix_bytes(text: &str, target: usize) -> Option<usize> {
    let mut cut = target.saturating_sub(ELLIPSIS.len()).min(text.len());
    while !text.is_char_boundary(cut) {
        cut -= 1;
    }
    let prefix = text[..cut].trim_end_matches(PythonText::whitespace);
    Some(prefix.len().max(text.chars().next()?.len_utf8()))
}

fn shrink_to_fit(
    fields: &mut Map<String, Value>,
    max_bytes: usize,
    question_floor: usize,
) -> Option<String> {
    let original = serde_json::to_string(fields).ok()?;
    let mut size = original.len();
    if size <= max_bytes {
        return Some(original);
    }
    drop(original);
    let mut removed = Vec::new();
    while size > max_bytes {
        // Rank raw UTF-8 sizes, preserving the first maximum on ties. The
        // other largest field determines when Python switches fields.
        let (mut selected, mut current, mut minimum, mut others) = ("", 0, 0, 0);
        for key in SHRINK {
            let Some(text) = fields.get(key).and_then(Value::as_str) else {
                continue;
            };
            let floor = if key == "decisionNeeded" {
                question_floor
            } else {
                1
            };
            if text.len() <= floor || text.len() <= text.chars().next()?.len_utf8() + ELLIPSIS.len()
            {
                continue;
            }
            if text.len() > current {
                others = current;
                (selected, current, minimum) = (key, text.len(), floor);
            } else {
                others = others.max(text.len());
            }
        }
        if current == 0 {
            break;
        }
        let target = minimum
            .max(current.saturating_sub(size - max_bytes))
            .max(others.min(current - 1));
        let Value::String(text) = fields.get_mut(selected)? else {
            return None;
        };
        let cut = prefix_bytes(text, target)?;
        // Equal-sized fields can alternate one byte at a time. Charge only
        // the JSON-escaped suffix being removed, excluding its two quotes.
        removed.clear();
        serde_json::to_writer(&mut removed, &text[cut..]).ok()?;
        size = size.checked_sub(removed.len().checked_sub(2)?)? + ELLIPSIS.len();
        text.truncate(cut);
        text.push_str(ELLIPSIS);
    }
    let encoded = serde_json::to_string(fields).ok()?;
    (encoded.len() == size).then_some(encoded)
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
    let minimum = if decision { QUESTION_FLOOR_BYTES } else { 1 };
    let mut encoded = shrink_to_fit(&mut fields, max_bytes, minimum)?;
    let no_options = fields
        .get("decisionOptions")
        .and_then(Value::as_array)
        .map_or(true, Vec::is_empty);
    if decision && no_options && encoded.len() > max_bytes {
        encoded = shrink_to_fit(&mut fields, max_bytes, 1)?;
    }
    Some(json!({"encoded": encoded}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bounded(payload: Value, cap: usize) -> Value {
        let reply = encode(&json!({"payload":payload,"max_bytes":cap})).unwrap();
        serde_json::from_str(reply["encoded"].as_str().unwrap()).unwrap()
    }

    #[test]
    fn ties_follow_field_priority_even_after_many_alternations() {
        for count in [25, 32_768] {
            let fields = json!({"result":"b".repeat(count),"evidence":"a".repeat(count)});
            assert_eq!(
                bounded(fields, 52),
                json!({"result":"bbbbbbbbbb…","evidence":"aaaaaaaaa…"})
            );
        }
    }

    #[test]
    fn escaped_suffix_and_first_scalar_match_reference() {
        let fields = json!({"result":"x\"\\\n".repeat(8),"evidence":"한🙂\u{1c}".repeat(4)});
        assert_eq!(
            bounded(fields, 68),
            json!({"result":"x\"\\\nx\"\\\nx\"\\…","evidence":"한🙂\u{1c}한…"})
        );
        let fields =
            json!({"result":"🙂".repeat(3),"evidence":" \n \t ".repeat(3),"operatorLabel":""});
        assert_eq!(
            bounded(fields, 0),
            json!({"result":"🙂…","evidence":" …","operatorLabel":""})
        );
    }

    #[test]
    fn only_an_empty_option_list_releases_the_question_floor() {
        for (options, kept) in [(json!(["A"]), 59), (json!([]), 9)] {
            let fields = json!({
                "status":"decision_needed","decisionNeeded":"가".repeat(80),"decisionOptions":options
            });
            let actual = bounded(fields, 100);
            assert_eq!(actual["decisionNeeded"], "가".repeat(kept) + ELLIPSIS);
            assert_eq!(actual["decisionOptions"], options);
        }
    }
}
