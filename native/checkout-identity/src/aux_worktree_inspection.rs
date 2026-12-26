// owner: auxiliary worktree inspection verdict; allowed imports: serde_json;
// forbidden imports: filesystem, Git, subprocess, environment;
// callers/tests: completion_process.rs, test_agent_aux_worktrees_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_aux_worktrees*.py'

use serde_json::{json, Value};

pub(super) struct AuxWorktreeInspection;

impl AuxWorktreeInspection {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let checks = payload.as_object()?;
        for (index, (key, reason)) in [
            ("clean", "dirty or ignored files"),
            ("safe", "unsettled run or retained delivery"),
            (
                "merged",
                "HEAD is not merged into the default integration branch",
            ),
            ("owner_ok", "owning run is unsettled"),
            ("age_ok", "recent modification"),
            ("cwd_free", "process cwd in use"),
        ]
        .into_iter()
        .enumerate()
        {
            if !checks.get(key)?.as_bool()? {
                return (checks.len() == index + 1).then(|| json!({"reason":reason}));
            }
        }
        (checks.len() == 6).then(|| json!({"reason":""}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn incomplete_evidence_cannot_clear_a_checkout() {
        for invalid in [
            json!({"clean": true}),
            json!({"clean":1}),
            json!({"clean":false,"safe":true}),
        ] {
            assert!(AuxWorktreeInspection::evaluate(&invalid).is_none());
        }
        assert_eq!(
            AuxWorktreeInspection::evaluate(&json!({"clean":true,"safe":true,"merged":false})),
            Some(json!({"reason":"HEAD is not merged into the default integration branch"}))
        );
    }
}
