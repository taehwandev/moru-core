//! owner: classify admitted Claude and Codex Stop packets after exhaustive scope;
//! allowed imports: serde_json; forbidden imports: filesystem, permission checks and writes;
//! callers/tests: completion_process, agent_stop_continuation, test_agent_stop_continuation;
//! verification: active phases, placeholder objectives and coverage fallback.
use serde_json::{json, Value};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let phase = fields.get("phase")?.as_str()?;
    let command = fields.get("command")?.as_str()?;
    let remaining = fields.get("remaining")?.as_bool()?;
    let criteria = fields.get("criteria")?.as_bool()?;
    let objective = match fields.get("objective")? {
        Value::Null => "",
        value => value.as_str()?,
    };
    if fields.len() != 5 || phase.len() > 64 || command.len() > 128 || objective.len() > 4096 {
        return None;
    }
    let action = if !matches!(phase, "scoped" | "acting" | "verifying" | "reviewing") {
        "stop"
    } else if remaining {
        "continue"
    } else if !criteria
        && !matches!(command, "commit" | "small-change" | "writing" | "editorial")
        && (objective.is_empty() || objective == format!("{command} workflow"))
    {
        "reconcile"
    } else {
        "coverage"
    };
    Some(json!({"action": action}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn phase_precedes_remaining_and_exact_placeholder() {
        let mut args = json!({"phase":"acting","remaining":false,"criteria":false,
            "command":"task","objective":"task workflow"});
        for (field, value, action) in [
            ("phase", json!("reviewing"), "reconcile"),
            ("command", json!("writing"), "coverage"),
            ("objective", Value::Null, "coverage"),
            ("command", json!("task"), "reconcile"),
            ("criteria", json!(true), "coverage"),
            ("remaining", json!(true), "continue"),
            ("phase", json!("blocked"), "stop"),
        ] {
            args[field] = value;
            assert_eq!(probe(&args), Some(json!({"action":action})));
        }
        args["remaining"] = json!(1);
        assert!(probe(&args).is_none());
    }
}
