//! Owner: decide whether observed test evidence still covers the requested targets.
//! Allowed imports: serde_json. Forbidden imports: files, environment, processes.
//! Callers/tests: agent-finish-check and test_agent_finish_admission_native.
//! Verification: completed and pending batches, inconsistent inputs, exact diagnostic.
use serde_json::{json, Value};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 2 {
        return None;
    }
    let count = fields.get("count")?.as_u64()?;
    let first = fields.get("first")?;
    if count == 0 {
        return first
            .is_null()
            .then(|| json!({"withdraw": false, "failure": null}));
    }
    let first = first.as_str()?;
    let failure = format!(
        "tests verification has {count} pending targets; run the next verification batch (first: {first})"
    );
    Some(json!({"withdraw": true, "failure": failure}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_consistent_batch_metadata() {
        assert_eq!(
            probe(&json!({"count":0,"first":null})),
            Some(json!({"withdraw":false,"failure":null}))
        );
        assert_eq!(
            probe(&json!({"count":2,"first":"a"})),
            Some(json!({
                "withdraw":true,"failure":"tests verification has 2 pending targets; run the next verification batch (first: a)"
            }))
        );
        for input in [
            json!({"count":0,"first":"a"}),
            json!({"count":1,"first":null}),
            json!({"count":false,"first":null}),
            json!({"count":0,"first":null,"extra":true}),
        ] {
            assert_eq!(probe(&input), None);
        }
    }
}
