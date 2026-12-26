//! owner: ordered offline provider/case scoring and rollup.
//! allowed imports: serde_json and sibling behavior_eval_policy.
//! forbidden imports: filesystem, providers, environment, processes and clocks.
//! callers/tests: completion_process and test_agent_behavior_eval_policy_native.
//! verification: rustfmt and focused Python matrix parity tests.

use super::behavior_eval_policy::BehaviorEvalPolicy;
use serde_json::{json, Value};

pub(super) fn grade(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=512).contains(&rows.len()) {
        return None;
    }
    let mut results = Vec::with_capacity(rows.len());
    for row in rows {
        if row.as_object()?.len() != 4 || row.get("case")?.get("artifacts").is_some() {
            return None;
        }
        row.get("artifact_failures")?.as_array()?;
        results.push(BehaviorEvalPolicy::probe("behavior-eval-grade-trace", row)?);
    }
    let mut batch = json!({});
    batch["results"] = Value::Array(results);
    let rollup = BehaviorEvalPolicy::probe("behavior-eval-project-report", &batch)?;
    batch["rollup"] = rollup;
    Some(batch)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_missing_runs_and_declines_malformed_batches() {
        let row =
            json!({"provider":"codex","case":{"id":"c1"},"events":null,"artifact_failures":[]});
        let mut input = json!({"rows":[row, row]});
        let report = grade(&input).unwrap();
        assert_eq!(report["rollup"]["failed"], 2);
        assert_eq!(report["results"][1]["failures"], json!(["missing_run"]));
        input["rows"][1]["events"] = json!(false);
        assert!(grade(&input).is_none());
    }
}
