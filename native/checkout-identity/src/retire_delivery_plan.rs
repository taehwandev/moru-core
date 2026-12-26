// owner: delivery retirement checkout and evidence plan; allowed imports: serde_json;
// forbidden imports: filesystem, Git, subprocess, environment;
// callers/tests: completion_process.rs, test_agent_retire_delivery_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_retire_delivery_policy_native.py'

use serde_json::{json, Value};

pub(super) struct RetirementPlan;

impl RetirementPlan {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let state = obj.get("state")?.as_str()?;
        let remote = obj.get("delete_remote")?.as_bool()?;
        let local = obj.get("local_only")?.as_bool()?;
        let integrate = obj.get("integrate")?.as_bool()?;
        if obj.len() != 4
            || [remote, local, integrate]
                .into_iter()
                .filter(|v| *v)
                .count()
                > 1
        {
            return None;
        }
        let attached = state == "attached";
        let allowed = attached || (state == "absent" && remote);
        Some(json!({
            "allowed": allowed,
            "attached": attached,
            "explicit_local": local || integrate,
            "summary": if remote { "verified local removal and remote removal" } else { "verified local removal" }
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn absent_requires_remote_followup() {
        let mut request =
            json!({"state":"absent","delete_remote":false,"local_only":false,"integrate":false});
        assert_eq!(
            RetirementPlan::evaluate(&request).unwrap()["allowed"],
            false
        );
        request["delete_remote"] = json!(true);
        assert_eq!(RetirementPlan::evaluate(&request).unwrap()["allowed"], true);
        request["state"] = json!("locked");
        assert_eq!(
            RetirementPlan::evaluate(&request).unwrap()["allowed"],
            false
        );
        request["local_only"] = json!(true);
        assert!(RetirementPlan::evaluate(&request).is_none());
    }
}
