//! owner: lesson fallback merge timeline; allowed imports: serde_json;
//! forbidden imports: filesystem, clocks, locks and write operations;
//! callers/tests: lessons-compact.py, test_lessons_compact_policy_native;
//! verification: focused lesson tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let rows = fields.get("times")?.as_array()?;
    if fields.len() != 1 || !(2..=4096).contains(&rows.len()) {
        return None;
    }
    let mut times = Vec::with_capacity(rows.len());
    for row in rows {
        let [created, first, last] = row.as_array()?.as_slice() else {
            return None;
        };
        times.push((created.as_str()?, first.as_str()?, last.as_str()?));
    }
    // Stable lexical order makes the last input win equal creation times.
    let mut order: Vec<_> = (0..times.len()).collect();
    order.sort_by_key(|&index| times[index].0);
    Some(json!({
        "order": order,
        "first": times.iter().map(|row| row.1).min()?,
        "last": times.iter().map(|row| row.2).max()?,
    }))
}
