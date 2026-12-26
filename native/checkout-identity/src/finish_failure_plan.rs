//! Owner: failed finish checkpoint ordering and CLI exit code.
//! Allowed imports: serde_json. Forbidden imports: filesystem, process, environment.
//! Callers/tests: agent-finish-check and test_agent_finish_skill_followup.
//! Verification: preserve duplicates, terminal finish checkpoint and pending exit.
use serde_json::{json, Value};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let pending = fields.get("pending_closeout")?.as_bool()?;
    let missed = fields.get("missed")?.as_array()?;
    let rejected = fields.get("rejected")?.as_array()?;
    if fields.len() != 3 || missed.len() + rejected.len() > 512 {
        return None;
    }
    let mut checkpoints = Vec::new();
    for gate in missed.iter().chain(rejected) {
        checkpoints.push(gate.as_str()?);
    }
    checkpoints.push("finish");
    let exit_code = if pending { 3 } else { 1 };
    Some(json!({"exit_code": exit_code, "checkpoints": checkpoints}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_order_and_declines_invalid_inputs() {
        let mut input = json!({"pending_closeout":true,"missed":["a"],"rejected":["b","a"]});
        assert_eq!(
            probe(&input),
            Some(json!({"exit_code":3,"checkpoints":["a","b","a","finish"]}))
        );
        input["pending_closeout"] = json!(1);
        assert_eq!(probe(&input), None);
        input["pending_closeout"] = json!(false);
        input["rejected"] = json!([null]);
        assert_eq!(probe(&input), None);
        assert_eq!(
            probe(&json!({"pending_closeout":false,"missed":[],"rejected":[]})),
            Some(json!({"exit_code":1,"checkpoints":["finish"]}))
        );
    }
}
