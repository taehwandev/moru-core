//! owner: Pure cancellation receipt validation, no-change scope refusal, settlement refusal selection, and transfer-check dispatch for Unit #5.
//! allowed imports: serde_json, crate::text::Text, and private hook_transfer_validate_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_transfer_cancel, agent_transfer_validate, and hook lifecycle parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_transfer_validate_policy.rs"]
mod hook_transfer_validate_policy;

use crate::text::Text;
use hook_transfer_validate_policy::HookTransferValidatePolicy;
use serde_json::{json, Map, Value};

const TRANSFERRED: &str = "transferred_to_completed_linked_worktree";
const NO_CHANGE: &str = "no_change_required";
const ABANDONED: &str = "abandoned_without_completion";

pub(super) struct HookTransferCancelPolicy;

impl HookTransferCancelPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-transfer-cancel-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_receipt" if obj.len() == 4 => Self::validate_receipt(obj),
            "recorded_scope_refusal" if obj.len() == 2 => Self::recorded_scope_refusal(obj),
            "settlement_refusal" if obj.len() == 7 => Self::settlement_refusal(obj),
            "validate_transfer_checks" if obj.len() == 6 => {
                HookTransferValidatePolicy::validate_transfer_checks(obj)
            }
            _ => None,
        }
    }

    fn validate_receipt(obj: &Map<String, Value>) -> Option<Value> {
        let cancel = obj.get("cancellation")?.as_object()?;
        let source_run_id = Self::opt_str(obj.get("source_run_id")?)?;
        let request_fp = Self::opt_str(obj.get("request_fingerprint")?)?;
        let fail = |msg: &str, needs_ts: bool| {
            Some(json!({"failure": msg, "needs_timestamp_check": needs_ts}))
        };
        match cancel.get("schema_version") {
            Some(Value::Number(n)) if n.as_i64() == Some(1) => {}
            Some(Value::Bool(_)) => return None,
            Some(Value::Number(n)) if n.as_f64() == Some(1.0) => return None,
            _ => return fail("cancellation receipt schema_version must be 1", false),
        }
        if cancel.get("status").and_then(Value::as_str) != Some("cancelled") {
            return fail("cancellation receipt status must be cancelled", false);
        }
        let Some(reason) = cancel.get("reason").and_then(Value::as_str) else {
            return fail(
                "cancellation receipt reason is not a completed linked-worktree transfer or a proven no-change close",
                false,
            );
        };
        if !matches!(reason, TRANSFERRED | NO_CHANGE | ABANDONED) {
            return fail(
                "cancellation receipt reason is not a completed linked-worktree transfer or a proven no-change close",
                false,
            );
        }
        let mut req_fields: Vec<&str> = vec!["source_run_id"];
        if reason == ABANDONED {
            req_fields.push("operator_reason");
        }
        if reason == TRANSFERRED {
            req_fields.push("replacement_run_id");
        }
        for field in req_fields {
            let ok = cancel
                .get(field)
                .and_then(Value::as_str)
                .map_or(false, |s| !Text::py_strip(s).is_empty());
            if !ok {
                return fail(
                    &format!("cancellation receipt {field} must be a non-empty string"),
                    false,
                );
            }
        }
        if reason == NO_CHANGE {
            match cancel.get("recorded_changed_scope") {
                Some(Value::Number(n)) if n.as_i64() == Some(0) => {}
                Some(Value::Bool(_)) => return None,
                Some(Value::Number(n)) if n.as_f64() == Some(0.0) => return None,
                _ => return fail(
                    "cancellation receipt recorded_changed_scope must be 0 for a no-change close",
                    false,
                ),
            }
        }
        if !cancel
            .get("request_fingerprint")
            .and_then(Value::as_str)
            .map_or(false, Self::is_sha256)
        {
            return fail(
                "cancellation receipt request_fingerprint must be a SHA-256 hex digest",
                false,
            );
        }
        let Some(created_at) = cancel.get("created_at").and_then(Value::as_str) else {
            return fail(
                "cancellation receipt created_at must be a timezone-aware timestamp",
                false,
            );
        };
        if Text::py_strip(created_at).is_empty() {
            return fail(
                "cancellation receipt created_at must be a timezone-aware timestamp",
                false,
            );
        }
        let needs_ts = !HookTransferValidatePolicy::is_aware_iso_timestamp(created_at);
        if !cancel
            .get("verified_worktree_signature")
            .and_then(Value::as_str)
            .map_or(false, Self::is_sha256)
        {
            return fail(
                "cancellation receipt verified_worktree_signature must be a SHA-256 hex digest",
                needs_ts,
            );
        }
        if let Some(expected_id) = source_run_id {
            if cancel.get("source_run_id").and_then(Value::as_str) != Some(expected_id) {
                return fail(
                    "cancellation receipt source_run_id does not match the bound source run",
                    needs_ts,
                );
            }
        }
        if let Some(expected_fp) = request_fp {
            if cancel.get("request_fingerprint").and_then(Value::as_str) != Some(expected_fp) {
                return fail(
                    "cancellation receipt request_fingerprint does not match the bound source run",
                    needs_ts,
                );
            }
        }
        Some(json!({"failure": Value::Null, "needs_timestamp_check": needs_ts}))
    }

    fn recorded_scope_refusal(obj: &Map<String, Value>) -> Option<Value> {
        let changed = obj.get("changed")?;
        if changed.is_null() {
            return Some(json!({
                "refusal": [
                    "this run's continuation packet is missing or unreadable, so nothing proves it recorded no change (a pruned run directory, or evidence kept outside a per-run directory, leaves no packet)",
                    "complete the review hook and finish, or reclaim the run with the stale-run maintenance sweep",
                ]
            }));
        }
        let count = changed.as_u64()?;
        if count == 0 {
            Some(json!({"refusal": Value::Null}))
        } else {
            Some(json!({
                "refusal": [
                    format!("this run recorded {count} changed path(s), so it is not a no-change run"),
                    "complete the review hook and finish instead of cancelling",
                ]
            }))
        }
    }

    fn settlement_refusal(obj: &Map<String, Value>) -> Option<Value> {
        let refusals = obj.get("refusals")?.as_array()?;
        let state = obj.get("state")?.as_str()?;
        let cancellable = obj.get("is_cancellable_state")?.as_bool()?;
        let require_owner = obj.get("require_owner")?.as_bool()?;
        let owner_recorded = obj.get("owner_is_recorded")?.as_bool()?;
        let owner_matches = obj.get("owner_matches_process")?.as_bool()?;
        let refusal = if let Some(last) = refusals.last() {
            last.as_str()?.to_owned()
        } else if matches!(state, "completed" | "cancelled") {
            format!("source run is {state}, which cannot be cancelled")
        } else if !state.is_empty() && !cancellable {
            format!("source run is {state}, which cannot be cancelled yet")
        } else if require_owner && owner_recorded && !owner_matches {
            "source run is owned by another runtime process, not this session; \
             the checkout was not the obstacle, so a rerun from here will not \
             help -- settle it from the session that holds it"
                .to_owned()
        } else {
            "source run changed before the cancellation transition; rerun the cancellation"
                .to_owned()
        };
        Some(json!({"refusal": refusal}))
    }

    fn is_sha256(s: &str) -> bool {
        let b = s.as_bytes();
        b.len() == 64 && b.iter().all(|&c| matches!(c, b'0'..=b'9' | b'a'..=b'f'))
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
#[path = "hook_transfer_cancel_policy_tests.rs"]
mod tests;
