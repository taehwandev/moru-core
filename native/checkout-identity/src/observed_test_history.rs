//! Owner: latest observed test outcome and fresh passing selection.
//! Allowed: serde_json. Forbidden: reading command text, files, fingerprints, or evidence writes.
//! Callers/tests: observed test validation/promotion and test_observed_test_native_callers.
//! Verification: last current row wins; stale and all-failed remain distinct failures.
use serde_json::{json, Value};

pub(crate) fn decide(payload: &Value, promote: bool) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if rows.is_empty() || rows.len() > 32 {
        return None;
    }
    let mut latest = None;
    let mut any_pass = false;
    for (index, row) in rows.iter().enumerate() {
        let row = row.as_array()?;
        let [current, passed] = row.as_slice() else {
            return None;
        };
        let passed = passed.as_bool()?;
        any_pass |= passed;
        if current.as_bool()? {
            latest = Some((index, passed));
        }
    }
    if promote {
        let index = latest.filter(|(_, passed)| *passed).map(|(index, _)| index);
        return Some(json!({"index": index}));
    }
    Some(match latest {
        Some((index, true)) => json!({"status": "passed", "index": index}),
        Some((index, false)) => json!({"status": "failed", "index": index}),
        None if any_pass => json!({"status": "stale", "index": null}),
        None => json!({"status": "all_failed", "index": null}),
    })
}
