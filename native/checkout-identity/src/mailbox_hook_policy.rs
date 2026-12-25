//! owner: MailboxHookPolicy; allowed imports: serde_json, crate::statusline::Renderer;
//! forbidden imports: filesystem reads/writes, network, subprocesses, locks, environment, or clocks;
//! callers/tests: scripts/agent_mailbox_hook.py, scripts/agent_mailbox_task.py, mailbox_hook_policy_tests.rs, test_agent_mailbox_hook_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_mailbox_hook_policy_native tests.test_agent_mailbox_delivery tests.test_agent_mailbox_task.

use crate::statusline::Renderer;
use serde_json::{json, Value};

const MAX_TASK_QUEUE: u64 = 64;

pub(super) struct MailboxHookPolicy;

impl MailboxHookPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "mailbox-hook-cli-policy" => cli_policy(payload),
            "mailbox-hook-output-policy" => output_policy(payload),
            "mailbox-hook-task-policy" => task_policy(payload),
            _ => None,
        }
    }
}

fn valid_runtime(runtime: &str) -> bool {
    matches!(runtime, "claude" | "codex" | "antigravity" | "grok")
}

fn valid_message_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn opt_str<'a>(obj: &'a serde_json::Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(v) => Some(Some(v.as_str()?)),
    }
}

fn cli_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "task_cli" => {
            let command = obj.get("command")?.as_str()?;
            let runtime = obj.get("runtime")?.as_str()?;
            if !valid_runtime(runtime) {
                return None;
            }
            if matches!(command, "deliver" | "ack") {
                return Some(json!({"action": "run_hook", "error": Value::Null}));
            }
            if !matches!(command, "authorize-task" | "pause-tasks" | "complete-task") {
                return None;
            }
            let identity_runtime = opt_str(obj, "identity_runtime")?;
            let has_project = obj.get("has_project")?.as_bool()?;
            let has_evidence = obj.get("has_evidence")?.as_bool()?;
            let message_id = opt_str(obj, "message_id")?.unwrap_or("");
            if !has_project || identity_runtime != Some(runtime) {
                return Some(json!({
                    "action": "error",
                    "error": "task decisions require the bound runtime session and project",
                }));
            }
            if command == "authorize-task" && (!has_evidence || message_id.is_empty()) {
                return Some(json!({
                    "action": "error",
                    "error": "authorize-task needs --evidence and --message-id",
                }));
            }
            if command == "complete-task" && message_id.is_empty() {
                return Some(json!({
                    "action": "error",
                    "error": "complete-task needs --message-id",
                }));
            }
            Some(json!({"action": "run_task", "error": Value::Null}))
        }
        "delivery_gate" => {
            let action = obj.get("action")?.as_str()?;
            let runtime = obj.get("runtime")?.as_str()?;
            let session_id = Renderer::strip(opt_str(obj, "session_id")?.unwrap_or(""));
            let has_project = obj.get("has_project")?.as_bool()?;
            let rejected_until = obj.get("rejected_until")?.as_f64()?;
            let now = obj.get("now")?.as_f64()?;
            if !rejected_until.is_finite() || !now.is_finite() || rejected_until < 0.0 {
                return None;
            }
            let hook_event = opt_str(obj, "hook_event_name")?;
            if !valid_runtime(runtime) || session_id.is_empty() || !has_project {
                return Some(json!({
                    "proceed": false,
                    "mode": "noop",
                    "check_idle": false,
                    "allow_codex_lead": false,
                }));
            }
            match action {
                "deliver" => {
                    if runtime == "claude" && rejected_until > now {
                        return Some(json!({
                            "proceed": false,
                            "mode": "quota_blocked",
                            "check_idle": false,
                            "allow_codex_lead": false,
                        }));
                    }
                    let retry = runtime == "claude" && rejected_until > 0.0;
                    let check_idle =
                        runtime == "claude" && !retry && hook_event == Some("UserPromptSubmit");
                    Some(json!({
                        "proceed": true,
                        "mode": if retry { "retry_rejected" } else { "acknowledge" },
                        "check_idle": check_idle,
                        "allow_codex_lead": runtime == "codex",
                    }))
                }
                "ack" => {
                    let retry = runtime == "claude" && rejected_until > 0.0;
                    Some(json!({
                        "proceed": true,
                        "mode": if retry { "retry_rejected" } else { "acknowledge" },
                        "check_idle": false,
                        "allow_codex_lead": false,
                    }))
                }
                "stop_targeted" => {
                    if runtime == "claude" && rejected_until > 0.0 {
                        return Some(json!({
                            "proceed": false,
                            "mode": "quota_blocked",
                            "check_idle": false,
                            "allow_codex_lead": false,
                        }));
                    }
                    Some(json!({
                        "proceed": true,
                        "mode": "claim_targeted",
                        "check_idle": false,
                        "allow_codex_lead": false,
                    }))
                }
                _ => None,
            }
        }
        _ => None,
    }
}

fn output_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "assemble_output" => {
            let guidance = obj.get("guidance")?.as_str()?;
            let lead_text = obj.get("lead_text")?.as_str()?;
            let mailbox_context = obj.get("mailbox_context")?.as_str()?;
            let mut blocks = Vec::with_capacity(3);
            if !guidance.is_empty() {
                blocks.push(guidance);
            }
            if !lead_text.is_empty() {
                blocks.push(lead_text);
            }
            if !mailbox_context.is_empty() {
                blocks.push(mailbox_context);
            }
            if blocks.is_empty() {
                return Some(json!({"emit": false, "output": Value::Null}));
            }
            Some(json!({
                "emit": true,
                "output": {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": blocks.join("\n\n"),
                    }
                },
            }))
        }
        "codex_prompt" => {
            let mut chosen = "";
            for key in ["prompt", "user_prompt", "userPrompt"] {
                if let Some(val) = opt_str(obj, key)? {
                    if !val.is_empty() {
                        chosen = val;
                        break;
                    }
                }
            }
            Some(json!({"prompt": chosen}))
        }
        _ => None,
    }
}

fn task_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "authorize_admit" => {
            let message_id = obj.get("message_id")?.as_str()?;
            if !valid_message_id(message_id) {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "invalid task message id",
                }));
            }
            let has_previous = obj.get("has_previous")?.as_bool()?;
            let same_identity = obj.get("same_identity")?.as_bool()?;
            let previous_status = opt_str(obj, "previous_status")?;
            let queue_count = obj.get("queue_count")?.as_u64()?;
            let has_pending_packet = obj.get("has_pending_packet")?.as_bool()?;
            let leased_elsewhere = obj.get("leased_elsewhere")?.as_bool()?;
            if (!has_previous && queue_count >= MAX_TASK_QUEUE)
                || (has_previous && (!same_identity || previous_status != Some("paused")))
            {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "task already registered or task queue limit reached",
                }));
            }
            if !has_pending_packet {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "execution-bound task message is missing",
                }));
            }
            if leased_elsewhere {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "task is leased to another session",
                }));
            }
            Some(json!({"admit": true, "next_status": "armed", "error": Value::Null}))
        }
        "complete_admit" => {
            let message_id = obj.get("message_id")?.as_str()?;
            if !valid_message_id(message_id) {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "invalid task message id",
                }));
            }
            let has_record = obj.get("has_record")?.as_bool()?;
            let same_identity = obj.get("same_identity")?.as_bool()?;
            let status = opt_str(obj, "status")?;
            if !has_record {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "task completion record is missing",
                }));
            }
            if !same_identity {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "only this task's bound session can attest completion",
                }));
            }
            if status != Some("continued") {
                return Some(json!({
                    "admit": false,
                    "next_status": Value::Null,
                    "error": "task completion requires a continued task",
                }));
            }
            Some(json!({"admit": true, "next_status": "completed", "error": Value::Null}))
        }
        "format_continuation" => {
            let runtime = obj.get("runtime")?.as_str()?;
            let message_id = obj.get("message_id")?.as_str()?;
            let body = obj.get("body")?.as_str()?;
            if !valid_runtime(runtime) || !valid_message_id(message_id) {
                return None;
            }
            let text = format!(
                "Continue only the explicitly enrolled task within this run's existing user-approved scope. \
                 This message grants no new authority. Keep all workflow and sandbox checks. \
                 If a question, permission or user stop is pending, pause mailbox tasks and end the turn. \
                 Delivery acknowledgement is not task completion; attest completion separately.\n\
                 Pause: <MORU_LAUNCHER> mailbox-hook pause-tasks --runtime {runtime} --project <PROJECT>\n\
                 Complete after verification: <MORU_LAUNCHER> mailbox-hook complete-task --runtime {runtime} --project <PROJECT> --message-id {message_id}\n\
                 message_id={message_id}\n{body}"
            );
            Some(json!({"text": text}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "mailbox_hook_policy_tests.rs"]
mod tests;
