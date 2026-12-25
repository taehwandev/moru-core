//! owner: background worker resume-command quoting, child-env stripping, and turn-summary/send-guard policy.
//! allowed imports: serde_json, std::collections::BTreeSet, crate::python_text::PythonText, and bg_worker_stream.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, bg_worker_protocol, bg_worker, bg_worker_policy_tests, and test_bg_worker_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "bg_worker_stream.rs"]
mod stream;

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use stream::BgWorkerStream;

const PARENT_SESSION_ENV: &[&str] = &[
    "CLAUDECODE",
    "CLAUDE_PID",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_BRIDGE_SESSION_ID",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_EXECPATH",
    "MORU_SESSION_TOKEN",
    "MORU_PROJECT_ROOT",
];
const CLEARED_CHILD_ENV: &[&str] = &["MORU_SESSION_ID", "MORU_RUN_ID", "MORU_HQ_ATTEMPT_RUN_ID"];

pub(super) struct BgWorkerPolicy;

impl BgWorkerPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "bg-worker-resume-command" => Self::resume_command(payload),
            "bg-worker-parse-stream" => BgWorkerStream::parse_stream(payload),
            "bg-worker-child-env" => Self::child_env(payload),
            "bg-worker-turn-summary" => Self::turn_summary(payload),
            _ => None,
        }
    }

    fn resume_command(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let runtime = obj.get("runtime")?.as_str()?;
        let has_launcher = obj.get("has_launcher")?.as_bool()?;
        let cid = match obj.get("conversation_id")? {
            Value::Null => return Some(json!({"command": Value::Null})),
            Value::String(s) if s.is_empty() => return Some(json!({"command": Value::Null})),
            Value::String(s) => s.as_str(),
            _ => return None,
        };
        let quoted = shlex_quote(cid);
        let (prefix, flag) = match runtime {
            "claude" => (
                if has_launcher {
                    "moru claude -- "
                } else {
                    "claude "
                },
                "--resume",
            ),
            "codex" => (
                if has_launcher {
                    "moru codex -- "
                } else {
                    "codex "
                },
                "resume",
            ),
            "agy" => (
                if has_launcher { "moru agy -- " } else { "agy " },
                "--conversation",
            ),
            "grok" => (
                if has_launcher {
                    "moru grok -- "
                } else {
                    "grok "
                },
                "--resume",
            ),
            _ => return Some(json!({"command": Value::Null})),
        };
        Some(json!({"command": format!("{prefix}{flag} {quoted}")}))
    }

    fn child_env(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let keys = obj
            .get("keys")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let strip: Vec<&str> = keys
            .into_iter()
            .filter(|k| PARENT_SESSION_ENV.contains(k))
            .collect();
        Some(json!({"strip": strip, "clear": CLEARED_CHILD_ENV}))
    }

    fn turn_summary(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "with_denials" if obj.len() == 3 => {
                let answer = obj.get("answer")?.as_str()?;
                let tools = obj.get("denial_tools")?.as_array()?;
                if tools.is_empty() {
                    return Some(json!({"text": answer}));
                }
                let names: BTreeSet<&str> = tools
                    .iter()
                    .map(|item| item.as_str().filter(|s| !s.is_empty()).unwrap_or("?"))
                    .collect();
                let joined = names.into_iter().collect::<Vec<_>>().join(", ");
                Some(json!({
                    "text": format!(
                        "{answer}\n\n[moru-hook worker] Permission was refused in the background for: {joined}. Approve it and `send` a follow-up, or rerun the worker with --visible."
                    )
                }))
            }
            "finalize_turn" if obj.len() == 6 => {
                let code = obj.get("exit_code")?.as_i64()?;
                let result = BgWorkerStream::opt_str(obj.get("result")?)?;
                let last_text = BgWorkerStream::opt_str(obj.get("last_text")?)?;
                let plain = obj
                    .get("plain")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                let stderr_tail = obj.get("stderr_tail")?.as_str()?;
                let joined_plain = plain.join("\n");
                let raw_answer = result
                    .or(last_text)
                    .or_else(|| (!plain.is_empty()).then_some(joined_plain.as_str()))
                    .unwrap_or("");
                let answer = raw_answer.trim_matches(PythonText::whitespace);
                let state = if code == 0 { "done" } else { "failed" };
                let summary = if code == 0 {
                    let clipped = BgWorkerStream::clip(answer, 500);
                    if clipped.is_empty() {
                        "Finished".to_owned()
                    } else {
                        clipped
                    }
                } else {
                    let source = if answer.is_empty() {
                        stderr_tail
                    } else {
                        answer
                    };
                    let clipped = BgWorkerStream::clip(source, 500);
                    if clipped.is_empty() {
                        format!("Exited with code {code}")
                    } else {
                        clipped
                    }
                };
                let last_step = BgWorkerStream::clip(&summary, 120);
                Some(json!({
                    "answer": answer,
                    "state": state,
                    "summary": summary,
                    "last_step": last_step,
                }))
            }
            "send_guard" if obj.len() == 5 => {
                let prompt = obj.get("prompt")?.as_str()?;
                let found = obj.get("found")?.as_bool()?;
                let state = obj.get("state")?.as_str()?;
                let has_cid = obj.get("has_conversation_id")?.as_bool()?;
                let error = if prompt.trim_matches(PythonText::whitespace).is_empty() {
                    Some("The prompt is empty.")
                } else if !found {
                    Some("That background worker was not found.")
                } else if matches!(state, "starting" | "running") {
                    Some("That background worker is still running; wait for it to finish before sending a follow-up.")
                } else if !has_cid {
                    Some("That background worker has no conversationId to resume; start a new one.")
                } else {
                    None
                };
                Some(json!({"allowed": error.is_none(), "error": error}))
            }
            _ => None,
        }
    }
}

fn shlex_quote(text: &str) -> String {
    if text.is_empty() {
        return "''".to_owned();
    }
    if text
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
    {
        return text.to_owned();
    }
    format!("'{}'", text.replace('\'', "'\"'\"'"))
}

#[cfg(test)]
#[path = "bg_worker_policy_tests.rs"]
mod tests;
