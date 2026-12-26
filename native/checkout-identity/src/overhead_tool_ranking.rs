// owner: overhead tool ranking; allowed imports: OverheadAggregate, serde_json, std;
// forbidden imports: filesystem, environment, network, subprocess;
// callers/tests: completion_process.rs, test_moru_overhead_report_policy_native.py;
// verification: python3 -m unittest discover -s tests -p 'test_moru_overhead_report*.py'

use crate::overhead_aggregate::OverheadAggregate;
use serde_json::{json, Value};
use std::cmp::Reverse;

pub(super) struct ToolRanking;

impl ToolRanking {
    pub(super) fn plan(payload: &Value) -> Option<Value> {
        let counts = payload.get("counts")?.as_array()?;
        if payload.as_object()?.len() != 1 || !(26..=4096).contains(&counts.len()) {
            return None;
        }
        let mut values = Vec::with_capacity(counts.len());
        for (position, count) in counts.iter().enumerate() {
            let count = count.as_i64()?;
            if count < 0 {
                return None;
            }
            values.push((Reverse(count), position, ()));
        }
        let indices: Vec<_> = OverheadAggregate::rank_counts(values, 25)
            .into_iter()
            .map(|(_, index, _)| index)
            .collect();
        Some(json!({"indices": indices}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn late_winner_displaces_last_tie_only() {
        let mut counts = vec![1; 27];
        counts[26] = 2;
        let expected: Vec<_> = std::iter::once(26).chain(0..24).collect();
        assert_eq!(
            ToolRanking::plan(&json!({"counts":counts})),
            Some(json!({"indices":expected}))
        );
        counts[25] = -1;
        assert!(ToolRanking::plan(&json!({"counts":counts})).is_none());
    }
}
