//! owner: ACP review cancellation admission and checkpoint selection;
//! allowed imports: serde_json; forbidden imports: transport, process control, filesystem;
//! callers/tests: agent_review_acp, test_agent_review_acp_policy_native;
//! verification: focused ACP tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let created = fields.get("client_created")?.as_bool()?;
    let sent = fields.get("prompt_sent")?.as_bool()?;
    let interrupted = match fields.get("failure")?.as_str()? {
        "interrupt" => true,
        "timeout" | "invalid" => false,
        _ => return None,
    };
    let cancel = created && sent;
    Some(json!({
        "cancel": cancel,
        "checkpoint_event": cancel.then_some("review.cancel_requested"),
        "failure_code": interrupted.then_some("interrupted"),
    }))
}
