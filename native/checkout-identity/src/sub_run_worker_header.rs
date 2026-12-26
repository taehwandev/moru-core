//! owner: session-bound sub-run header projection;
//! allowed imports: serde_json, sub_run_worker_guidance;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agent_sub_run_preflight.py, test_agent_sub_run_preflight.py;
//! verification: rustfmt and focused preflight tests.
use super::sub_run_worker_guidance;
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let mut result = sub_run_worker_guidance::select(payload)?;
    let cwd = if payload.get("separate")?.as_bool()? {
        "{workDir}"
    } else {
        "target repo"
    };
    let mut header = format!(
        "[Moru Sub-Run Preflight]\n- Target repo: {{targetRepo}}\n- cwd: {cwd}\n- Run: {{coreRunId}}\n- Evidence: {{evidencePath}}\n- Session: {{sessionId}}"
    );
    if payload.get("rebind")?.as_bool()? {
        header.push_str(" (placeholder; first hook binds your session)");
    }
    header.push_str("\n- Approved effect: {approvedEffect} (no escalation without approval)");
    if payload.get("raw_agents")?.as_bool()? {
        header.push_str("\n- Raw agent CLIs: allowed for this run (owner-approved)");
    }
    result["header"] = json!(header);
    Some(result)
}
