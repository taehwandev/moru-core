//! owner: background worker runner failure projection; allowed imports: serde_json;
//! forbidden imports: clocks, environment, process control and filesystem;
//! callers/tests: completion_process, bg_worker, test_bg_worker_policy_native;
//! verification: focused worker tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 2 {
        return None;
    }
    let state = fields.get("state")?.as_str()?;
    let (summary, step) = match (fields.get("event")?.as_str()?, state) {
        ("launch_failed", "starting") => (
            "Unable to start background worker runner",
            "Failed to start",
        ),
        ("process_exited", "starting" | "running") => (
            "Background worker process exited unexpectedly",
            "Process exited unexpectedly",
        ),
        _ => return None,
    };
    Some(json!({"state": "failed", "summary": summary, "lastStep": step}))
}
