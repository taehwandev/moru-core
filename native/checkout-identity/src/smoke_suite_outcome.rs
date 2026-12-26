// owner: smoke suite replay and terminal output; allowed imports: SmokeChecksPolicy, serde_json;
// forbidden imports: filesystem, environment, subprocesses;
// callers/tests: completion_process.rs, test_run_smoke_checks_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_run_smoke_checks_policy_native.py'

use super::smoke_checks_policy::SmokeChecksPolicy;
use serde_json::{json, Value};

pub(super) struct SmokeSuiteOutcome;

impl SmokeSuiteOutcome {
    pub(super) fn project(payload: &Value) -> Option<Value> {
        if payload.as_object()?.len() != 1 {
            return None;
        }
        if let Some(code) = payload.get("returncode") {
            let code = i32::try_from(code.as_i64()?).ok()?;
            // Only a pre-setup decline permits replay. Signals are failures.
            return Some(json!({"exit_code": match code {
                125 => None,
                n if n < 0 => Some(1),
                n => Some(n),
            }}));
        }
        let failed = payload.get("assertion_failed")?.as_bool()?;
        // The CLI prints the original assertion, even when its message is empty.
        let text = SmokeChecksPolicy::closing_lines(failed.then_some("")).join("\n");
        Some(json!({"exit_code":i32::from(failed), "prefix":format!("\n{text}")}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_decline_permits_replay() {
        for (code, expected) in [(125, None), (-9, Some(1)), (0, Some(0)), (2, Some(2))] {
            assert_eq!(
                SmokeSuiteOutcome::project(&json!({"returncode":code})),
                Some(json!({"exit_code":expected}))
            );
        }
        assert!(SmokeSuiteOutcome::project(&json!({"returncode":true})).is_none());
    }
}
