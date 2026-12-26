//! owner: pre-admission dispatch guardian launch arguments and frame admission.
//! allowed imports: serde_json and DispatchGuardianPolicy.
//! forbidden imports: filesystem, processes, environment, locks and receipts.
//! callers/tests: completion_process, workflow_dispatch_process, test_workflow_dispatch_guardian_policy_native.
//! verification: focused guardian and cancellation tests and rustfmt --check --edition 2021.

use super::dispatch_guardian_policy::DispatchGuardianPolicy;
use serde_json::{json, Value};

pub(super) fn plan(input: &Value) -> Option<Value> {
    let fields = input.as_object()?;
    if fields.len() != 4 {
        return None;
    }
    let python = fields.get("python")?.as_str()?;
    let guardian = fields.get("guardian")?.as_str()?;
    let frame = json!({
        "mode": "payload_check",
        "payload_bytes": fields.get("payload_bytes")?.as_u64()?,
        "payload_limit": 2 * 1024 * 1024,
        "ends_with_newline": fields.get("ends_with_newline")?.as_bool()?,
    });
    let admission = DispatchGuardianPolicy::probe("dispatch-guardian-outcome-classify", &frame)?;
    if !admission.get("valid")?.as_bool()? {
        return Some(admission);
    }
    Some(json!({
        "valid": true, "error": "",
        "legacy": [python, guardian],
        "native": [guardian, "--dispatch-guardian"]
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_frames_never_produce_launch_arguments() {
        let mut request = json!({"python":"py","guardian":"g","payload_bytes":2097152,
                                 "ends_with_newline":true});
        assert_eq!(
            plan(&request).unwrap()["native"],
            json!(["g", "--dispatch-guardian"])
        );
        request["payload_bytes"] = json!(2097153);
        assert_eq!(
            plan(&request).unwrap()["error"],
            "worker_launch_payload_too_large"
        );
        request["payload_bytes"] = json!(1);
        request["ends_with_newline"] = json!(false);
        assert_eq!(
            plan(&request),
            Some(json!({"valid":false,"error":"truncated_payload"}))
        );
    }
}
