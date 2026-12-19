//! owner: page verification effect-log counts; allowed imports: serde_json;
//! forbidden imports: filesystem, clock, network, and provider APIs;
//! callers/tests: page verifier effect logger and offline caller fixtures;
//! verification: fixed result buckets and failing identifiers in input order.

use serde_json::{json, Value};

pub(super) fn summarize(rows: &[Value]) -> Option<Value> {
    if rows.len() > 4096 {
        return None;
    }
    let compact = rows.len() > 1024 || rows.first().is_some_and(|row| !row.is_array());
    let mut counts = [0; 4];
    let mut failing = Vec::new();
    for (position, row) in rows.iter().enumerate() {
        // Positional rounds keep the original identifiers local, including duplicates.
        let (basis, id) = if compact {
            (row, None)
        } else {
            let [basis, id] = row.as_array()?.as_slice() else {
                return None;
            };
            (basis, Some(id))
        };
        if basis.is_null() {
            if id.is_some_and(|value| !value.is_null()) {
                return None;
            }
            counts[0] += 1;
            continue;
        }
        let index = match basis.as_str()? {
            "contradicted" => 1,
            "unverified" => 2,
            "unchecked" => 3,
            _ => return None,
        };
        failing.push(match id {
            Some(value) => json!(value.as_str()?),
            None => json!(position),
        });
        counts[index] += 1;
    }
    Some(json!({"counts": counts, "failing": failing}))
}

#[test]
fn positional_summaries_accept_small_rounds_but_never_mixed_shapes() {
    for rows in [json!([null, "unchecked"]), json!(["unverified", null])] {
        let result = summarize(rows.as_array().unwrap()).unwrap();
        assert_eq!(
            result["failing"],
            if rows[0].is_null() {
                json!([1])
            } else {
                json!([0])
            }
        );
    }
    for rows in [
        json!([null, ["unchecked", "x"]]),
        json!([[null, null], "unchecked"]),
    ] {
        assert!(summarize(rows.as_array().unwrap()).is_none());
    }
}

#[test]
fn large_rounds_keep_failure_positions_and_reject_unknown_bases() {
    let mut rows = vec![Value::Null; 4096];
    rows[1] = json!("unverified");
    rows[4095] = json!("unchecked");
    assert_eq!(
        summarize(&rows),
        Some(json!({"counts":[4094,0,1,1],"failing":[1,4095]}))
    );
    rows.push(Value::Null);
    assert_eq!(summarize(&rows), None);
    rows.pop();
    rows[0] = json!("pass");
    assert_eq!(summarize(&rows), None);
}
