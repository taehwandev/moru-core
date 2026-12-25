//! owner: dispatch launch admission, worker capability environment overlay, retry decision, and CLI isolation policy.
//! allowed imports: serde_json only.
//! forbidden imports: filesystem, process execution, environment reads, and state writes.
//! callers/tests: completion_process, workflow_dispatch_launch, workflow_dispatch_cli, and dispatch launch parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_FAILURES: usize = 64;

pub(super) struct DispatchLaunchPolicy;

impl DispatchLaunchPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "dispatch-launch-admit" => Self::launch_admit(payload),
            "dispatch-worker-env" => Self::worker_env(payload),
            "dispatch-retry-decision" => Self::retry_decision(payload),
            "dispatch-cli-isolation" => Self::cli_isolation(payload),
            _ => None,
        }
    }

    fn launch_admit(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 9 {
            return None;
        }
        let execution_mode = Self::opt_str(obj.get("execution_mode")?)?;
        let has_runner = Self::b(obj, "has_runner")?;
        let working_dir_kind = Self::opt_str(obj.get("working_dir_kind")?)?;
        let isolation_required = Self::b(obj, "isolation_required")?;
        let has_handoff = Self::b(obj, "has_handoff")?;
        let has_profile = Self::b(obj, "has_profile")?;
        let worker_owned_verif = Self::b(obj, "worker_owned_verification")?;
        let work_kind = Self::opt_str(obj.get("work_kind")?)?;
        let command = Self::opt_str(obj.get("command")?)?;

        let isolated = working_dir_kind == Some("worktree") || isolation_required;
        let allow_findings = matches!(work_kind, Some("analysis" | "review"))
            || matches!(command, Some("analysis" | "review" | "code-review"));
        let error = if execution_mode == Some("native") {
            "Native dispatch requires the runtime's spawn tool; --execute cannot launch it."
        } else if execution_mode == Some("inline") {
            "Inline dispatch is a decision only and cannot execute work in the parent process; omit --execute or require isolation."
        } else if has_runner && isolated {
            "injected-runner execution cannot honor worktree isolation; isolated manifests must launch the real worker process"
        } else if !has_handoff || !has_profile {
            "Dispatch manifest is missing handoff state or work profile"
        } else if worker_owned_verif && !isolated {
            "Required worker verification needs an isolated checkout"
        } else {
            ""
        };
        Some(
            json!({"ok": error.is_empty(), "error": error, "isolated": isolated, "allow_findings": allow_findings}),
        )
    }

    fn worker_env(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 6 {
            return None;
        }
        let worktree_path = obj.get("worktree_path")?.as_str()?;
        let capsule_reusable = Self::b(obj, "capsule_reusable")?;
        let evidence = Self::opt_str(obj.get("worker_preflight_evidence")?)?;
        let token = Self::opt_str(obj.get("worker_reservation_token")?)?;
        let task_id = Self::opt_str(obj.get("task_id")?)?;
        let partial_id = Self::opt_str(obj.get("partial_result_id")?)?;

        let mut env = Map::new();
        if !worktree_path.is_empty() {
            env.insert("MORU_WORKER_WORKTREE".into(), json!(worktree_path));
        }
        if capsule_reusable {
            env.insert("MORU_PARENT_EVIDENCE_READONLY".into(), json!("1"));
            env.insert(
                "MORU_CAPABILITY_ENFORCEMENT".into(),
                json!("parent-evidence-readonly"),
            );
            return Some(json!({"env": Value::Object(env)}));
        }
        let ev = evidence?;
        let tok = token?;
        env.insert("MORU_WORKER_EVIDENCE".into(), json!(ev));
        env.insert("MORU_WORKER_RESERVATION_TOKEN".into(), json!(tok));
        env.insert(
            "MORU_CAPABILITY_ENFORCEMENT".into(),
            json!("worker-evidence-and-state"),
        );
        if let Some(tid) = task_id.filter(|s| !s.is_empty()) {
            env.insert("MORU_TASK_ID".into(), json!(tid));
        }
        if let Some(rid) = partial_id.filter(|s| !s.is_empty()) {
            env.insert("MORU_RESUME_RESULT_ID".into(), json!(rid));
        }
        Some(json!({"env": Value::Object(env)}))
    }

    fn retry_decision(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let action = obj.get("action")?.as_str()?;
        let attempt = obj.get("attempt")?.as_i64()?;
        let max_attempts = obj.get("max_attempts")?.as_i64()?;
        let has_partial = Self::b(obj, "has_partial_result")?;
        if attempt < 1 || max_attempts < 1 {
            return None;
        }
        let retry = action == "retry_transient" && attempt < max_attempts;
        let shown_action = if action == "retry_transient" && !retry {
            "retry_budget_exhausted"
        } else {
            action
        };
        let terminal_state = if action == "honor_cancellation" {
            "cancelled"
        } else {
            "failed"
        };
        let emit_failure_event = terminal_state != "cancelled";
        let requeue_mode = if !retry {
            ""
        } else if has_partial {
            "resume"
        } else {
            "retry"
        };
        let log_line = format!(
            "Worker recovery: {}; attempt={}; retry={}",
            shown_action,
            attempt,
            if retry { "yes" } else { "no" }
        );
        Some(
            json!({"retry": retry, "shown_action": shown_action, "terminal_state": terminal_state, "emit_failure_event": emit_failure_event, "requeue_mode": requeue_mode, "log_line": log_line}),
        )
    }

    fn cli_isolation(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 5 {
            return None;
        }
        let has_plan = Self::b(obj, "has_plan")?;
        let require_isolation = Self::b(obj, "require_isolation")?;
        let worker_id = obj.get("worker_id")?.as_str()?;
        let failures_arr = obj.get("plan_failures")?.as_array()?;
        if failures_arr.len() > MAX_FAILURES {
            return None;
        }
        let failures: Vec<&str> = failures_arr
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let worker_iso_raw = obj.get("worker_isolated")?;
        let worker_isolated = if worker_iso_raw.is_null() {
            None
        } else {
            Some(worker_iso_raw.as_bool()?)
        };
        if !has_plan {
            if !worker_id.is_empty() {
                return Some(
                    json!({"ok": true, "error": "", "isolated": false, "needs_worker_lookup": true}),
                );
            }
            return Some(
                json!({"ok": true, "error": "", "isolated": require_isolation, "needs_worker_lookup": false}),
            );
        }
        if !failures.is_empty() {
            return Some(json!({
                "ok": false,
                "error": format!(
                    "an active delegation plan is structurally invalid and must not drive dispatch; fix it before dispatching:\n- {}",
                    failures.join("\n- ")
                ),
                "isolated": false,
                "needs_worker_lookup": false,
            }));
        }
        if worker_id.is_empty() {
            return Some(json!({
                "ok": false,
                "error": "an active delegation plan requires --worker-id <id> so dispatch matches the planned worker; pass --worker-id or remove the stale plan",
                "isolated": false,
                "needs_worker_lookup": false,
            }));
        }
        if let Some(iso) = worker_isolated {
            return Some(
                json!({"ok": true, "error": "", "isolated": require_isolation || iso, "needs_worker_lookup": false}),
            );
        }
        Some(json!({"ok": true, "error": "", "isolated": false, "needs_worker_lookup": true}))
    }

    fn opt_str(value: &Value) -> Option<Option<&str>> {
        if value.is_null() {
            Some(None)
        } else {
            Some(Some(value.as_str()?))
        }
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }
}

#[cfg(test)]
#[path = "dispatch_launch_policy_tests.rs"]
mod tests;
