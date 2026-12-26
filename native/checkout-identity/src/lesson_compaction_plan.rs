//! owner: lesson fold and stale selection after merging.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, clocks, locks, processes and writes.
//! callers/tests: completion_process, lesson_compaction_preview, test_lessons_compact_policy_native.
//! verification: focused lessons compaction tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) struct LessonCompactionPlan;

impl LessonCompactionPlan {
    pub(super) fn needs_fold(count: usize, canonical: bool) -> bool {
        count != 1 || !canonical
    }

    pub(super) fn select(payload: &Value) -> Option<Value> {
        let groups = payload.get("groups")?.as_array()?;
        if payload.as_object()?.len() != 1 || groups.len() > 4096 {
            return None;
        }
        let mut records = 0usize;
        let mut folds = Vec::new();
        let mut stale = Vec::new();
        for (index, group) in groups.iter().enumerate() {
            let [count, canonical, newly_stale] = group.as_array()?.as_slice() else {
                return None;
            };
            let count = usize::try_from(count.as_u64()?).ok()?;
            if count == 0 {
                return None;
            }
            records = records.checked_add(count)?;
            if Self::needs_fold(count, canonical.as_bool()?) {
                folds.push(index);
            }
            if newly_stale.as_bool()? {
                stale.push(index);
            }
        }
        Some(json!({"records": records, "folds": folds, "stale": stale}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stale_and_fold_are_independent() {
        let input = json!({"groups":[[1,true,true],[1,false,false],[2,true,true],[1,true,false]]});
        assert_eq!(
            LessonCompactionPlan::select(&input),
            Some(json!({"records":5,"folds":[1,2],"stale":[0,2]}))
        );
        assert_eq!(
            LessonCompactionPlan::select(&json!({"groups":[[1,1,false]]})),
            None
        );
        assert_eq!(
            LessonCompactionPlan::select(&json!({"groups":[[0,false,true]]})),
            None
        );
    }
}
