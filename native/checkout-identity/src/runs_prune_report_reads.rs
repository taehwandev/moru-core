//! owner: run pruning report read selection; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, deletion;
//! callers/tests: completion_process, test_runs_prune_policy_native;
//! verification: rustfmt and bounded preview fixtures.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let counts = payload.as_object()?;
    if counts.len() != 3 {
        return None;
    }
    let unfinished = counts.get("unfinished")?.as_u64()?;
    let unclassified = counts.get("unclassified")?.as_u64()?;
    let removable = counts.get("removable")?.as_u64()?;
    Some(json!({
        "preview_count": unfinished.min(5),
        "measure_unclassified": unclassified > 0,
        "measure_removable": removable > 0,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_and_strict() {
        let mut counts = json!({"unfinished": 6, "unclassified": 0, "removable": 2});
        assert_eq!(
            plan(&counts),
            Some(json!({
                "preview_count": 5, "measure_unclassified": false, "measure_removable": true
            }))
        );
        counts["unfinished"] = json!(-1);
        assert!(plan(&counts).is_none());
        counts["unfinished"] = json!(true);
        assert!(plan(&counts).is_none());
        counts["unfinished"] = json!(0);
        counts["apply"] = json!(true);
        assert!(plan(&counts).is_none());
    }
}
