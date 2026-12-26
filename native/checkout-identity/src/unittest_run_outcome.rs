//! owner: unittest receipt eligibility and CLI exit projection;
//! allowed imports: serde_json; forbidden imports: files, processes and test discovery;
//! callers/tests: completion_process and test_agent_unittest_result_policy_native;
//! verification: focused unittest result tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let ok = payload.get("runner_ok")?.as_bool()?;
    let executed = payload
        .get("tests_run")?
        .as_u64()?
        .checked_sub(payload.get("skipped_methods")?.as_u64()?)?
        .checked_sub(payload.get("expected_failures")?.as_u64()?)?;
    Some(json!({
        "executed": executed,
        "successful": ok && executed > 0,
        "exit_code": if ok { 0 } else { 1 }
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_executed_methods_cannot_prove_success() {
        let mut counts =
            json!({"runner_ok":true,"tests_run":2,"skipped_methods":1,"expected_failures":1});
        assert_eq!(
            project(&counts),
            Some(json!({"executed":0,"successful":false,"exit_code":0}))
        );
        counts["tests_run"] = json!(1);
        assert_eq!(project(&counts), None);
    }
}
