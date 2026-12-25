//! owner: Claude continuation hook event/pre-mutation/checkpoint-failure/resume-selection policy and unresumed-context rendering.
//! allowed imports: serde_json and private continuation_resume_brief submodule.
//! forbidden imports: filesystem, process execution, environment reads, clocks, locks, and writes.
//! callers/tests: completion_process, claude_continuation_hook, and continuation hook parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "continuation_resume_brief.rs"]
mod continuation_resume_brief;

use continuation_resume_brief::ContinuationResumeBrief;
use serde_json::{json, Value};

const MAX_ITEMS: usize = 512;

pub(super) struct ContinuationHookPolicy;

impl ContinuationHookPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "continuation-hook-event" => Self::hook_event(payload),
            "continuation-unresumed-context" => Self::unresumed_context(payload),
            "continuation-resume-brief" => ContinuationResumeBrief::render(payload),
            _ => None,
        }
    }

    fn hook_event(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "route_event" if obj.len() == 5 => Self::route_event(obj),
            "pre_mutation_policy" if obj.len() == 8 => Self::pre_mutation_policy(obj),
            "checkpoint_failure" if obj.len() == 6 => Self::checkpoint_failure(obj),
            "resume_select" if obj.len() == 3 => Self::resume_select(obj),
            _ => None,
        }
    }

    fn route_event(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let event = obj.get("hook_event_name")?.as_str()?;
        let source = Self::opt_str(obj.get("source")?)?.unwrap_or("");
        let tool = Self::opt_str(obj.get("tool_name")?)?.unwrap_or("");
        let sid = obj.get("session_id")?.as_str()?;
        let action = if sid.is_empty() {
            "noop"
        } else if event == "SessionStart" {
            if source == "compact" {
                "noop"
            } else {
                "session_start"
            }
        } else if matches!(event, "PostToolUse" | "PostToolUseFailure") {
            if matches!(tool, "Edit" | "Write" | "MultiEdit" | "NotebookEdit") {
                "post_edit"
            } else if tool == "Bash" {
                "post_bash"
            } else {
                "noop"
            }
        } else {
            "noop"
        };
        Some(json!({"action": action}))
    }

    fn pre_mutation_policy(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let has_ev = obj.get("has_evidence")?.as_bool()?;
        let has_target = obj.get("has_target")?.as_bool()?;
        let inside = obj.get("inside_project")?.as_bool()?;
        let rel = Self::opt_str(obj.get("relative_posix")?)?;
        let exempt = obj.get("is_exempt_state_file")?.as_bool()?;
        let tool = obj.get("tool_name")?.as_str()?;
        let exists = obj.get("target_exists")?.as_bool()?;
        if !has_ev || !has_target {
            return Some(json!({
                "action": "refuse",
                "message": "Moru continuation checkpoint could not bind this edit to an exact run-local evidence path and declared file.",
                "mutation_kind": null,
            }));
        }
        if !inside {
            return Some(json!({"action": "skip", "message": null, "mutation_kind": null}));
        }
        if rel?.split('/').any(|seg| seg == ".moru") {
            return if exempt {
                Some(json!({"action": "skip", "message": null, "mutation_kind": null}))
            } else {
                Some(json!({
                    "action": "refuse",
                    "message": "Moru continuation checkpoint refuses mutations inside project state.",
                    "mutation_kind": null,
                }))
            };
        }
        let mk = if tool == "Write" && !exists {
            "create"
        } else {
            "update"
        };
        Some(json!({"action": "checkpoint", "message": null, "mutation_kind": mk}))
    }

    fn checkpoint_failure(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let ck = obj.get("checkpoint_kind")?.as_str()?;
        let err_kind = obj.get("error_kind")?.as_str()?;
        let rules_arr = obj.get("rules")?.as_array()?;
        if rules_arr.len() > 64 {
            return None;
        }
        let rules: Vec<&str> = rules_arr.iter().map(Value::as_str).collect::<Option<_>>()?;
        let bound = obj.get("bound")?.as_bool()?;
        let err_type = obj.get("error_type")?.as_str()?;
        match err_kind {
            "packet_error" => {
                if rules
                    .iter()
                    .all(|r| matches!(*r, "not_git_ignored" | "local_boundary_unavailable"))
                {
                    Some(json!({"refuse": false, "message": null}))
                } else {
                    Some(json!({
                        "refuse": true,
                        "message": format!(
                            "Moru continuation {ck} checkpoint was refused: {}. For an abandoned tool, use checkpoint --checkpoint-kind reconcile with observed changed_scope, objective, verification: [], and --phase acting.",
                            rules.join(", ")
                        ),
                    }))
                }
            }
            "io_error" => {
                if ck == "pre_mutation" && bound {
                    Some(json!({
                        "refuse": true,
                        "message": format!(
                            "Moru continuation pre_mutation checkpoint could not be recorded ({err_type}). Repair local checkpoint storage and retry this tool."
                        ),
                    }))
                } else {
                    Some(json!({"refuse": false, "message": null}))
                }
            }
            _ => None,
        }
    }

    fn resume_select(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let bound = Self::opt_str(obj.get("bound_run_id")?)?.unwrap_or("");
        let ids_arr = obj.get("summary_run_ids")?.as_array()?;
        if ids_arr.len() > MAX_ITEMS {
            return None;
        }
        let ids: Vec<&str> = ids_arr.iter().map(Value::as_str).collect::<Option<_>>()?;
        if !bound.is_empty() {
            Some(json!({"target_run_id": bound, "mode": "bound"}))
        } else if ids.len() == 1 {
            Some(json!({"target_run_id": ids[0], "mode": "sole_unfinished"}))
        } else if ids.is_empty() {
            Some(json!({"target_run_id": "", "mode": "none"}))
        } else {
            Some(json!({"target_run_id": "", "mode": "ambiguous"}))
        }
    }

    fn unresumed_context(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 3 {
            return None;
        }
        let items = obj.get("entries")?.as_array()?;
        let limit = usize::try_from(obj.get("limit")?.as_u64()?).ok()?;
        let stale_days = obj.get("stale_days")?.as_u64()?;
        if items.len() > MAX_ITEMS || !(1..=64).contains(&limit) || stale_days == 0 {
            return None;
        }
        if items.is_empty() {
            return Some(json!({"text": null}));
        }
        let mut recent = Vec::new();
        for item in items {
            let m = item.as_object()?;
            if m.len() != 3 {
                return None;
            }
            let id = m.get("run_id")?.as_str()?;
            let cmd = Self::opt_str(m.get("route_command")?)?.unwrap_or("");
            if !m.get("stale")?.as_bool()? {
                recent.push((id, cmd));
            }
        }
        let older = items.len() - recent.len();
        let text = if recent.is_empty() {
            format!(
                "Moru continuation: {older} unfinished runs in this checkout, all older than {stale_days} days; none was resumed. `moru-hook resume --list` reports them."
            )
        } else {
            let mut listed = recent
                .iter()
                .take(limit)
                .map(|(id, cmd)| format!("{id}({})", if cmd.is_empty() { "unknown" } else { cmd }))
                .collect::<Vec<_>>()
                .join(", ");
            let dropped = recent.len().saturating_sub(limit);
            if dropped > 0 {
                listed.push_str(&format!(", and {dropped} more that `--list` reports"));
            }
            let tail = if older > 0 {
                format!("; {older} older than {stale_days} days")
            } else {
                String::new()
            };
            format!(
                "Moru continuation found {} unfinished runs in this checkout and none bound to this session, so none was resumed: {listed}{tail}. Resume one by name with `moru-hook resume --last --run-id <run-id>`; `moru-hook resume --list` reports what each one was doing.",
                items.len()
            )
        };
        Some(json!({"text": text}))
    }

    fn opt_str(v: &Value) -> Option<Option<&str>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_str()?))
        }
    }
}

#[cfg(test)]
#[path = "continuation_hook_policy_tests.rs"]
mod tests;
