//! owner: dry-run archive hash batch planning; allowed imports: std, serde_json;
//! forbidden imports: filesystem, process, environment; callers/tests: completion_process,
//! test_agent_retire_archives_policy_native; verification: rustfmt and boundary tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let sizes = payload.get("sizes")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(4..=2048).contains(&sizes.len()) {
        return None;
    }
    let sizes = sizes
        .iter()
        .map(Value::as_u64)
        .collect::<Option<Vec<_>>>()?;
    let mut ends = Vec::new();
    let mut bytes = 0;
    let mut start = 0;
    for (index, &size) in sizes.iter().enumerate() {
        if size >= 65536 {
            if index > start {
                ends.push(index);
            }
            return Some(json!({"ends": ends}));
        }
        if index - start == 128 || bytes + size + 1 > 65536 {
            ends.push(index);
            start = index;
            bytes = 0;
        }
        bytes += size + 1;
    }
    ends.push(sizes.len());
    Some(json!({"ends": ends}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounds_and_invalid_inputs() {
        assert_eq!(
            plan(&json!({"sizes": vec![1; 129]})),
            Some(json!({"ends": [128, 129]}))
        );
        assert_eq!(
            plan(&json!({"sizes": [65535, 1, 65536, 1]})),
            Some(json!({"ends": [1, 2]}))
        );
        assert!(plan(&json!({"sizes": [65536, true, 1, 1]})).is_none());
        assert!(plan(&json!({"sizes": [1, 2, 3]})).is_none());
        assert!(plan(&json!({"sizes": vec![1; 2049]})).is_none());
    }
}
