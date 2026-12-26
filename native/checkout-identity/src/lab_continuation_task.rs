//! owner: Lab run matching; allowed imports: std and serde_json;
//! forbidden imports: I/O, process execution, runtime or permission handling;
//! callers/tests: guarded completion probe, agent_lab_worker and its fixtures;
//! verification: exact run positions, duplicate and missing worker IDs.

use serde_json::{json, Value};
use std::collections::HashMap;

pub(super) fn select(payload: &Value) -> Option<Value> {
    let runs = payload.get("run_ids")?.as_array()?;
    let rows = payload.get("row_ids")?.as_array()?;
    if payload.as_object()?.len() != 2
        || runs.is_empty()
        || runs.len() > rows.len()
        || rows.len() > 4096
    {
        return None;
    }
    let mut positions = HashMap::with_capacity(rows.len());
    for (index, row) in rows.iter().enumerate() {
        let id = row.as_str()?;
        if !(1..=96).contains(&id.len())
            || !id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._:-".contains(&c))
            || positions.insert(id, index).is_some()
        {
            return None;
        }
    }
    // Removing each match also declines duplicate registry keys. Python
    // resolves missing, ambiguous and restored sessions from the original rows.
    let mut indices = Vec::with_capacity(runs.len());
    for run in runs {
        indices.push(positions.remove(run.as_str()?)?);
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_workers_in_registry_order_and_keeps_original_row_offsets() {
        let rows: Vec<_> = (0..4096).map(|n| format!("worker-{n}")).collect();
        let mut request = json!({"run_ids": ["worker-4095", "worker-0"], "row_ids": rows});
        assert_eq!(select(&request), Some(json!({"indices": [4095, 0]})));
        request["row_ids"]
            .as_array_mut()
            .unwrap()
            .push(json!("extra"));
        assert_eq!(select(&request), None);
    }

    #[test]
    fn declines_ambiguous_missing_or_unsupported_workers() {
        for request in [
            json!({"run_ids": ["a"], "row_ids": ["a", "a"]}),
            json!({"run_ids": ["a", "a"], "row_ids": ["a", "b"]}),
            json!({"run_ids": ["a"], "row_ids": ["b"]}),
            json!({"run_ids": ["a"], "row_ids": [null]}),
            json!({"run_ids": [""], "row_ids": [""]}),
            json!({"run_ids": ["two words"], "row_ids": ["two words"]}),
            json!({"run_ids": ["a"], "row_ids": ["a"], "extra": 1}),
        ] {
            assert_eq!(select(&request), None);
        }
    }
}
