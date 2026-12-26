//! owner: required document reason precedence.
//! allowed imports: std and serde_json. forbidden imports: environment, process and filesystem.
//! callers/tests: completion_process, workflow_route and test_workflow_doc_attribution.
//! verification: all membership combinations, malformed inputs and exact fallback.
use serde_json::{json, Value};

// Columns: core, command, concern, surface, graph, gate, platform, discipline.
// The first matching column wins. Index 8 denotes the route profile.
const WIDTH: usize = 8;

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("memberships")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.is_empty() || rows.len() > 256 {
        return None;
    }
    let mut slots = Vec::with_capacity(rows.len());
    for row in rows {
        let flags = row.as_array()?;
        if flags.len() != WIDTH || !flags.iter().all(Value::is_boolean) {
            return None;
        }
        let slot = flags.iter().position(|flag| flag.as_bool() == Some(true));
        slots.push(slot.unwrap_or(WIDTH));
    }
    Some(json!({"slots": slots}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_memberships() {
        let rows: Vec<Vec<bool>> = (0u32..256)
            .map(|mask| (0..WIDTH).map(|i| mask & (1 << i) != 0).collect())
            .collect();
        let slots: Vec<_> = (0u32..256)
            .map(|mask| mask.trailing_zeros().min(8))
            .collect();
        assert_eq!(
            select(&json!({"memberships": rows})),
            Some(json!({"slots": slots}))
        );
    }

    #[test]
    fn malformed_later_flags_decline_the_batch() {
        let row = json!([true, false, false, false, false, false, false, 0]);
        assert!(select(&json!({"memberships": [row]})).is_none());
        assert!(select(&json!({"memberships": [[true]]})).is_none());
    }
}
