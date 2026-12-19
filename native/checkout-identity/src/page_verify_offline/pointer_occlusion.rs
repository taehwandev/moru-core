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
            if row
                .keys()
                .any(|key| !matches!(key.as_str(), "reaches" | "invisible"))
            {
                return None;
            }
            let reaches = truth(row.get("reaches").unwrap_or(&Value::Bool(true)))?;
            let invisible = truth(row.get("invisible").unwrap_or(&Value::Null))?;
            if !reaches && invisible {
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

#[test]
fn sparse_points_distinguish_missing_reach_from_null() {
    let groups = json!([[{}, {"invisible":true}, {"reaches":null,"invisible":true},
        {"reaches":false}],[],[],[],[],[{"reaches":false,"invisible":true}]]);
    assert_eq!(
        indices(groups.as_array().unwrap()),
        Some(json!({"indices":[[2],[],[],[],[],[0]]}))
    );
    for invalid in [
        json!({"extra":false}),
        json!({"invisible":1}),
        json!({"reaches":"false"}),
    ] {
        let bad = json!([[invalid], [], [], [], [], []]);
        assert!(indices(bad.as_array().unwrap()).is_none());
    }
}
