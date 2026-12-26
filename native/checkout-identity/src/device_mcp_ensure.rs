//! owner: device MCP ensure admission; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses, network;
//! callers/tests: device_mcp.py, test_device_mcp_policy_native.py;
//! verification: rustfmt and device MCP policy tests.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let runtime = payload.get("runtime")?.as_str()?;
    if !matches!(runtime, "claude" | "codex") {
        return None;
    }
    let state = payload.get("state")?.as_str()?;
    Some(match state {
        "ready" => json!({"action": "return", "result": {
            "status": "ready", "changed": false, "runtime": runtime
        }}),
        "missing_runtime" | "registration_conflict" => json!({"action": "block", "error": state}),
        "missing_checkout" | "missing_installation" | "missing_registration" => {
            json!({"action": "setup"})
        }
        _ => return None,
    })
}
