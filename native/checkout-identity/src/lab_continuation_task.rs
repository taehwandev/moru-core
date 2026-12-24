//! owner: Lab continuation selection and run matching; allowed imports: std, serde and serde_json;
//! forbidden imports: I/O, process execution, runtime or permission handling;
//! callers/tests: guarded completion probe, agent_lab_worker and its fixtures;
//! verification: title order, capacity, next continuation numbering and exact run positions.

use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    rows: Vec<(String, i64)>,
    base: String,
    limit: i64,
}

pub(super) fn select(payload: &Value) -> Option<Value> {
    if payload.get("run_ids").is_some() {
        return worker_rows(payload);
    }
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

fn worker_rows(payload: &Value) -> Option<Value> {
    let runs = payload.get("run_ids")?.as_array()?;
    let rows = payload.get("row_ids")?.as_array()?;
    if payload.as_object()?.len() != 2
        || runs.is_empty()
        || runs.len() > rows.len()
        || rows.len() > 4096
    {
        return None;
    }
    let mut positions = HashMap::with_capacity(rows.len());
    for (index, row) in rows.iter().enumerate() {
        let id = row.as_str()?;
        if !(1..=96).contains(&id.len())
            || !id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._:-".contains(&c))
            || positions.insert(id, index).is_some()
        {
            return None;
        }
    }
    // Removing each match also declines duplicate registry keys. Python
    // resolves missing, ambiguous and restored sessions from the original rows.
    let mut indices = Vec::with_capacity(runs.len());
    for run in runs {
        indices.push(positions.remove(run.as_str()?)?);
    }
    Some(json!({"indices": indices}))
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
    fn maps_workers_in_registry_order_and_keeps_original_row_offsets() {
        let rows: Vec<_> = (0..4096).map(|n| format!("worker-{n}")).collect();
        let mut request = json!({"run_ids": ["worker-4095", "worker-0"], "row_ids": rows});
        assert_eq!(select(&request), Some(json!({"indices": [4095, 0]})));
        request["row_ids"]
            .as_array_mut()
            .unwrap()
            .push(json!("extra"));
        assert_eq!(select(&request), None);
    }

    #[test]
    fn declines_ambiguous_missing_or_unsupported_workers() {
        for request in [
            json!({"run_ids": ["a"], "row_ids": ["a", "a"]}),
            json!({"run_ids": ["a", "a"], "row_ids": ["a", "b"]}),
            json!({"run_ids": ["a"], "row_ids": ["b"]}),
            json!({"run_ids": ["a"], "row_ids": [null]}),
            json!({"run_ids": [""], "row_ids": [""]}),
            json!({"run_ids": ["two words"], "row_ids": ["two words"]}),
            json!({"run_ids": ["a"], "row_ids": ["a"], "extra": 1}),
        ] {
            assert_eq!(select(&request), None);
        }
    }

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
