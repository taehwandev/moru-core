//! owner: pre-write gate batch validation routing; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses, network;
//! callers/tests: agent_hook_gate_records.py, test_agent_hook_gate_records.py;
//! verification: rustfmt and gate record tests.
use serde_json::{json, Value};

pub(super) fn routes(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    let mut routes = Vec::with_capacity(rows.len());
    for row in rows {
        let gate = row.get("gate")?.as_str()?;
        let status = row.get("status")?.as_str()?;
        routes.push(match (status, gate) {
            ("SUCCESS", "documentation") => "documentation",
            (
                "SUCCESS",
                "multi-agent split decision"
                | "roles"
                | "write scopes"
                | "agent briefs"
                | "integration review",
            ) => "delegation",
            ("SUCCESS", _) => "standard",
            _ => "skip",
        });
    }
    Some(json!({"routes": routes}))
}
