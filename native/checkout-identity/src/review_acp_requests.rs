//! owner: ACP review setup request sequence and fixed parameters.
//! allowed imports: serde_json.
//! forbidden imports: session identity, filesystem, subprocesses and transport.
//! callers/tests: completion_process, agent_review_acp, test_agent_review_acp_policy_native.
//! verification: focused ACP policy and synthetic protocol tests, rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn plan(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 1 {
        return None;
    }
    let resume = input.get("resume")?.as_bool()?;
    let mut requests = vec![
        json!({"id":1, "method":"initialize",
               "params":{"protocolVersion":1, "clientCapabilities":{}}}),
        json!({"id":2, "method":if resume { "session/load" } else { "session/new" },
               "params":{"mcpServers":[]}}),
    ];
    if !resume {
        requests.push(json!({"id":3, "method":"session/set_mode", "params":{"modeId":"plan"}}));
    }
    Some(json!({"requests": requests}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn observation_never_creates_or_changes_a_session() {
        let resume = plan(&json!({"resume":true})).unwrap();
        assert_eq!(resume["requests"].as_array().unwrap().len(), 2);
        assert_eq!(resume["requests"][1]["method"], "session/load");
        let fresh = plan(&json!({"resume":false})).unwrap();
        assert_eq!(fresh["requests"][1]["method"], "session/new");
        assert_eq!(fresh["requests"][2]["params"]["modeId"], "plan");
        assert_eq!(plan(&json!({"resume":1})), None);
        assert_eq!(plan(&json!({"resume":true,"prompt":"unexpected"})), None);
    }
}
