//! owner: sub-run request/effect/isolation authorization and followup eligibility/runtime selection policy.
//! allowed imports: serde_json, crate::python_text::PythonText, and sub_run_intake_policy.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_sub_run, sub_run_policy_tests, and test_agent_sub_run_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "sub_run_intake_policy.rs"]
mod intake;

use crate::python_text::PythonText;
use intake::SubRunIntakePolicy;
use serde_json::{json, Value};

const RUNTIME_ERROR: &str = "runtime must be one of claude, codex, agy, grok";
const EFFECTS_LIST: &str = "read, local_write, git_write, external_write, destructive";

pub(super) struct SubRunPolicy;

impl SubRunPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "sub-run-validate-effects" => Self::validate_effects(payload),
            "sub-run-validate-start" => Self::validate_start(payload),
            "sub-run-followup-policy" => Self::followup_policy(payload),
            "sub-run-intake-discuss" => SubRunIntakePolicy::evaluate(payload),
            _ => None,
        }
    }

    fn validate_effects(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "effects" if obj.len() == 4 => {
                let isolation = obj.get("isolation")?.as_str()?;
                let requested = opt_str(obj.get("requested_effect")?)?;
                let approved = opt_str(obj.get("approved_effect")?)?;
                if requested.is_some_and(|e| effect_rank(e).is_none()) {
                    return effect_err(format!("requested_effect must be one of {EFFECTS_LIST}"));
                }
                if approved.is_some_and(|e| effect_rank(e).is_none()) {
                    return effect_err(format!("approved_effect must be one of {EFFECTS_LIST}"));
                }
                if isolation == "readonly" {
                    if let Some(req) = requested.filter(|e| *e != "read") {
                        return effect_err(format!(
                            "readonly sub run cannot request effect `{req}`"
                        ));
                    }
                    if let Some(app) = approved.filter(|e| *e != "read") {
                        return effect_err(format!(
                            "readonly sub run cannot approve effect `{app}`"
                        ));
                    }
                    return Some(json!({
                        "valid": true, "error": null,
                        "requested_effect": "read", "approved_effect": "read",
                    }));
                }
                let req_eff = requested.unwrap_or("local_write");
                let req_rank = effect_rank(req_eff)?;
                if let Some(app) = approved {
                    if effect_rank(app)? > req_rank {
                        return effect_err(format!(
                            "approved_effect `{app}` cannot widen requested_effect `{req_eff}`"
                        ));
                    }
                }
                if req_rank >= 2
                    && !approved
                        .and_then(effect_rank)
                        .is_some_and(|r| r >= req_rank)
                {
                    return effect_err(format!(
                        "effect `{req_eff}` requires explicit --approved-effect for this request"
                    ));
                }
                Some(json!({
                    "valid": true, "error": null,
                    "requested_effect": requested, "approved_effect": approved,
                }))
            }
            "main_delivery" if obj.len() == 3 => {
                let has_inbox_id = obj.get("has_inbox_id")?.as_bool()?;
                let approved = opt_str(obj.get("approved_effect")?)?;
                let valid = has_inbox_id && approved.and_then(effect_rank).is_some_and(|r| r >= 2);
                let error = (!valid).then_some(
                    "--approved-main-integration requires a linked inbox request and explicit git_write approval",
                );
                Some(json!({"valid": valid, "error": error}))
            }
            _ => None,
        }
    }

    fn validate_start(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let (task_kind, owner_override) = match obj.len() {
            9 => (None, false),
            11 => (
                opt_str(obj.get("task_kind")?)?,
                obj.get("owner_override")?.as_bool()?,
            ),
            _ => return None,
        };
        let runtime = obj.get("runtime")?.as_str()?;
        let isolation = obj.get("isolation")?.as_str()?;
        let prompt_len = obj.get("prompt_len")?.as_u64()?;
        let prompt_blank = obj.get("prompt_blank")?.as_bool()?;
        let effort = opt_str(obj.get("effort")?)?;
        let model = opt_str(obj.get("model")?)?;
        let requested_effect = opt_str(obj.get("requested_effect")?)?;
        let approved_effect = opt_str(obj.get("approved_effect")?)?;
        let command = opt_str(obj.get("command")?)?;
        let error = if runtime != "auto" && !valid_runtime(runtime) {
            Some("runtime must be one of claude, codex, agy, grok, auto")
        } else if !matches!(
            task_kind,
            None | Some("explore" | "implement" | "review" | "design" | "ops" | "general")
        ) {
            Some("invalid task kind")
        } else if runtime == "auto" && (model.is_some() || owner_override) {
            Some("--model and --owner-override require an explicit runtime")
        } else if !matches!(isolation, "worktree" | "readonly" | "shared") {
            Some("isolation must be one of worktree, readonly, shared")
        } else if prompt_len == 0 || prompt_len > 20_000 || prompt_blank {
            Some("brief must be non-empty and at most 20000 characters")
        } else if effort.is_some_and(|e| !matches!(e, "low" | "medium" | "high" | "xhigh")) {
            Some("invalid effort")
        } else if model.is_some_and(|m| !valid_model_id(m)) {
            Some("model must be a model id such as opus or gpt-6.2-sol")
        } else {
            None
        };
        let effective = if error.is_none()
            && (requested_effect == Some("read")
                || approved_effect == Some("read")
                || matches!(command, Some("review" | "triage")))
        {
            "readonly"
        } else {
            isolation
        };
        Some(json!({"valid": error.is_none(), "error": error, "isolation": effective}))
    }

    fn followup_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "eligibility" if obj.len() == 8 => {
                let last = obj.get("last")?.as_str()?;
                let state = opt_str(obj.get("state")?)?;
                let origin = opt_str(obj.get("origin")?)?;
                let usage_pause_true = obj.get("usage_pause_true")?.as_bool()?;
                let budget_exceeded = obj.get("budget_exceeded")?.as_bool()?;
                let has_usage_budget = obj.get("has_usage_budget")?.as_bool()?;
                let has_runtime = obj.get("has_runtime")?.as_bool()?;
                let warn_budget = budget_exceeded && !has_usage_budget;
                let paused = has_runtime && state == Some("paused") && usage_pause_true;
                let terminal = matches!(
                    state,
                    Some("done" | "failed" | "stopped" | "superseded" | "decision_needed")
                );
                let error = if !paused && !terminal {
                    let label = state.unwrap_or("None");
                    Some(format!(
                        "run {last} is {label}; wait for it before sending a follow-up"
                    ))
                } else if origin != Some("lead_sub") {
                    Some(format!("run {last} is not a lead sub run"))
                } else {
                    None
                };
                Some(json!({"valid": error.is_none(), "error": error, "warn_budget": warn_budget}))
            }
            "runtime" if obj.len() == 9 => {
                let last = obj.get("last")?.as_str()?;
                let requested_runtime = opt_str(obj.get("requested_runtime")?)?;
                let status_session_id = opt_str(obj.get("status_session_id")?)?;
                let session_closed = obj.get("session_closed")?.as_bool()?;
                let status_runtime = opt_str(obj.get("status_runtime")?)?;
                let original_runtime = opt_str(obj.get("original_runtime")?)?;
                let original_inbox_id = opt_str(obj.get("original_inbox_id")?)?;
                let original_isolation = opt_str(obj.get("original_isolation")?)?;
                if let Some(rt) = requested_runtime {
                    if !valid_runtime(rt) {
                        return Some(
                            json!({"valid": false, "error": RUNTIME_ERROR, "selection": null}),
                        );
                    }
                    if original_inbox_id.and_then(valid_id).is_none()
                        || original_isolation != Some("worktree")
                    {
                        return Some(json!({
                            "valid": false,
                            "error": "a replacement worker requires the original inbox and worktree",
                            "selection": null,
                        }));
                    }
                    return Some(json!({
                        "valid": true, "error": null,
                        "selection": {"runtime": rt, "reassign": true},
                    }));
                }
                if status_session_id.and_then(valid_id).is_none() || session_closed {
                    return Some(json!({
                        "valid": false,
                        "error": format!("run {last}'s session is closed; use followup --runtime for a fresh worker"),
                        "selection": null,
                    }));
                }
                let chosen = status_runtime
                    .filter(|s| !s.is_empty())
                    .or(original_runtime);
                Some(json!({"valid": true, "error": null, "selection": {"runtime": chosen}}))
            }
            _ => None,
        }
    }
}

fn effect_err(message: String) -> Option<Value> {
    Some(
        json!({"valid": false, "error": message, "requested_effect": null, "approved_effect": null}),
    )
}

fn effect_rank(name: &str) -> Option<u8> {
    match name {
        "read" => Some(0),
        "local_write" => Some(1),
        "git_write" => Some(2),
        "external_write" => Some(3),
        "destructive" => Some(4),
        _ => None,
    }
}

fn valid_runtime(value: &str) -> bool {
    matches!(value, "claude" | "codex" | "agy" | "grok")
}

fn valid_model_id(value: &str) -> bool {
    let bytes = value.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 64
        && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'.' | b'-'))
}

fn valid_id(value: &str) -> Option<&str> {
    let text = value.trim_matches(PythonText::whitespace);
    let bytes = text.as_bytes();
    (!bytes.is_empty()
        && bytes.len() <= 128
        && (bytes[0].is_ascii_alphanumeric() || bytes[0] == b'_')
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b':' | b'-')))
    .then_some(text)
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str())),
        _ => None,
    }
}

#[cfg(test)]
#[path = "sub_run_policy_tests.rs"]
mod tests;
