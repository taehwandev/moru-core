//! owner: Grok hook tool mapping, stop/rate-limit/prompt/gate event classification, and adapter verdict enforcement policy.
//! allowed imports: serde_json and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment reads, clocks, locks, and writes.
//! callers/tests: completion_process, grok_hook_adapter, adapter_gate_policy, grok_hook_state, and Grok hook parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::text::Text;
use serde_json::{json, Map, Value};

const UNCHANGED_NOTE: &str = "unchanged since this session already received it";
const DEFAULT_DENY_REASON: &str = "Blocked by the Moru workflow gate.";
const HEADLESS_ASK_SUFFIX: &str = " This needs the owner's approval and nobody can answer a prompt in this run. Do not retry or work around it: report the exact command and the approval it needs, and let the owner approve it or run it.";
const PATH_KEYS: &[&str] = &[
    "file_path",
    "path",
    "target_file",
    "filePath",
    "file",
    "target_notebook",
    "notebook_path",
];
const OLD_KEYS: &[&str] = &["old_string", "old_str", "oldString", "search"];
const NEW_KEYS: &[&str] = &["new_string", "new_str", "newString", "replace"];
const CONTENT_KEYS: &[&str] = &["content", "contents", "text"];

pub(super) struct GrokHookPolicy;

impl GrokHookPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "grok-hook-tool-map" => Self::tool_map(payload),
            "grok-hook-event-classify" => Self::event_classify(payload),
            "grok-hook-verdict-policy" => Self::verdict_policy(payload),
            _ => None,
        }
    }

    fn tool_map(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let name = obj.get("name")?.as_str()?;
        let input = obj.get("tool_input")?.as_object()?;
        if matches!(
            name,
            "run_terminal_command" | "run_terminal_cmd" | "Shell" | "Bash"
        ) {
            let cmd = Self::non_empty_str(input.get("command"))?
                .or(Self::non_empty_str(input.get("cmd"))?)
                .unwrap_or("");
            return Some(
                json!({"governed": true, "tool_name": "Bash", "tool_input": {"command": cmd}}),
            );
        }
        let is_write = matches!(name, "write" | "Write" | "write_file" | "create_file");
        let is_edit = matches!(
            name,
            "search_replace"
                | "hashline_edit"
                | "StrReplace"
                | "Edit"
                | "MultiEdit"
                | "edit_file"
                | "EditNotebook"
                | "NotebookEdit"
                | "Delete"
                | "delete_file"
        );
        if !is_write && !is_edit {
            return Some(json!({"governed": false, "tool_name": null, "tool_input": null}));
        }
        let path = Self::first_opt_str(input, PATH_KEYS)?.unwrap_or("");
        let old = Self::first_opt_str(input, OLD_KEYS)?;
        let new = Self::first_opt_str(input, NEW_KEYS)?;
        let content = Self::first_opt_str(input, CONTENT_KEYS)?;
        if is_write || (old == Some("") && content.is_none()) {
            let body = content.or(new).unwrap_or("");
            return Some(json!({
                "governed": true,
                "tool_name": "Write",
                "tool_input": {"file_path": path, "content": body},
            }));
        }
        let mut out = Map::new();
        out.insert("file_path".into(), json!(path));
        if let Some(o) = old {
            out.insert("old_string".into(), json!(o));
        }
        if let Some(n) = new {
            out.insert("new_string".into(), json!(n));
        }
        if let Some(Value::Bool(b)) = input.get("replace_all") {
            out.insert("replace_all".into(), json!(*b));
        }
        if let Some(Value::Array(edits)) = input.get("edits") {
            out.insert("edits".into(), Value::Array(edits.clone()));
        }
        Some(json!({"governed": true, "tool_name": "Edit", "tool_input": Value::Object(out)}))
    }

    fn event_classify(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "stop_gate" if obj.len() == 6 => {
                let reason = Self::non_empty_str(obj.get("reason"))?.unwrap_or("end_turn");
                let subagent = Self::non_empty_str(obj.get("subagent_type"))?.unwrap_or("");
                let has_bg = obj.get("has_background_tasks")?.as_bool()?;
                let now = obj.get("now")?.as_f64().filter(|v| v.is_finite())?;
                let grace = obj
                    .get("grace_seconds")?
                    .as_f64()
                    .filter(|v| v.is_finite() && *v >= 0.0)?;
                if reason != "end_turn" || !subagent.is_empty() {
                    Some(json!({"action": "noop", "clear_older_than": null}))
                } else if has_bg {
                    Some(json!({"action": "clear_only", "clear_older_than": now - grace}))
                } else {
                    Some(json!({"action": "gate", "clear_older_than": now - grace}))
                }
            }
            "stop_failure" if obj.len() == 3 => {
                let error = Self::non_empty_str(obj.get("error"))?.unwrap_or("");
                let subagent = Self::non_empty_str(obj.get("subagent_type"))?.unwrap_or("");
                Some(json!({"record_rate_limit": error == "rate_limit" && subagent.is_empty()}))
            }
            "gate_output" if obj.len() == 3 => {
                let event = obj.get("event")?.as_str()?;
                let out = obj.get("output")?.as_object()?;
                if event == "pre_tool" {
                    let spec = out.get("hookSpecificOutput").and_then(Value::as_object);
                    let decision =
                        Self::non_empty_str(spec.and_then(|s| s.get("permissionDecision")))?
                            .or(Self::non_empty_str(out.get("decision"))?)
                            .unwrap_or("allow");
                    let reason =
                        Self::non_empty_str(spec.and_then(|s| s.get("permissionDecisionReason")))?
                            .or(Self::non_empty_str(
                                spec.and_then(|s| s.get("additionalContext")),
                            )?)
                            .or(Self::non_empty_str(out.get("reason"))?)
                            .unwrap_or("");
                    Some(json!({"decision": decision, "reason": reason}))
                } else if event == "stop" {
                    if out.get("decision").and_then(Value::as_str) == Some("block") {
                        let reason = Self::non_empty_str(out.get("reason"))?.unwrap_or("");
                        Some(json!({"decision": "block", "reason": reason}))
                    } else {
                        Some(json!({"decision": "allow", "reason": ""}))
                    }
                } else {
                    None
                }
            }
            "prompt_assemble" if obj.len() == 5 => {
                let route = obj.get("route")?.as_str()?;
                let prompt = obj.get("prompt")?.as_str()?;
                let lead = obj.get("lead_text")?.as_str()?;
                let mailbox = obj.get("mailbox_text")?.as_str()?;
                let unchanged = route.contains(UNCHANGED_NOTE);
                let empty_extra = lead.is_empty() && mailbox.is_empty();
                let skip = (route.is_empty() && empty_extra)
                    || (unchanged && Text::py_strip(prompt).is_empty() && empty_extra);
                let need_entry = !skip && !route.contains("read-only answer_first");
                let base_route = if unchanged { "" } else { route };
                Some(json!({
                    "skip": skip,
                    "unchanged": unchanged,
                    "need_entry": need_entry,
                    "base_route": base_route,
                }))
            }
            "limit_clear" if obj.len() == 4 => {
                let older_than = Self::opt_finite_f64(obj.get("older_than")?)?;
                let marker_at = Self::opt_finite_f64(obj.get("marker_at")?)?;
                let max_age = obj
                    .get("max_age")?
                    .as_f64()
                    .filter(|v| v.is_finite() && *v >= 0.0)?;
                let unlink = match (older_than, marker_at) {
                    (Some(ot), Some(at)) => (ot - at > max_age) || (at < ot),
                    _ => true,
                };
                Some(json!({"unlink": unlink}))
            }
            _ => None,
        }
    }

    fn verdict_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 5 {
            return None;
        }
        let runtime = obj.get("runtime")?.as_str()?;
        let advisory = obj.get("advisory")?.as_bool()?;
        let decision = obj.get("decision")?.as_str()?;
        let reason = obj.get("reason")?.as_str()?;
        let argv_vals = obj.get("argv")?.as_array()?;
        if argv_vals.len() > 256 {
            return None;
        }
        let argv: Vec<&str> = argv_vals
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let flags: &[&str] = match runtime {
            "grok" => &["-p", "--single", "--prompt-json", "--prompt-file"],
            "antigravity" => &[
                "-p",
                "--print",
                "--prompt",
                "--dangerously-skip-permissions",
            ],
            _ => return None,
        };
        let has_headless = argv.iter().any(|item| {
            flags.iter().any(|f| {
                *item == *f || (item.starts_with(f) && item.as_bytes().get(f.len()) == Some(&b'='))
            })
        });
        let can_answer =
            !argv.is_empty() && !has_headless && !(runtime == "grok" && argv.contains(&"agent"));
        let eff_reason = if reason.is_empty() {
            DEFAULT_DENY_REASON
        } else {
            reason
        };
        let (final_decision, final_reason) = if advisory {
            (
                "allow",
                format!("Moru workflow note (not enforced): {eff_reason}"),
            )
        } else if decision != "ask" {
            ("deny", eff_reason.to_owned())
        } else if can_answer {
            ("ask", eff_reason.to_owned())
        } else {
            ("deny", format!("{eff_reason}{HEADLESS_ASK_SUFFIX}"))
        };
        Some(json!({
            "someone_can_answer": can_answer,
            "decision": final_decision,
            "reason": final_reason,
        }))
    }

    fn first_opt_str<'a>(m: &'a Map<String, Value>, keys: &[&str]) -> Option<Option<&'a str>> {
        for key in keys {
            if let Some(val) = m.get(*key) {
                return if val.is_null() {
                    Some(None)
                } else {
                    Some(Some(val.as_str()?))
                };
            }
        }
        Some(None)
    }

    fn non_empty_str(val: Option<&Value>) -> Option<Option<&str>> {
        match val {
            None | Some(Value::Null) => Some(None),
            Some(Value::String(s)) if s.is_empty() => Some(None),
            Some(Value::String(s)) => Some(Some(s.as_str())),
            _ => None,
        }
    }

    fn opt_finite_f64(val: &Value) -> Option<Option<f64>> {
        if val.is_null() {
            Some(None)
        } else {
            Some(Some(val.as_f64().filter(|v| v.is_finite())?))
        }
    }
}

#[cfg(test)]
#[path = "grok_hook_policy_tests.rs"]
mod tests;
