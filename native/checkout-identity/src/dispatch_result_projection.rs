//! owner: prepared dispatch presentation; allowed imports: serde_json;
//! forbidden imports: worker execution, retry policy, filesystem and credentials;
//! callers/tests: completion probe and dispatch retry policy fixtures;
//! verification: offline parity fixtures and Rust formatting.

use serde_json::{json, Value};

pub(super) fn project(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "dispatch-packet-status" => packet_status(payload),
        "dispatch-recovery-message" => recovery_message(payload),
        "dispatch-preview-summary" => preview_summary(payload),
        _ => None,
    }
}

fn preview_summary(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 6 {
        return None;
    }
    let work_kind = payload.get("work_kind")?.as_str()?;
    let model = payload.get("codex_model")?.as_str()?;
    let effort = payload.get("reasoning_effort")?.as_str()?;
    let policy = payload.get("authoring_policy")?.as_str()?;
    let mode = payload.get("execution_mode")?.as_str()?;
    let reusable = payload.get("reusable")?.as_bool()?;
    if [work_kind, model, effort, policy, mode]
        .iter()
        .any(|field| field.is_empty() || field.len() > 96 || field.chars().any(char::is_control))
    {
        return None;
    }
    let summary = format!(
        "# Moru Core Codex Handoff\n\n\
         - Work kind: `{work_kind}`\n\
         - Codex model: `{model}`\n\
         - Reasoning effort: `{effort}`\n\
         - Authoring policy: `{policy}`\n\
         - Execution mode: `{mode}`\n\
         - Execution capsule reusable: `{reusable}`"
    );
    Some(json!({"summary": summary}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preview_summary_preserves_whitespace_and_declines_extra_payload() {
        let mut payload = json!({
            "work_kind": "implementation",
            "codex_model": "gpt-5.6-terra",
            "reasoning_effort": "medium",
            "authoring_policy": "code authoring allowed",
            "execution_mode": "child",
            "reusable": false,
        });
        assert_eq!(
            preview_summary(&payload),
            Some(json!({"summary": concat!(
                "# Moru Core Codex Handoff\n\n",
                "- Work kind: `implementation`\n",
                "- Codex model: `gpt-5.6-terra`\n",
                "- Reasoning effort: `medium`\n",
                "- Authoring policy: `code authoring allowed`\n",
                "- Execution mode: `child`\n",
                "- Execution capsule reusable: `false`",
            )}))
        );
        payload["selection_reason"] = json!("private");
        assert!(preview_summary(&payload).is_none());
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
