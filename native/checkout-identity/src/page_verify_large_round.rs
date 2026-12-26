//! owner: large round disclosure and exit policy; allowed imports: serde_json;
//! forbidden imports: filesystem, network, subprocesses; callers/tests: completion_process,
//! test_page_verify_policy_native; verification: rustfmt and offline page verification tests.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let codes = payload.get("codes")?.as_str()?;
    if payload.as_object()?.len() != 1 || !(4097..=16384).contains(&codes.len()) {
        return None;
    }
    let mut indices = Vec::new();
    let mut failed = false;
    for (index, code) in codes.bytes().enumerate() {
        match code {
            b'-' => (),
            b'B' => failed = true,
            b'U' | b'O' => {
                indices.push(index);
                failed |= code == b'O';
            }
            _ => return None,
        }
    }
    failed |= indices.len() == codes.len();
    Some(json!({"indices": indices, "failed": failed}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn observer_blocks_and_ordinary_unknown_only_blocks_if_unanimous() {
        let prefix = "-".repeat(4096);
        for (suffix, failed) in [("U", false), ("O", true)] {
            assert_eq!(
                plan(&json!({"codes": format!("{prefix}{suffix}")})),
                Some(json!({"indices":[4096],"failed":failed}))
            );
        }
        assert_eq!(
            plan(&json!({"codes":"U".repeat(4097)})).unwrap()["failed"],
            true
        );
        assert!(plan(&json!({"codes":"?".repeat(4097)})).is_none());
    }
}
