//! owner: Muse hook PreToolUse tool classification/normalization, allow-stripping verdict policy, and Stop/CLI event-check policy.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, muse_hook_adapter, muse_hook_policy_tests, and test_muse_hook_adapter_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const READ_ONLY_TOOLS: &[&str] = &[
    "read_file",
    "read",
    "search",
    "search_files",
    "glob",
    "grep",
    "web_search",
    "websearch",
    "web_fetch",
    "read_memory",
    "read_skill",
    "tool_search",
    "list_peer_sessions",
    "work_list",
    "work_status",
    "cron_list",
    "get_goal",
    "subagent_status",
    "subagent_read_result",
    "subagent_wait",
    "code_wait",
    "monitor",
    "request_user_input",
    "request_user_input_async",
    "report_progress",
    "snooze_reminder",
    "todo_write",
    "submit_approval_assessment",
    "exit_session",
];
const SESSION_TOOLS: &[&str] = &[
    "add_memory",
    "edit_memory",
    "create_goal",
    "update_goal",
    "cron_create",
    "cron_delete",
    "send_session_message",
    "subagent_spawn",
    "subagent_send_message",
    "subagent_cancel",
    "start_session",
    "work_stop",
    "workflow",
];
const READ_WORDS: &[&str] = &[
    "read", "get", "list", "search", "find", "fetch", "view", "show", "query", "status", "glob",
    "grep",
];
const WRITE_WORDS: &[&str] = &[
    "write", "edit", "patch", "delete", "remove", "move", "rename", "create", "exec", "run",
    "shell", "bash", "command", "install", "apply", "update", "set", "put", "post", "commit",
    "push", "upload", "send", "save", "insert", "replace", "kill", "deploy", "generat",
];
const BASH_INPUT_KEYS: &[&str] = &["input", "chars", "text", "data"];

pub(super) struct MuseHookPolicy;

impl MuseHookPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "muse-hook-pretool-plan" => Self::pretool_plan(payload),
            "muse-hook-pretool-verdict" => Self::pretool_verdict(payload),
            "muse-hook-stop-verdict" => Self::stop_verdict(payload),
            _ => None,
        }
    }

    fn pretool_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let tool_name = obj.get("tool_name")?.as_str()?;
        let has_session_id = obj.get("has_session_id")?.as_bool()?;
        let raw_input = obj.get("tool_input")?;
        let name = PythonText::lowercase(tool_name);
        let mapped = map_tool_name(&name);
        if mapped.is_none() {
            if READ_ONLY_TOOLS.contains(&name.as_str()) || SESSION_TOOLS.contains(&name.as_str()) {
                return Some(json!({
                    "action": "pass",
                    "verdict": {},
                    "tool": Value::Null,
                    "tool_input": Value::Null,
                }));
            }
            let names_file = raw_input.as_object().is_some_and(|map| {
                map.get("path").is_some_and(Value::is_string)
                    || map.get("file_path").is_some_and(Value::is_string)
            });
            if !names_file {
                if name == "code_exec" {
                    return Some(deny_plan(
                        "Muse code mode can write files through its tool bindings, which the Moru workflow gate cannot check; use the shell, edit or write tools instead.",
                    ));
                }
                if looks_read_only(&name) {
                    return Some(json!({
                        "action": "pass",
                        "verdict": {},
                        "tool": Value::Null,
                        "tool_input": Value::Null,
                    }));
                }
                return Some(deny_plan(&format!(
                    "The Moru workflow gate does not know whether the Muse tool `{name}` changes files, so it is not run; use the shell, edit or write tools instead."
                )));
            }
        }
        let tool = mapped.unwrap_or("Write");
        if !has_session_id {
            return Some(deny_plan(
                "Muse did not supply a session ID for the Moru workflow gate.",
            ));
        }
        let mut normalized = match raw_input {
            Value::String(s) => {
                let mut map = Map::new();
                let key = if tool == "ApplyPatch" {
                    "patch"
                } else {
                    "command"
                };
                map.insert(key.into(), Value::String(s.clone()));
                map
            }
            Value::Object(map) => map.clone(),
            _ => {
                return Some(deny_plan(
                    "Muse did not supply tool arguments for the Moru workflow gate.",
                ));
            }
        };
        if name == "bash_input" && !normalized.contains_key("command") {
            let typed = BASH_INPUT_KEYS
                .iter()
                .find_map(|key| normalized.get(*key).and_then(Value::as_str))
                .map(str::to_owned);
            let Some(typed) = typed else {
                return Some(deny_plan(
                    "Muse did not supply the text it types into the shell for the Moru workflow gate.",
                ));
            };
            normalized.insert("command".into(), Value::String(typed));
        }
        if let Some(path) = normalized.get("path").cloned() {
            if !normalized.contains_key("file_path") {
                normalized.insert("file_path".into(), path);
            }
        }
        Some(json!({
            "action": "gate",
            "verdict": Value::Null,
            "tool": tool,
            "tool_input": Value::Object(normalized),
        }))
    }

    fn pretool_verdict(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let mut out = obj.get("output")?.as_object()?.clone();
        if let Some(Value::Object(specific)) = out.get_mut("hookSpecificOutput") {
            if specific.get("permissionDecision").and_then(Value::as_str) == Some("allow") {
                specific.remove("permissionDecision");
                specific.remove("permissionDecisionReason");
            }
        }
        Some(json!({"output": Value::Object(out)}))
    }

    fn stop_verdict(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "event_check" if obj.len() == 3 => {
                let expected = match obj.get("command")?.as_str()? {
                    "pre-tool" => "PreToolUse",
                    "stop" => "Stop",
                    _ => return None,
                };
                let matched = obj.get("hook_event_name")?.as_str() == Some(expected);
                Some(json!({"matched": matched, "exit_code": if matched { 0 } else { 2 }}))
            }
            "stop_output" if obj.len() == 2 => {
                let out = obj.get("output")?.as_object()?;
                if out.get("decision").and_then(Value::as_str) == Some("block") {
                    if let Some(reason) = out.get("reason").filter(|v| is_truthy(v)) {
                        return Some(json!({
                            "verdict": {"decision": "block", "reason": reason.clone()},
                        }));
                    }
                }
                Some(json!({"verdict": {}}))
            }
            _ => None,
        }
    }
}

fn map_tool_name(name: &str) -> Option<&'static str> {
    match name {
        "bash" | "shell" | "powershell" | "exec_command" | "execute_command" | "bash_input" => {
            Some("Bash")
        }
        "write" | "write_file" => Some("Write"),
        "edit" | "edit_file" | "multiedit" | "multi_edit" => Some("Edit"),
        "apply_patch" => Some("ApplyPatch"),
        _ => None,
    }
}

fn looks_read_only(name: &str) -> bool {
    let mut has_read = false;
    let bytes = name.as_bytes();
    let mut idx = 0;
    while idx < bytes.len() {
        while idx < bytes.len() && !(bytes[idx].is_ascii_lowercase() || bytes[idx].is_ascii_digit())
        {
            idx += 1;
        }
        let start = idx;
        while idx < bytes.len() && (bytes[idx].is_ascii_lowercase() || bytes[idx].is_ascii_digit())
        {
            idx += 1;
        }
        if start < idx {
            let word = &name[start..idx];
            if WRITE_WORDS.iter().any(|prefix| word.starts_with(prefix)) {
                return false;
            }
            if READ_WORDS.contains(&word) {
                has_read = true;
            }
        }
    }
    has_read
}

fn deny_plan(reason: &str) -> Value {
    json!({
        "action": "deny",
        "verdict": {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        "tool": Value::Null,
        "tool_input": Value::Null,
    })
}

fn is_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
    }
}

#[cfg(test)]
#[path = "muse_hook_policy_tests.rs"]
mod tests;
