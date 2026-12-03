//! owner: prepared Figma asset prefix; allowed imports: serde_json;
//! forbidden imports: render I/O; callers/tests: extraction rows dispatch
//! and inline fixtures; verification: Python slice parity.
use serde_json::{json, Value};

pub(super) fn retained_prefix(input: &Value) -> Option<Value> {
    let [count, cap] = input.as_array()?.as_slice() else {
        return None;
    };
    let count = count.as_u64()?;
    let retained = if cap.is_null() {
        count
    } else {
        let cap = cap.as_i64()?;
        if cap < 0 {
            count.saturating_sub(cap.unsigned_abs())
        } else {
            count.min(cap as u64)
        }
    };
    Some(json!([retained]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_positive_zero_negative_and_uncapped_slices() {
        for (cap, retained) in [
            (json!(null), 4),
            (json!(8), 4),
            (json!(4), 4),
            (json!(2), 2),
            (json!(0), 0),
            (json!(-1), 3),
            (json!(i64::MIN), 0),
        ] {
            assert_eq!(retained_prefix(&json!([4, cap])), Some(json!([retained])));
        }
        assert_eq!(retained_prefix(&json!([0, null])), Some(json!([0])));
    }
}
