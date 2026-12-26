//! owner: page verification round totals and failing positions; allowed imports: serde_json;
//! forbidden imports: network, browser, filesystem, subprocesses, environment;
//! callers/tests: completion_process, test_page_verify_native_callers;
//! verification: rustfmt and offline outcome fixtures.

use serde_json::{json, Value};

pub(super) fn summarize(payload: &Value) -> Option<Value> {
    let outcomes = payload.get("outcomes")?.as_str()?;
    if payload.as_object()?.len() != 1 || !(1..=4096).contains(&outcomes.len()) {
        return None;
    }
    let mut counts = [0usize; 4];
    let mut failing = Vec::new();
    for (index, code) in outcomes.bytes().enumerate() {
        let bucket = match code {
            b'P' => 0, // pass
            b'C' => 1, // contradicted
            b'U' => 2, // unverified
            b'X' => 3, // unchecked
            _ => return None,
        };
        counts[bucket] += 1;
        if bucket != 0 {
            failing.push(index);
        }
    }
    Some(json!({"counts": counts, "failing": failing}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_positions_and_declines_unknown_categories() {
        assert_eq!(
            summarize(&json!({"outcomes":"CPUXP"})),
            Some(json!({"counts":[2,1,1,1],"failing":[0,2,3]}))
        );
        for codes in [String::new(), "P?".to_owned(), "P".repeat(4097)] {
            assert!(summarize(&json!({"outcomes":codes})).is_none());
        }
        assert!(summarize(&json!({"outcomes":"P","extra":true})).is_none());
    }
}
