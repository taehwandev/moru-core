//! owner: Lab continuation selection; allowed imports: serde and serde_json;
//! forbidden imports: I/O, process execution, runtime or permission handling;
//! callers/tests: guarded completion probe, agent_lab_worker and its fixtures;
//! verification: title order, capacity, and next continuation numbering.

use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    rows: Vec<(String, i64)>,
    base: String,
    limit: i64,
}

pub(super) fn select(payload: &Value) -> Option<Value> {
    let request: Request = serde_json::from_value(payload.clone()).ok()?;
    if request.rows.is_empty()
        || request.rows.len() > 4096
        || request.base.is_empty()
        || request.limit <= 0
        || !bounded(&request.base)
        || request.rows.iter().any(|(title, _)| !bounded(title))
    {
        return None;
    }
    let mut best: Option<(&str, usize)> = None;
    let mut next = 2;
    for (index, (title, count)) in request.rows.iter().enumerate() {
        let Some((prefix, suffix)) = title.strip_suffix(')').and_then(|t| t.rsplit_once('('))
        else {
            continue;
        };
        if prefix.trim() != request.base || suffix.is_empty() {
            continue;
        }
        // Non-ASCII numeric suffixes may be Python decimal digits.
        if suffix.chars().any(|c| !c.is_ascii() && c.is_numeric()) {
            return None;
        }
        if !suffix.bytes().all(|byte| byte.is_ascii_digit()) {
            continue;
        }
        if *count < request.limit {
            // Original index breaks ties just like Python's stable title sort.
            let candidate = (title.as_str(), index);
            if best.is_none_or(|old| candidate < old) {
                best = Some(candidate);
            }
            continue;
        }
        let following = suffix.parse::<u64>().ok()?.checked_add(1)?;
        next = next.max(following);
    }
    Some(match best {
        Some((_, index)) => json!({"task_index": index}),
        None => json!({"next_number": next}),
    })
}

fn bounded(value: &str) -> bool {
    value.chars().count() <= 256
        && !value
            .chars()
            .any(|c| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}'))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn uses_lexical_title_order_and_returns_the_original_row() {
        let request = json!({
            "rows": [["검토 (2)", 0], ["다른 일 (1)", 0], ["검토 (10)", 5], ["검토", 6]],
            "base": "검토", "limit": 6
        });
        assert_eq!(select(&request), Some(json!({"task_index": 2})));
    }

    #[test]
    fn keeps_first_equal_title_at_capacity_and_declines_overflow() {
        let mut rows = vec![json!(["other", 0]); 4095];
        rows.push(json!(["review (2)", 0]));
        let mut request = json!({"rows": rows, "base": "review", "limit": 6});
        assert_eq!(select(&request), Some(json!({"task_index": 4095})));
        request["rows"][1] = json!(["review (2)", 1]);
        assert_eq!(select(&request), Some(json!({"task_index": 1})));
        request["rows"]
            .as_array_mut()
            .unwrap()
            .push(json!(["review (10)", 0]));
        assert_eq!(select(&request), None);
    }

    #[test]
    fn increments_the_greatest_full_suffix_or_declines_unsupported_numbers() {
        let mut request = json!({
            "rows": [["검토 (2)", 6], ["검토 (10)", 6]],
            "base": "검토", "limit": 6
        });
        assert_eq!(select(&request), Some(json!({"next_number": 11})));
        request["rows"][0][0] = json!("검토 (٢)");
        assert_eq!(select(&request), None);
        request["rows"][0][0] = json!("검토 (18446744073709551615)");
        assert_eq!(select(&request), None);
    }
}
