//! owner: Pure continuation checkpoint reconciliation guards, pending-transition dispatch, and gate/run-id validation helpers for Unit #5.
//! allowed imports: serde_json, std::collections::HashSet, and private hook_checkpoint_pending submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_continuation_checkpoint, agent_hook_continuation, and hook checkpoint parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_checkpoint_pending.rs"]
mod hook_checkpoint_pending;

use hook_checkpoint_pending::HookCheckpointPending;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_ITEMS: usize = 512;

pub(super) struct HookCheckpointPolicy;

impl HookCheckpointPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-checkpoint-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "reconcile_guard" if obj.len() == 4 => Self::reconcile_guard(obj),
            "pending_transition" if obj.len() == 7 => HookCheckpointPending::transition(obj),
            "continuation_helpers" if obj.len() == 4 => Self::continuation_helpers(obj),
            _ => None,
        }
    }

    fn reconcile_guard(obj: &Map<String, Value>) -> Option<Value> {
        let run = obj.get("run")?.as_object()?;
        let work = obj.get("work")?.as_object()?;
        let drift = obj.get("drift")?.as_object()?;

        let run_id = run.get("run_id")?.as_str()?;
        let state = run.get("state")?.as_str()?;
        let has_pending = run.get("has_pending")?.as_bool()?;
        let session_matches = run.get("session_matches")?.as_bool()?;
        let owner_is_live = run.get("owner_is_live")?.as_bool()?;

        let allowed_state = state == "reconcile_required"
            || (has_pending
                && matches!(
                    state,
                    "running" | "resuming" | "interrupted" | "blocked" | "failed"
                ));
        if !allowed_state || !session_matches {
            let next_action = if !session_matches {
                if owner_is_live {
                    "wait for the live owner to finish or start a fresh run in a separate worktree"
                        .to_owned()
                } else {
                    format!("start a fresh run with --continue-from {run_id}")
                }
            } else if matches!(state, "completed" | "cancelled") {
                format!("start a fresh run with --continue-from {run_id}")
            } else {
                "no pending mutation needs reconciliation; continue with \
                 checkpoint --checkpoint-kind decision or the next required gate"
                    .to_owned()
            };
            return Some(json!({
                "ok": false,
                "reason": "reconcile requires this session's exact reconcile_required run or pending mutation",
                "next_action": next_action,
            }));
        }

        let has_objective = work.get("has_objective")?.as_bool()?;
        let verification_empty = work.get("verification_empty")?.as_bool()?;
        let phase = work.get("phase")?.as_str()?;
        if !has_objective || !verification_empty || !matches!(phase, "acting" | "blocked") {
            return Some(json!({
                "ok": false,
                "reason": "reconcile requires observed work via --work-file or --work-stdin, verification: [], and phase acting or blocked",
                "next_action": "rerun checkpoint --checkpoint-kind reconcile with --phase acting, a non-empty objective, and verification: []",
            }));
        }

        if has_pending {
            let pending_paths = Self::str_vec(work.get("pending_paths")?)?;
            let prev_paths = Self::str_vec(work.get("previous_changed_paths")?)?;
            let work_paths: HashSet<String> = Self::str_vec(work.get("work_changed_paths")?)?
                .into_iter()
                .collect();
            let mut required: HashSet<String> = pending_paths.into_iter().collect();
            required.extend(prev_paths);
            let mut missing: Vec<String> = required.difference(&work_paths).cloned().collect();
            missing.sort();
            if !missing.is_empty() {
                return Some(json!({
                    "ok": false,
                    "reason": "reconcile requires changed_scope acknowledging every pending and previously changed path",
                    "next_action": format!(
                        "rerun checkpoint --checkpoint-kind reconcile with changed_scope including {}",
                        missing.join(", ")
                    ),
                }));
            }
        }

        if drift.get("required_docs_changed")?.as_bool()? {
            let preflight_path = drift.get("preflight_path")?.as_str()?;
            return Some(json!({
                "ok": false,
                "reason": "required guidance changed: refresh the same action with start --evidence before reconciliation",
                "next_action": format!(
                    "run start --evidence {preflight_path} before rerunning checkpoint --checkpoint-kind reconcile"
                ),
            }));
        }

        Some(json!({"ok": true, "reason": "", "next_action": ""}))
    }

    fn continuation_helpers(obj: &Map<String, Value>) -> Option<Value> {
        let gate_name = obj.get("gate_name")?.as_str()?;
        let status = obj.get("status")?.as_str()?;
        let run_dir = obj.get("run_dir")?.as_str()?;
        if gate_name.ends_with('\n') || run_dir.ends_with('\n') {
            return None;
        }
        let b = gate_name.as_bytes();
        let checkpoint_name = if status == "SUCCESS"
            && (1..=64).contains(&gate_name.chars().count())
            && !b.is_empty()
            && b[0].is_ascii_alphanumeric()
            && b[1..]
                .iter()
                .all(|&c| c.is_ascii_alphanumeric() || b" _./-".contains(&c))
        {
            Some(gate_name)
        } else {
            None
        };
        let rb = run_dir.as_bytes();
        let valid_run_id =
            rb.len() == 32 && rb.iter().all(|&c| matches!(c, b'0'..=b'9' | b'a'..=b'f'));
        Some(json!({
            "gate_checkpoint_name": checkpoint_name,
            "is_valid_run_id": valid_run_id,
        }))
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}

#[cfg(test)]
#[path = "hook_checkpoint_policy_tests.rs"]
mod tests;
