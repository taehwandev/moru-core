//! owner: disclosure selection and all-unverified CLI decision;
//! allowed imports: serde_json; forbidden imports: I/O and provider APIs;
//! callers/tests: page verifier reporting and CLI, offline caller fixtures;
//! verification: bounded Boolean rows, ordered indices and explicit empty semantics.

use serde_json::{json, Value};

pub(super) fn plan(rows: &[Value]) -> Option<Value> {
    if rows.len() > 4096 {
        return None;
    }
    let mut indices = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let [failed, unverified] = row.as_array()?.as_slice() else {
            return None;
        };
        let failed = failed.as_bool()?;
        let unverified = unverified.as_bool()?;
        if failed && unverified {
            indices.push(index);
        }
    }
    let all_unverified = !rows.is_empty() && indices.len() == rows.len();
    Some(json!({"indices": indices, "all_unverified": all_unverified}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plans_ordered_disclosure_and_nonempty_total_failure() {
        for (rows, expected) in [
            (json!([]), json!({"indices": [], "all_unverified": false})),
            (
                json!([[true, true], [true, false], [false, true], [true, true]]),
                json!({"indices": [0, 3], "all_unverified": false}),
            ),
            (
                json!([[true, true]]),
                json!({"indices": [0], "all_unverified": true}),
            ),
        ] {
            assert_eq!(plan(rows.as_array().unwrap()), Some(expected));
        }
        assert!(plan(&[json!([false, 1])]).is_none());
        assert!(plan(&vec![json!([true, true]); 4097]).is_none());
    }
}
