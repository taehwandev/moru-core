//! owner: dispatch launch evidence selection; allowed imports: serde_json and std;
//! forbidden imports: filesystem, process, environment and reservation writes;
//! callers/tests: completion_process and test_workflow_dispatch_launch_policy_native;
//! verification: focused launch policy tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let reusable = payload.get("reusable")?.as_bool()?;
    let reserved = payload.get("reserved")?.as_bool()?;
    let has_token = payload.get("has_token")?.as_bool()?;
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let action = match (reusable, reserved, has_token) {
        (true, _, _) => "reuse",
        (false, false, _) => "reserve",
        (false, true, true) => "verify",
        (false, true, false) => "reject",
    };
    Some(json!({"action": action}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reserved_evidence_needs_local_verification() {
        let mut facts = json!({"reusable":false,"reserved":true,"has_token":false});
        assert_eq!(plan(&facts), Some(json!({"action":"reject"})));
        facts["has_token"] = json!(true);
        assert_eq!(plan(&facts), Some(json!({"action":"verify"})));
        facts["reusable"] = json!(1);
        assert_eq!(plan(&facts), None);
    }
}
