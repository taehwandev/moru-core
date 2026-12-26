//! owner: device MCP post-install registration and verified result projection;
//! allowed imports: serde_json; forbidden imports: filesystem, environment, process;
//! callers/tests: device_mcp.py, test_device_mcp_policy_native.py;
//! verification: rustfmt and mocked device MCP tests.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let runtime = payload.get("runtime")?.as_str()?;
    if payload.as_object()?.len() != 2 || !matches!(runtime, "codex" | "claude") {
        return None;
    }
    let state = payload.get("registration")?.as_str()?;
    let action = match state {
        "registered" => "verify",
        "missing_registration" => "register",
        "missing_runtime" | "registration_conflict" => {
            return Some(json!({"action": "block", "error": state}));
        }
        _ => return None,
    };
    Some(json!({
        "action": action,
        "on_ready": {
            "status": "ready", "changed": true, "runtime": runtime,
            "next": "Reconnect the host MCP client, then verify device evidence."
        }
    }))
}
