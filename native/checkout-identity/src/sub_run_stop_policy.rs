//! owner: sub-run requesting session and tracked shell stop eligibility.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, environment, processes and control writes.
//! callers/tests: completion_process, agent_sub_run, test_agent_sub_run_policy_native.
//! verification: focused sub-run policy tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn decide(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let bound = fields.get("bound")?.as_bool()?;
    let eligible = match fields.get("kind")?.as_str()? {
        "owner" => fields.get("valid_session")?.as_bool()? && bound,
        "shell" => {
            let state = fields.get("state")?.as_str()?;
            bound && matches!(state, "starting" | "running")
        }
        _ => return None,
    };
    Some(json!({"eligible": eligible}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_binding_and_live_state_or_valid_session() {
        for bound in [false, true] {
            for state in ["starting", "running", "stopped", ""] {
                let request = json!({"kind":"shell", "bound":bound, "state":state});
                assert_eq!(
                    decide(&request),
                    Some(json!({"eligible":bound && (state == "starting" || state == "running")}))
                );
            }
            for valid in [false, true] {
                let request = json!({"kind":"owner", "bound":bound, "valid_session":valid});
                assert_eq!(decide(&request), Some(json!({"eligible":bound && valid})));
            }
        }
        assert_eq!(
            decide(&json!({"kind":"owner","bound":1,"valid_session":true})),
            None
        );
    }
}
