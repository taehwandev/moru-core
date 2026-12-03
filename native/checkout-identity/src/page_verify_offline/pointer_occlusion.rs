//! owner: offline pointer occlusion detection; allowed imports: typed JSON;
//! forbidden imports: browser, provider, filesystem/network I/O and user-facing repr;
//! callers/tests: floor_results and settle_input_items through invisible_blockers;
//! verification: six ordered probe groups, default reaches and fail-closed booleans.

use serde_json::{json, Value};

pub(super) fn indices(groups: &[Value]) -> Option<Value> {
    if groups.len() != 6 {
        return None;
    }
    let mut matches = Vec::new();
    for group in groups {
        let mut found = Vec::new();
        for (index, point) in group.as_array()?.iter().enumerate() {
            let row = point.as_object()?;
            if row.len() != 2 {
                return None;
            }
            if !truth(row.get("reaches")?)? && truth(row.get("invisible")?)? {
                found.push(index);
            }
        }
        matches.push(found);
    }
    Some(json!({"indices": matches}))
}

fn truth(value: &Value) -> Option<bool> {
    match value {
        Value::Null => Some(false),
        Value::Bool(value) => Some(*value),
        _ => None,
    }
}
