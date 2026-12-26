//! owner: worker IPC event and state routing; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocesses, network;
//! callers/tests: agent_ipc.py, test_agent_os_watchdog_phase2_native.py;
//! verification: rustfmt and focused IPC tests.

use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    let mut routes = json!({});
    for action in payload.get("actions")?.as_array()? {
        let name = action.as_str()?;
        let state = match name {
            "heartbeat" => "running",
            "result" => "completed",
            "failure" => "failed",
            "partial" => "paused",
            _ => return None,
        };
        routes[name] = json!([format!("worker.{name}"), state]);
    }
    Some(json!({"routes": routes}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn partial_is_paused_and_unknown_actions_decline_the_batch() {
        assert_eq!(
            project(&json!({"actions":["partial"]})),
            Some(json!({"routes":{"partial":["worker.partial","paused"]}}))
        );
        assert!(project(&json!({"actions":["result","unknown"]})).is_none());
    }
}
