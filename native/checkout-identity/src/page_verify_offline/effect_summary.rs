//! owner: page verification effect-log counts; allowed imports: serde_json;
//! forbidden imports: filesystem, clock, network, and provider APIs;
//! callers/tests: page verifier effect logger and offline caller fixtures;
//! verification: fixed result buckets and failing identifiers in input order.

use serde_json::{json, Value};

pub(super) fn summarize(rows: &[Value]) -> Option<Value> {
    if rows.len() > 1024 {
        return None;
    }
    let mut counts = [0; 4];
    let mut failing = Vec::new();
    for row in rows {
        let [basis, id] = row.as_array()?.as_slice() else {
            return None;
        };
        let index = match (basis, id) {
            (Value::Null, Value::Null) => 0,
            (Value::String(basis), Value::String(id)) => {
                let index = match basis.as_str() {
                    "contradicted" => 1,
                    "unverified" => 2,
                    "unchecked" => 3,
                    _ => return None,
                };
                failing.push(id);
                index
            }
            _ => return None,
        };
        counts[index] += 1;
    }
    Some(json!({"counts": counts, "failing": failing}))
}
