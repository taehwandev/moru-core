//! Owner: HQ delegation status selection over Python-prepared facts.
//! Allowed imports: serde_json. Forbidden imports: filesystem and state mutation.
//! Callers/tests: CompletionProcess and the live delegation status fixtures.
//! Verification: first present record wins, including records for another inbox.
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 1 {
        return None;
    }
    // Each row contains the done, processed, and request matches in that order.
    // Null means absent or empty, so false still stops the precedence search.
    let rows: Vec<[Option<bool>; 3]> = serde_json::from_value(fields.get("rows")?.clone()).ok()?;
    let indices: Vec<_> = rows
        .iter()
        .enumerate()
        .filter_map(|(index, row)| (row.iter().flatten().next() == Some(&true)).then_some(index))
        .collect();
    Some(json!({"indices": indices}))
}
