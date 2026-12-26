//! owner: entry text and exit status projection; allowed imports: local_report_text, agent_entry_cli_policy, serde_json;
//! forbidden imports: filesystem, subprocesses, environment;
//! callers/tests: agent-entry.py, test_agent_entry_phase2_native.py;
//! verification: rustfmt and focused project entry tests.
use super::agent_entry_cli_policy::AgentEntryCliPolicy;
use super::local_report_text;
use serde_json::{json, Value};

pub(super) fn project(manifest: &Value) -> Option<Value> {
    let report = local_report_text::agent_entry(manifest)?;
    let text = report.get("text")?.as_str()?;
    let plan = AgentEntryCliPolicy::probe(&json!({
        "mode": "exit_and_output_plan",
        "format": "text",
        "status": manifest.get("status")?,
        "runtime": manifest.get("runtime")?,
        "selected_path": manifest.get("selected_project").and_then(|p| p.get("path")),
        "native_report_text": text,
    }))?;
    if !plan.get("use_native_text")?.as_bool()? {
        return None;
    }
    Some(json!({"text": text, "exit_code": plan.get("exit_code")?}))
}
