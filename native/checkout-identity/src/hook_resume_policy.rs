//! owner: Pure resume hook ready/list formatting, review-checkpoint gate checks, and refusal dispatch for Unit #5.
//! allowed imports: serde_json and private hook_resume_refusal_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_hook_resume, and hook resume parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_resume_refusal_policy.rs"]
mod hook_resume_refusal_policy;

use hook_resume_refusal_policy::HookResumeRefusalPolicy;
use serde_json::{json, Map, Value};

const LISTED_ENTRY_LIMIT: usize = 12;
const MAX_ITEMS: usize = 512;

pub(super) struct HookResumePolicy;

impl HookResumePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-resume-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "format_refusal" if obj.len() == 7 => HookResumeRefusalPolicy::format_refusal(obj),
            "format_ready" if obj.len() == 5 => Self::format_ready(obj),
            "format_list" if obj.len() == 3 => Self::format_list(obj),
            "review_checkpoint_gate" if obj.len() == 4 => Self::review_checkpoint_gate(obj),
            _ => None,
        }
    }

    fn format_ready(obj: &Map<String, Value>) -> Option<Value> {
        let (run, counts, reuse, flags) = (
            obj.get("run")?.as_object()?,
            obj.get("work_counts")?.as_object()?,
            obj.get("reuse")?.as_object()?,
            obj.get("flags")?.as_object()?,
        );
        let (run_id, route_command, evidence_path, checkpoint, resume_gen) = (
            run.get("run_id")?.as_str()?,
            run.get("route_command")?.as_str()?,
            run.get("evidence_path")?.as_str()?,
            run.get("checkpoint")?.as_str()?,
            run.get("resume_generation")?.as_u64()?,
        );
        let signals = HookResumeRefusalPolicy::str_vec(run.get("changed_signals")?)?;
        let (objective, non_goals, criteria, remaining, blockers, refs_count) = (
            counts.get("objective")?.as_str()?,
            counts.get("non_goals")?.as_u64()?,
            counts.get("acceptance_criteria")?.as_u64()?,
            counts.get("remaining_work")?.as_u64()?,
            counts.get("blockers")?.as_u64()?,
            counts.get("evidence_refs")?.as_u64()?,
        );
        let (decision, req_docs, inspected) = (
            reuse.get("decision")?.as_str()?,
            reuse.get("required_docs")?.as_str()?,
            reuse.get("inspected_scope_count")?.as_u64()?,
        );
        let decision_ids = HookResumeRefusalPolicy::str_vec(reuse.get("accepted_decision_ids")?)?;
        let verifs = HookResumeRefusalPolicy::str_vec(reuse.get("successful_verifications")?)?;
        let rerun_when = HookResumeRefusalPolicy::str_vec(reuse.get("rerun_when")?)?;
        let (review_refresh, review_unverified) = (
            flags.get("review_refresh_required")?.as_bool()?,
            flags.get("review_binding_unverified")?.as_bool()?,
        );
        let mut lines: Vec<String> = Vec::new();
        if !signals.is_empty() {
            lines.push(format!(
                "reconciled drift: {}; this session's own stopped run continues under its existing work identity. \
                 Re-observe the verification those changes touched before reusing it; an unchanged record stays valid.",
                HookResumeRefusalPolicy::py_list_repr(&signals)?
            ));
        }
        if refs_count > 0 {
            lines.push(format!(
                "retained evidence references: {refs_count}; reference only; inspect with resume --context --run-id {run_id}"
            ));
        }
        if review_refresh {
            lines.push(
                "refresh the required review before finish; the current binding has no valid \
                 review attestation. Unchanged test records remain subject to their normal reuse checks."
                    .to_owned(),
            );
        }
        if review_unverified {
            lines.push(
                "next action: inspect resume evidence; review binding is unverified. \
                 Resolve this before continuing to finish."
                    .to_owned(),
            );
        }
        let dec_text = if decision_ids.is_empty() {
            "none".to_owned()
        } else {
            decision_ids.join(", ")
        };
        let ver_text = if verifs.is_empty() {
            "none".to_owned()
        } else {
            verifs.join(", ")
        };
        lines.extend([
            format!("run: {run_id}"),
            format!("route command: {route_command}"),
            format!("evidence: {evidence_path}"),
            format!("resume checkpoint: {checkpoint}"),
            format!("resume generation: {resume_gen}"),
            format!("objective: {objective}"),
            format!(
                "retained constraints: {non_goals}; acceptance criteria: {criteria}; \
                 inspect the work contract with resume --context --run-id {run_id}"
            ),
            format!("remaining work items: {remaining}"),
            format!("blockers: {blockers}"),
            format!("reuse decision: {decision}"),
            format!(
                "reuse evidence: required_docs={req_docs} inspected_scope={inspected} \
                 decisions={dec_text} verification={ver_text}"
            ),
            format!("rerun when: {}", rerun_when.join(", ")),
        ]);
        Some(json!({"lines": lines}))
    }

    fn format_list(obj: &Map<String, Value>) -> Option<Value> {
        let entries = obj.get("entries")?.as_array()?;
        if entries.len() > MAX_ITEMS {
            return None;
        }
        let unregistered = obj.get("unregistered_packets")?.as_u64()?;
        let mut lines = vec![format!(
            "unfinished continuation packets: {}",
            entries.len()
        )];
        if unregistered > 0 {
            lines.push(format!(
                "packets whose run the registry no longer records: {unregistered}; \
                 they cannot be claimed or checkpointed and are not listed above"
            ));
        }
        for item in entries.iter().take(LISTED_ENTRY_LIMIT) {
            let e = item.as_object()?;
            let s = |k: &str, fallback: &str| -> Option<String> {
                match e.get(k) {
                    Some(Value::String(v)) if !v.is_empty() => Some(v.clone()),
                    Some(Value::String(_)) | Some(Value::Null) | None => Some(fallback.to_owned()),
                    _ => None,
                }
            };
            lines.push(format!(
                "{} status={} holder={} drift={} checkpoint={} route={} updated={} objective={}",
                e.get("run_id")?.as_str()?,
                e.get("status")?.as_str()?,
                e.get("holder")?.as_str()?,
                s("drift", "unknown")?,
                s("first_unfinished", "none")?,
                s("route_command", "unknown")?,
                s("updated_at", "unknown")?,
                s("objective", "not rendered")?,
            ));
        }
        if entries.len() > LISTED_ENTRY_LIMIT {
            lines.push(format!(
                "listed packets truncated: {} more",
                entries.len() - LISTED_ENTRY_LIMIT
            ));
        }
        Some(json!({"lines": lines}))
    }

    fn review_checkpoint_gate(obj: &Map<String, Value>) -> Option<Value> {
        let gates = HookResumeRefusalPolicy::str_vec(obj.get("gates")?)?;
        let checkpoint = obj.get("checkpoint")?.as_str()?;
        let review_gate = obj.get("review_gate")?.as_str()?;
        let Some(review_idx) = gates.iter().position(|g| g.as_str() == review_gate) else {
            return Some(json!({"action": "skip"}));
        };
        if checkpoint != "finish" {
            let Some(cp_idx) = gates.iter().position(|g| g.as_str() == checkpoint) else {
                return Some(json!({"action": "skip"}));
            };
            if cp_idx <= review_idx {
                return Some(json!({"action": "skip"}));
            }
        }
        Some(json!({"action": "check_attestation"}))
    }
}

#[cfg(test)]
#[path = "hook_resume_policy_tests.rs"]
mod tests;
