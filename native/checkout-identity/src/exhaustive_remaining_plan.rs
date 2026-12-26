//! owner: select unexamined items and plan ordered record updates in one request.
//! allowed imports: serde_json, exhaustive_scope and exhaustive_record_policy.
//! forbidden imports: files, processes, environment and manifest writes.
//! callers/tests: completion_process and test_agent_exhaustive_record_policy_native.
//! verification: rustfmt and focused exhaustive record tests.

use super::{exhaustive_record_policy::ExhaustiveRecordPolicy, exhaustive_scope};
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let entries = payload.get("entries")?.as_array()?;
    let remaining = payload.get("remaining")?.as_str()?;
    if payload.as_object()?.len() != 4 || !matches!(remaining, "preserved" | "blocked") {
        return None;
    }
    let selected = exhaustive_scope::decide(
        "exhaustive-manifest-batch",
        &json!({"entries": entries, "limit": entries.len()}),
    )?;
    ExhaustiveRecordPolicy::probe(
        "exhaustive-record-policy",
        &json!({
            "kind": "plan_and_count",
            "explicit_items": payload.get("explicit_items")?,
            "status": payload.get("status")?,
            "remaining": remaining,
            "unexamined": selected.get("batch")?,
        }),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_duplicates_precede_remaining_in_manifest_order() {
        let mut input = json!({
            "entries": [["z","unexamined"],["b","blocked"],["x","unexamined"],["a","unexamined"]],
            "explicit_items": ["x","x"], "status": "verified_done", "remaining": "preserved"
        });
        assert_eq!(
            plan(&input).unwrap()["updates"],
            json!([
                ["x", "verified_done"],
                ["x", "verified_done"],
                ["z", "preserved"],
                ["a", "preserved"]
            ])
        );
        input["entries"][0][1] = json!(false);
        assert!(plan(&input).is_none());
    }
}
