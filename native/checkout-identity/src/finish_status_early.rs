//! owner: finish status responses before registry lookup;
//! allowed imports: serde_json, finish_status_policy;
//! forbidden imports: filesystem, process, environment, lifecycle writes;
//! callers/tests: agent_finish_status.py, test_agent_finish_status_policy_native.py;
//! verification: rustfmt and focused finish status tests.
use super::finish_status_policy::FinishStatusPolicy;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let selection = FinishStatusPolicy::probe("finish-status-select-run", payload)?;
    if selection.get("proceed")?.as_bool()? {
        return None;
    }
    let status = selection.get("early_status")?.as_str()?;
    if !matches!(status, "unavailable" | "unverified" | "invalid_run_id") {
        return None;
    }
    Some(json!({
        "run_id": selection.get("target_run_id")?,
        "finish_verified": false,
        "finish_status": status,
        "vibeguard_overall": null,
        "remaining_gates": [],
        "recorded_at": null,
        "evidence_path": null
    }))
}
