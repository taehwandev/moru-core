//! owner: preflight gate and exit decisions; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, network, subprocesses;
//! callers/tests: agent-preflight.py, test_agent_preflight_native.py;
//! verification: rustfmt and offline preflight tests.
use serde_json::{json, Value};

pub(super) fn decide(payload: &Value) -> Option<Value> {
    let failed = payload.get("failed")?.as_bool()?;
    let routed = payload.get("routed")?.as_bool()?;
    let accepted = routed && !failed;
    Some(json!({
        "initialize_gate": accepted,
        "update_label": accepted,
        "exit_code": if failed { 1 } else { 0 },
    }))
}
