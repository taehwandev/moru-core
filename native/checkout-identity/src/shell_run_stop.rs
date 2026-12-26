//! owner: tracked shell stop admission and denial precedence.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, environment, process control and writes.
//! callers/tests: completion_process, agent_shell_run, test_agent_shell_run_policy_native.
//! verification: focused shell runner tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn decide(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 4 {
        return None;
    }
    let valid = fields.get("valid_owner")?.as_bool()?;
    let matches_owner = fields.get("matches_owner")?.as_bool()?;
    let state = fields.get("state")?.as_str()?;
    let supported = fields.get("supported")?.as_bool()?;
    let action = if !valid {
        "invalid_owner"
    } else if !matches_owner {
        "foreign_owner"
    } else if !matches!(state, "starting" | "running") {
        "finished"
    } else if !supported {
        "unsupported"
    } else {
        "stop"
    };
    Some(json!({"action": action}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ownership_precedes_terminal_and_control_checks() {
        for (valid, same, state, control, action) in [
            (false, false, "", false, "invalid_owner"),
            (true, false, "", true, "foreign_owner"),
            (true, true, "", false, "finished"),
            (true, true, "starting", false, "unsupported"),
            (true, true, "running", true, "stop"),
        ] {
            let input = json!({
                "valid_owner":valid, "matches_owner":same, "state":state, "supported":control
            });
            assert_eq!(decide(&input), Some(json!({"action":action})));
        }
    }
}
