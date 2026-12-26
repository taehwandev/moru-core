//! Owner: closeout skill follow-up failure projection.
//! Allowed imports: serde_json. Forbidden imports: filesystem, environment, process.
//! Callers/tests: agent-finish-check and test_agent_finish_skill_followup.
//! Verification: missing state blocks closeout and pending indexes retain order.
use serde_json::{json, Value};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 1 {
        return None;
    }
    let (count, unavailable) = match fields.get("pending_count")? {
        Value::Null => (1, true),
        value => (value.as_u64()?, false),
    };
    if count > 512 {
        return None;
    }
    let signals = (0..count).map(|index| json!({
        "gate": "skill learning follow-up", "signal": "FAIL", "status": "failed",
        "evidence": if unavailable { json!("skill follow-up state unavailable") } else { json!(index) }
    })).collect::<Vec<_>>();
    Some(json!({"signals": signals}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distinguishes_missing_state_from_empty_and_declines_bad_counts() {
        let missing = probe(&json!({"pending_count":null})).unwrap();
        assert_eq!(
            missing["signals"][0]["evidence"],
            "skill follow-up state unavailable"
        );
        assert_eq!(
            probe(&json!({"pending_count":0})),
            Some(json!({"signals":[]}))
        );
        let blocked = probe(&json!({"pending_count":2})).unwrap();
        assert_eq!(blocked["signals"][1]["evidence"], 1);
        assert_eq!(blocked["signals"][0]["signal"], "FAIL");
        for count in [json!(false), json!(-1), json!(513)] {
            assert_eq!(probe(&json!({"pending_count":count})), None);
        }
    }
}
