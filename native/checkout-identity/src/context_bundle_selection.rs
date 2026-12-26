// owner: local context memory ranking; allowed imports: serde_json and std;
// forbidden imports: filesystem, process, environment, network;
// callers/tests: completion_process.rs, test_agent_context_bundle_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_agent_context_bundle*.py'

use serde_json::{json, Value};

pub(super) struct ContextBundleSelection;

impl ContextBundleSelection {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let scores = payload.get("scores")?.as_array()?;
        let limit = payload.get("max_items")?.as_u64()?;
        if payload.as_object()?.len() != 2 || limit != 3 || !(4..=4096).contains(&scores.len()) {
            return None;
        }
        let mut best: Vec<(usize, u64)> = Vec::with_capacity(limit as usize);
        for (index, value) in scores.iter().enumerate() {
            let score = value.as_u64()?;
            if score == 0 {
                return None;
            }
            // A later tie may never displace an earlier candidate.
            let rank = best.partition_point(|&(_, previous)| previous >= score);
            if rank < limit as usize {
                if best.len() == limit as usize {
                    best.pop();
                }
                best.insert(rank, (index, score));
            }
        }
        let indices: Vec<_> = best.into_iter().map(|(index, _)| index).collect();
        Some(json!({"indices": indices}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stable_winners_and_invalid_tail() {
        let plan =
            |scores: Value| ContextBundleSelection::plan(&json!({"scores":scores,"max_items":3}));
        assert_eq!(
            plan(json!([2, 1, 2, 3, 2])),
            Some(json!({"indices":[3,0,2]}))
        );
        for scores in [
            json!([4, 3, 2, true]),
            json!([4, 3, 2, 0]),
            json!([1, 2, 3, -1]),
        ] {
            assert_eq!(plan(scores), None);
        }
    }
}
