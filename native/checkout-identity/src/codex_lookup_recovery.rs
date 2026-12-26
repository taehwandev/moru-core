//! owner: operator-review lookup bundle advisory after shell syntax checks.
//! allowed imports: serde_json and std; forbidden imports: shell, filesystem, state and approvals.
//! callers/tests: completion_process and test_codex_operator_review.
//! verification: focused Python policy tests and rustfmt.

use serde_json::{json, Value};

const NOTICE: &str = concat!(
    "No new operator decision is needed: submit separate, independently gated tool calls. ",
    "Follow Codex session lookup recovery; do not retry the rejected bundle."
);

pub(super) fn advisory(payload: &Value) -> Option<Value> {
    let kinds = payload.get("kinds")?.as_array()?;
    if payload.as_object()?.len() != 1 || kinds.len() > 256 {
        return None;
    }
    let mut recover = kinds.len() >= 2;
    for kind in kinds {
        match kind.as_str()? {
            "read_only" | "spill_label" => {}
            "other" => recover = false,
            _ => return None,
        }
    }
    Some(json!({"message": if recover { NOTICE } else { "" }}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_known_lookup_bundles_get_the_notice() {
        let plan = |kinds: Value| advisory(&json!({"kinds": kinds}));
        assert_eq!(
            plan(json!(["spill_label", "read_only"])),
            Some(json!({"message": NOTICE}))
        );
        for kinds in [json!(["read_only"]), json!(["read_only", "other"])] {
            assert_eq!(plan(kinds), Some(json!({"message": ""})));
        }
        assert!(plan(json!(["read_only", true])).is_none());
        assert!(plan(json!(["read_only", "unknown"])).is_none());
    }
}
