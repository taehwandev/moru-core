//! owner: long-run snapshot projection; allowed imports: os_status_policy, os_status_cli_policy, serde_json;
//! forbidden imports: filesystem, subprocess, clock, environment;
//! callers/tests: agent-os-status.py, test_agent_os_status_policy_native.py;
//! verification: rustfmt and focused status policy tests.
use super::os_status_cli_policy::OsStatusCliPolicy;
use super::os_status_policy::OsStatusPolicy;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let observations = fields.get("rows")?.as_array()?;
    if fields.len() != 1 || !(1..=512).contains(&observations.len()) {
        return None;
    }
    let mut rows = Vec::with_capacity(observations.len());
    for observation in observations {
        let when = observation.get("when_iso")?.as_str()?;
        let row = OsStatusPolicy::probe("os-status-long-run-row", observation)?;
        rows.push(json!([when, row.get("line")?.as_str()?]));
    }
    OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({"kind": "long_runs_table_render", "rows": rows}),
    )
}
