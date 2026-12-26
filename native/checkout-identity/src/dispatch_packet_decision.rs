//! owner: worker packet status and next action source; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_workflow_dispatch_policy_native;
//! verification: focused worker packet tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn decide(payload: &Value) -> Option<Value> {
    let admitted = payload.get("status")?.as_str()?;
    let failed = payload.get("failed")?.as_bool()?;
    let malformed = payload.get("malformed")?.as_bool()?;
    let blocked = payload.get("blocked")?.as_bool()?;
    let recovery = payload.get("recovery")?.as_bool()?;
    let supplied = payload.get("supplied")?.as_bool()?;
    if payload.as_object()?.len() != 6
        || !matches!(admitted, "ok" | "findings" | "blocked" | "needs_inspection")
    {
        return None;
    }
    let status = if malformed {
        "needs_inspection"
    } else if failed || (blocked && admitted == "ok") {
        "blocked"
    } else {
        admitted
    };
    let action = if recovery {
        "recovery"
    } else if supplied {
        "worker"
    } else if matches!(status, "ok" | "findings") {
        "integrate"
    } else {
        "inspect"
    };
    Some(json!({"status":status,"action":action}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn malformed_overrides_failure_and_recovery_overrides_worker() {
        let mut facts = json!({"status":"ok","failed":true,"malformed":true,
                               "blocked":true,"recovery":true,"supplied":true});
        assert_eq!(
            decide(&facts),
            Some(json!({"status":"needs_inspection","action":"recovery"}))
        );
        facts["blocked"] = json!(1);
        assert_eq!(decide(&facts), None);
    }
}
