//! owner: offline observer failure recognition; allowed imports: typed JSON;
//! forbidden imports: browser, provider, subprocess, filesystem and network I/O;
//! callers/tests: page CLI and AGY stop-run reporting via observer_error_reason;
//! verification: first unverified observer failure wins, with Python fallback for other types.

use serde_json::Value;

pub(super) fn probe(input: &super::Row) -> Option<Value> {
    if let Some(signals) = input.get("signals") {
        return first_failure(signals.as_array()?);
    }
    let detail = reason(input.get("results")?.as_array()?)?;
    Some(serde_json::json!({"reason":detail}))
}

fn first_failure(signals: &[Value]) -> Option<Value> {
    if !(1..=4096).contains(&signals.len()) {
        return None;
    }
    let mut first = signals.len();
    for (i, row) in signals.iter().enumerate() {
        let [failed, unverified, marked]: [bool; 3] = serde_json::from_value(row.clone()).ok()?;
        if failed && unverified && marked {
            first = first.min(i);
        }
    }
    Some(serde_json::json!({"index":first}))
}

#[test]
fn signal_selection_validates_even_after_a_match() {
    use serde_json::json;
    let mut rows = vec![json!([true, false, true]), json!([false, true, true])];
    assert_eq!(first_failure(&rows), Some(json!({"index":2})));
    rows.extend([json!([true, true, true]), json!([true, true, true])]);
    assert_eq!(first_failure(&rows), Some(json!({"index":2})));
    rows.push(json!([true, true, 1]));
    assert_eq!(first_failure(&rows), None);
}

fn reason(results: &[Value]) -> Option<&str> {
    for result in results {
        let row = result.as_object()?;
        if row.get("verdict").and_then(Value::as_str) != Some("fail")
            || row.get("basis").and_then(Value::as_str) != Some("unverified")
        {
            continue;
        }
        if let Some(value) = row.get("reason").filter(|value| !value.is_null()) {
            let reason = value.as_str()?;
            if reason.contains("observer failed:") {
                return Some(reason);
            }
        }
    }
    Some("")
}
