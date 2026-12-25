//! owner: Codex/shared PreToolUse verdict shaping, runtime action policy, and Git-hazard/scope-firewall dispatch.
//! allowed imports: serde_json, std::collections::HashSet, and private codex_pretool_git_hazards / codex_pretool_scope_firewall submodules.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_pretool_gate, claude_pretool_git_hazards, claude_pretool_scope_firewall, and PreToolUse parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "codex_pretool_git_hazards.rs"]
mod codex_pretool_git_hazards;
#[path = "codex_pretool_scope_firewall.rs"]
mod codex_pretool_scope_firewall;

use codex_pretool_git_hazards::CodexPretoolGitHazards;
use codex_pretool_scope_firewall::CodexPretoolScopeFirewall;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_LIST: usize = 256;

pub(super) struct CodexPretoolPolicy;

impl CodexPretoolPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "codex-pretool-verdict-shape" => Self::verdict_shape(payload),
            "codex-pretool-git-hazard" => CodexPretoolGitHazards::evaluate(payload),
            "codex-pretool-scope-firewall" => CodexPretoolScopeFirewall::evaluate(payload),
            _ => None,
        }
    }

    fn verdict_shape(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "emit_shape" if obj.len() == 7 => Self::emit_shape(obj),
            "runtime_action" if obj.len() == 7 => Self::runtime_action(obj),
            _ => None,
        }
    }

    fn emit_shape(obj: &Map<String, Value>) -> Option<Value> {
        let runtime = obj.get("runtime")?.as_str()?;
        let codex = runtime == "codex";
        let warnings = Self::str_vec(obj.get("warnings")?)?;
        let notes_vec = Self::str_vec(obj.get("notes")?)?;
        let extra_ctx = Self::str_vec(obj.get("context")?)?;
        let mut seen = HashSet::new();
        let unique_warnings: Vec<&str> = warnings
            .iter()
            .filter(|w| seen.insert((*w).clone()))
            .map(String::as_str)
            .collect();
        let warning = unique_warnings.join(" ");
        let stderr_warning = if codex {
            warning.clone()
        } else {
            String::new()
        };
        let mut notes = notes_vec.join(" ");
        let mut decision = match obj.get("decision")? {
            Value::Null => None,
            Value::Object(m) => Some(m.clone()),
            _ => return None,
        };
        let pending_build = match obj.get("pending_build")? {
            Value::Null => None,
            Value::Object(m) => Some(m.clone()),
            _ => return None,
        };
        if let Some(pb) = pending_build {
            let is_deny = decision
                .as_ref()
                .and_then(|d| d.get("permissionDecision"))
                .and_then(Value::as_str)
                == Some("deny");
            if !is_deny {
                decision = Some(pb);
            }
        }
        let mut output = Map::new();
        if let Some(mut dec) = decision {
            if !notes.is_empty() {
                if let Some(reason) = dec.get("permissionDecisionReason").and_then(Value::as_str) {
                    if !reason.is_empty() && !reason.contains('\n') {
                        dec.insert(
                            "permissionDecisionReason".into(),
                            json!(format!("{reason} {notes}")),
                        );
                        notes.clear();
                    }
                }
            }
            let mut hook_out = Map::new();
            hook_out.insert("hookEventName".into(), json!("PreToolUse"));
            for (k, v) in dec {
                hook_out.insert(k, v);
            }
            output.insert("hookSpecificOutput".into(), Value::Object(hook_out));
        }
        let mut context: Vec<String> = Vec::new();
        if !warning.is_empty() && !codex {
            context.push(warning.clone());
        }
        if !notes.is_empty() {
            context.push(notes);
        }
        context.extend(extra_ctx);
        if !context.is_empty() {
            let entry = output
                .entry("hookSpecificOutput")
                .or_insert_with(|| json!({"hookEventName": "PreToolUse"}));
            entry
                .as_object_mut()?
                .insert("additionalContext".into(), json!(context.join("\n\n")));
        }
        if !warning.is_empty() && !codex {
            output.insert("systemMessage".into(), json!(warning));
        }
        Some(json!({
            "stderr_warning": stderr_warning,
            "output": if output.is_empty() { Value::Null } else { Value::Object(output) },
        }))
    }

    fn runtime_action(obj: &Map<String, Value>) -> Option<Value> {
        let runtime = obj.get("runtime")?.as_str()?;
        let action = obj.get("action")?.as_str()?;
        let code = obj.get("code")?.as_str()?;
        let has_unknown = obj.get("has_unknown_reason")?.as_bool()?;
        let is_git_del = obj.get("is_git_deletion")?.as_bool()?;
        let noted = obj.get("noted_this_session")?.as_bool()?;
        let codex = runtime == "codex";
        let mode = match action {
            "approve" => {
                if codex {
                    "allow_defer"
                } else {
                    "emit_allow"
                }
            }
            "ask" => {
                if codex || is_git_del {
                    "allow_defer"
                } else {
                    "emit_ask"
                }
            }
            "protected_remote_delete_ask" => {
                if codex {
                    "allow_defer"
                } else {
                    "emit_ask"
                }
            }
            "read_only_verdict" => {
                if has_unknown && !codex {
                    "operator_decide"
                } else {
                    "deny"
                }
            }
            "operator_decide" => {
                let op_decides = matches!(
                    code,
                    "ticketed_product_branch"
                        | "unreadable_command_effect"
                        | "paused_run_refused"
                        | "hq_new_project_confirmation"
                );
                if !op_decides {
                    "deny"
                } else if codex {
                    "codex_operator_review"
                } else if code == "unreadable_command_effect" && noted {
                    "allow_defer"
                } else {
                    "emit_note"
                }
            }
            _ => return None,
        };
        Some(json!({"mode": mode}))
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_LIST {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}

#[cfg(test)]
#[path = "codex_pretool_policy_tests.rs"]
mod tests;
