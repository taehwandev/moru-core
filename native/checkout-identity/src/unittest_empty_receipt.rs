//! owner: unittest receipts without ID events; allowed imports: std, serde_json;
//! forbidden imports: process, filesystem, environment; callers/tests: completion_process,
//! test_agent_unittest_result_policy_native; verification: rustfmt and count fixtures.

use serde_json::{json, Value};

pub(super) fn project(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 5 {
        return None;
    }
    let run = input.get("tests_run")?.as_u64()?;
    let skipped = input.get("skipped_methods")?.as_u64()?;
    let expected = input.get("expected_failures")?.as_u64()?;
    let skips = input.get("skip_events")?.as_u64()?;
    let ok = input.get("was_successful")?.as_bool()?;
    // Subtest skips contribute to the receipt, but do not remove a method.
    let executed = run.checked_sub(skipped)?.checked_sub(expected)?;
    if skipped > skips {
        return None;
    }
    Some(json!({
        "successful": ok && executed > 0,
        "passed_ids": [], "failed_ids": [],
        "passed_selectors": [], "failed_selectors": [],
        "ids_complete": true, "passed_count": 0, "skip_events": skips
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_whole_methods_reduce_execution() {
        let mut facts = json!({"tests_run": 2, "skipped_methods": 1, "skip_events": 3,
            "expected_failures": 1, "was_successful": true});
        assert_eq!(project(&facts).unwrap()["successful"], false);
        facts["skipped_methods"] = json!(0);
        assert_eq!(project(&facts).unwrap()["successful"], true);
        facts["tests_run"] = json!(0);
        assert!(project(&facts).is_none());
        facts["tests_run"] = json!(true);
        assert!(project(&facts).is_none());
    }
}
