//! owner: prepared dispatch result presentation; allowed imports: serde_json;
//! forbidden imports: worker execution, retry policy, filesystem and credentials;
//! callers/tests: completion probe and dispatch retry policy fixtures;
//! verification: offline parity fixtures and Rust formatting.

use serde_json::{json, Value};

pub(super) fn project(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "dispatch-packet-status" => packet_status(payload),
        "dispatch-recovery-message" => recovery_message(payload),
        _ => None,
    }
}

fn recovery_message(payload: &Value) -> Option<Value> {
    let message = match payload.get("action")?.as_str()? {
        "correct_invocation_and_retry" => "Correct the reported arguments or working directory, then rerun the failed step; no framework edit is required.",
        "check_existing_auth" => "Check existing host authentication and session access before concluding credentials are missing; preserve credential-change approval.",
        "use_approved_permission_path" => "Reuse existing user authority and the native permission path; retry only after the actual permission condition changes.",
        "resolve_tool_path" => "Resolve the installed tool path or documented project setup, then rerun the failed step.",
        "honor_cancellation" => "Honor cancellation; do not relaunch the worker.",
        "observe_before_retry" => "Inspect existing work and reconcile external effects before resuming; do not replay the whole worker.",
        "wait_existing_execution" => "Read or wait on the existing execution handle; do not submit a duplicate turn.",
        "retry_budget_exhausted" => "Automatic retries are exhausted; diagnose or change the failed condition before another attempt.",
        _ => return None,
    };
    Some(json!({"message": message}))
}

fn packet_status(payload: &Value) -> Option<Value> {
    let status = payload.get("status")?.as_str()?;
    if !matches!(status, "ok" | "findings" | "blocked" | "needs_inspection") {
        return None;
    }
    let failed = payload.get("failed")?.as_bool()?;
    let malformed = payload.get("malformed")?.as_bool()?;
    let blocked = payload.get("blocked")?.as_bool()?;
    let status = if malformed {
        "needs_inspection"
    } else if failed || (status == "ok" && blocked) {
        "blocked"
    } else {
        status
    };
    Some(json!({"status": status}))
}
