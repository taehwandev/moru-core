//! owner: Pure resume refusal formatting and guidance selection for HookResumePolicy.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_resume_policy and hook resume parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 512;

pub(super) struct HookResumeRefusalPolicy;

impl HookResumeRefusalPolicy {
    pub(super) fn format_refusal(obj: &Map<String, Value>) -> Option<Value> {
        let result = obj.get("result")?.as_str()?;
        let reason = obj.get("reason")?.as_str()?;
        let run_id = obj.get("run_id")?.as_str()?;
        let holder = obj.get("holder_state")?.as_str()?;
        let signals = Self::str_vec(obj.get("changed_signals")?)?;
        let paths = Self::str_vec(obj.get("affected_paths")?)?;

        let label = if reason.is_empty() { result } else { reason };
        let mut lines = vec![format!("refusal reason: {label}")];
        if !run_id.is_empty() {
            lines.push(format!("run: {run_id}"));
        }
        if !holder.is_empty() {
            lines.push(format!("holder state: {holder}"));
        }
        if !signals.is_empty() {
            lines.push(format!(
                "changed signals: {}",
                Self::py_list_repr(&signals)?
            ));
        }
        if !paths.is_empty() {
            let capped: Vec<String> = paths.into_iter().take(8).collect();
            lines.push(format!("affected paths: {}", Self::py_list_repr(&capped)?));
        }
        if let Some(guidance) =
            Self::reason_guidance(reason).or_else(|| Self::refusal_guidance(result))
        {
            lines.push(guidance.to_owned());
        }
        Some(json!({"lines": lines}))
    }

    pub(super) fn py_list_repr(items: &[String]) -> Option<String> {
        let mut out = String::from("[");
        for (i, item) in items.iter().enumerate() {
            if item
                .chars()
                .any(|c| c == '\'' || c == '\\' || c.is_control())
            {
                return None;
            }
            if i > 0 {
                out.push_str(", ");
            }
            out.push('\'');
            out.push_str(item);
            out.push('\'');
        }
        out.push(']');
        Some(out)
    }

    pub(super) fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }

    fn reason_guidance(reason: &str) -> Option<&'static str> {
        match reason {
            "run_id_not_unfinished" => Some(
                "no unfinished packet in this checkout has that run id; `resume --list` names the \
                 ones there are, since the run may have finished, been cancelled, or belong to \
                 another checkout",
            ),
            _ => None,
        }
    }

    fn refusal_guidance(result: &str) -> Option<&'static str> {
        match result {
            "not_found" => {
                Some("no unfinished continuation packet for this checkout; start a fresh run")
            }
            "live_owner_refused" => Some(
                "the targeted packet's run still has a live owner; resume never substitutes another task",
            ),
            "already_active_same_session" => Some(
                "the targeted run is already active in this runtime session and process; \
                 no claim was granted and no packet was resumed. Do not retry resume; \
                 the existing executor may continue with its original evidence; \
                 a concurrent worker must not act on this diagnostic",
            ),
            "owner_unproven_wait" => Some(
                "the targeted packet's owner cannot be proven dead and its fallback window has not expired",
            ),
            "drift_refused" => Some(
                "HEAD, worktree, rules, required docs, or a pending mutation moved since the last \
                 checkpoint. Inspect the current state, then use checkpoint --checkpoint-kind \
                 reconcile --phase acting --work-file <path> with this run's --evidence and an \
                 observed work summary including verification: []. Changed required guidance \
                 requires refreshing this action with start --evidence first. If another \
                 session owned this run, that reconcile is refused as owner_changed: read its \
                 intent and evidence with resume --references --run-id <id>, then start a \
                 fresh run with --continuation-scope from it and keep going.",
            ),
            "invalid_packet" => Some(
                "the targeted packet failed containment, schema, binding, or integrity validation; \
                 its prose is deliberately not rendered",
            ),
            "local_boundary_failed" => Some(
                "the targeted packet's project-local, Git-ignored boundary could not be proven",
            ),
            "rules_root_unavailable" => Some(
                "the rules root the targeted run was started against no longer exists (for example a \
                 removed worktree); it cannot be verified or resumed, so start a fresh run",
            ),
            "claim_lost" => Some("another session claimed this run between capture and commit"),
            "runtime_binding_refused" => Some(
                "the resume claim completed but could not bind the exact runtime session; \
                 no work summary was rendered",
            ),
            _ => None,
        }
    }
}
