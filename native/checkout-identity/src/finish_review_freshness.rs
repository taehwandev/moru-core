//! Owner: finish review cache identity comparison.
//! Allowed imports: serde_json. Forbidden imports: filesystem, Git, process and environment.
//! Callers/tests: completion_process, agent_finish_final_checks, test_finish_final_checks_native_callers.
//! Verification: both snapshots must match, including signatures and fingerprints.
use serde_json::{json, Value};

fn identity(value: &Value) -> Option<&Value> {
    let state = value.as_object()?;
    if state.len() != 3 {
        return None;
    }
    for key in ["head", "worktree_fingerprint", "worktree_signature"] {
        state.get(key)?.as_str()?;
    }
    Some(value)
}

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 4 {
        return None;
    }
    let project = identity(fields.get("project_git")?)?;
    let rules = identity(fields.get("rules_git")?)?;
    let recorded_project = identity(fields.get("recorded_project_git")?)?;
    let recorded_rules = identity(fields.get("recorded_rules_git")?)?;
    Some(json!({"fresh": project == recorded_project && rules == recorded_rules}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_both_complete_identities() {
        let state = json!({"head":"a","worktree_fingerprint":"b","worktree_signature":"c"});
        let mut input = json!({
            "project_git":state, "recorded_project_git":state,
            "rules_git":state, "recorded_rules_git":state
        });
        assert_eq!(probe(&input), Some(json!({"fresh":true})));
        for side in ["project_git", "rules_git"] {
            for field in ["head", "worktree_fingerprint", "worktree_signature"] {
                let mut changed = input.clone();
                changed[side][field] = json!("changed");
                assert_eq!(probe(&changed), Some(json!({"fresh":false})));
                changed[side][field] = Value::Null;
                assert_eq!(probe(&changed), None);
            }
        }
        input["extra"] = json!(true);
        assert_eq!(probe(&input), None);
    }
}
