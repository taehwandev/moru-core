//! owner: Pure mailbox task continuation binding validation, writable-scope admission, completion-binding checks, and Stop readiness evaluation for Unit #6.
//! allowed imports: serde_json, sha2.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_mailbox_task_binding, and mailbox parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

const WRITABLE_EFFECTS: [&str; 4] = ["local_write", "git_write", "external_write", "destructive"];
const COMPLETABLE_RUN_STATES: [&str; 5] =
    ["running", "paused", "resuming", "interrupted", "completed"];
const PARTIAL_PHASES: [&str; 4] = ["scoped", "acting", "verifying", "reviewing"];

pub(super) struct MailboxTaskBindingPolicy;

impl MailboxTaskBindingPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "mailbox-task-binding-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "admit_writable_scope" if obj.len() == 7 => Self::admit_writable_scope(obj),
            "validate_task_packet" if obj.len() == 7 => Self::validate_task_packet(obj),
            "validate_completion_binding" if obj.len() == 11 => {
                Self::validate_completion_binding(obj)
            }
            "stop_readiness" if obj.len() == 6 => Self::stop_readiness(obj),
            "awaits_review" if obj.len() == 6 => Self::awaits_review(obj),
            _ => None,
        }
    }

    fn admit_writable_scope(obj: &Map<String, Value>) -> Option<Value> {
        let read_only = obj.get("read_only")?.as_bool()?;
        let route_min_effect = obj.get("route_min_effect")?.as_str()?;
        let schema_valid = obj.get("envelope_schema_valid")?.as_bool()?;
        let present = obj.get("envelope_present")?.as_bool()?;
        let has_failures = obj.get("envelope_has_failures")?.as_bool()?;
        let effective = obj.get("effective_effect")?.as_str()?;

        if read_only
            || route_min_effect == "read"
            || !schema_valid
            || !present
            || has_failures
            || !WRITABLE_EFFECTS.contains(&effective)
        {
            return Some(json!({
                "ok": false,
                "error": "task continuation needs an admitted writable scope",
            }));
        }
        Some(json!({"ok": true, "error": ""}))
    }

    fn validate_task_packet(obj: &Map<String, Value>) -> Option<Value> {
        let packet_kind = obj.get("packet_kind")?.as_str()?;
        let expired = obj.get("expired")?.as_bool()?;
        let source_run_id = obj.get("source_run_id")?.as_str()?;
        let evidence_fp = obj.get("evidence_fingerprint")?.as_str()?;
        let packet_req_fp = obj.get("packet_request_fp")?.as_str()?;
        let binding_req_fp = obj.get("binding_request_fp")?.as_str()?;

        if packet_kind != "task" || expired {
            return Some(json!({
                "ok": false,
                "error": "only a live execution-bound task can continue",
            }));
        }
        let expected_ev_fp = format!(
            "{:x}",
            Sha256::digest(format!("{source_run_id}/preflight.json").as_bytes())
        );
        if evidence_fp != expected_ev_fp || packet_req_fp != binding_req_fp {
            return Some(json!({
                "ok": false,
                "error": "message is outside the current authorized request",
            }));
        }
        Some(json!({
            "ok": true,
            "error": "",
            "expected_evidence_fingerprint": expected_ev_fp,
        }))
    }

    fn validate_completion_binding(obj: &Map<String, Value>) -> Option<Value> {
        let evidence_rel = obj.get("evidence_relative")?.as_str()?;
        let run_local_valid = obj.get("run_local_valid")?.as_bool()?;
        let run_found = obj.get("run_found")?.as_bool()?;
        let run_id_matches = obj.get("run_id_matches")?.as_bool()?;
        let run_state = obj.get("run_state")?.as_str()?;
        let project_matches = obj.get("project_matches")?.as_bool()?;
        let session_matches = obj.get("session_matches")?.as_bool()?;
        let preflight_req_fp = obj.get("preflight_request_fp")?.as_str()?;
        let run_req_fp = obj.get("run_request_fp")?.as_str()?;
        let binding_req_fp = obj.get("binding_request_fp")?.as_str()?;

        let file_name = evidence_rel.rsplit('/').next().unwrap_or("");
        if evidence_rel.starts_with('/') || file_name != "preflight.json" || !run_local_valid {
            return Some(json!({
                "ok": false,
                "error": "task completion needs a valid run-local evidence binding",
            }));
        }
        if !run_found || !run_id_matches {
            return Some(json!({
                "ok": false,
                "error": "task completion bound run is missing",
            }));
        }
        if !COMPLETABLE_RUN_STATES.contains(&run_state) {
            return Some(json!({
                "ok": false,
                "error": format!("task completion unavailable for bound run state: {run_state}"),
            }));
        }
        if !project_matches {
            return Some(json!({
                "ok": false,
                "error": "task completion project binding has changed",
            }));
        }
        if !session_matches {
            return Some(json!({
                "ok": false,
                "error": "task completion session binding is missing or stale",
            }));
        }
        if preflight_req_fp != binding_req_fp || run_req_fp != binding_req_fp {
            return Some(json!({
                "ok": false,
                "error": "task completion request binding has changed",
            }));
        }
        Some(json!({"ok": true, "error": ""}))
    }

    fn stop_readiness(obj: &Map<String, Value>) -> Option<Value> {
        let stop_payload = obj.get("stop_payload")?.as_object()?;
        let review_pending = obj.get("review_approval_pending")?.as_bool()?;
        let has_evidence = obj.get("has_evidence")?.as_bool()?;
        let independent_work = obj.get("independent_work")?.as_bool()?;
        let cont = obj.get("continuation")?.as_object()?;

        let blocked_flag = [
            "stop_hook_active",
            "user_interrupted",
            "interrupted",
            "approval_pending",
            "waiting_for_approval",
        ]
        .iter()
        .any(|key| Self::is_truthy(stop_payload.get(*key)));
        let reason_ok = match stop_payload.get("stop_reason") {
            None | Some(Value::Null) => true,
            Some(Value::String(s)) => matches!(s.as_str(), "" | "end_turn" | "completed"),
            _ => false,
        };
        let signal_ready = !blocked_flag && reason_ok && !review_pending;
        if !signal_ready || !has_evidence {
            return Some(json!({"signal_ready": signal_ready, "ready": false}));
        }
        let phase = cont.get("phase").and_then(Value::as_str).unwrap_or("");
        let has_remaining = cont
            .get("has_remaining_work")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let has_blockers = cont
            .get("has_blockers")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let has_mutation_pending = cont
            .get("has_mutation_pending")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let partial = independent_work && PARTIAL_PHASES.contains(&phase) && has_remaining;
        let ready = !(phase == "blocked" || (has_blockers && !partial) || has_mutation_pending);
        Some(json!({"signal_ready": true, "ready": ready}))
    }

    fn awaits_review(obj: &Map<String, Value>) -> Option<Value> {
        let record_sid = obj.get("record_session_id")?.as_str()?;
        let record_status = obj.get("record_status")?.as_str()?;
        let expires_at = obj.get("expires_at")?.as_f64()?;
        let session_id = obj.get("session_id")?.as_str()?;
        let now = obj.get("now")?.as_f64()?;
        if !expires_at.is_finite() || !now.is_finite() {
            return None;
        }
        let awaits = record_sid == session_id && record_status == "pending" && expires_at > now;
        Some(json!({"awaits": awaits}))
    }

    fn is_truthy(val: Option<&Value>) -> bool {
        match val {
            None | Some(Value::Null) => false,
            Some(Value::Bool(b)) => *b,
            Some(Value::Number(n)) => n.as_f64().is_some_and(|v| v != 0.0),
            Some(Value::String(s)) => !s.is_empty(),
            Some(Value::Array(a)) => !a.is_empty(),
            Some(Value::Object(m)) => !m.is_empty(),
        }
    }
}

#[cfg(test)]
#[path = "mailbox_task_binding_policy_tests.rs"]
mod tests;
