//! owner: admitted review excerpt grouping; allowed imports: serde, serde_json and std;
//! forbidden imports: source, paths, secrets and verification policy;
//! callers/tests: local review packet and contract grouping fixtures;
//! verification: stable groups containing each admitted row exactly once.

use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;

#[derive(Clone, Copy, Deserialize, Eq, Hash, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Role {
    CallContract,
    ConstantDeclaration,
}

#[derive(Clone, Copy, Deserialize, Eq, Hash, PartialEq)]
struct Excerpt(u16, u32, u32, Role);

pub(super) fn project(request: &Value) -> Option<Value> {
    if request.as_object()?.len() != 1 {
        return None;
    }
    let rows = request.get("rows")?.as_array()?;
    if rows.is_empty() || rows.len() > 512 {
        return None;
    }
    let mut groups: Vec<Vec<usize>> = Vec::new();
    let mut indices = HashMap::new();
    for (index, row) in rows.iter().enumerate() {
        let key: Excerpt = serde_json::from_value(row.clone()).ok()?;
        if usize::from(key.0) > index || key.1 == 0 || key.2 < key.1 {
            return None;
        }
        let group = *indices.entry(key).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[group].push(index);
    }
    Some(json!({"groups": groups}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn groups_interleaved_spans_by_first_occurrence_and_distinguishes_roles() {
        assert_eq!(
            project(&json!({"rows": [
                [0, 2, 3, "call_contract"],
                [1, 2, 3, "call_contract"],
                [0, 2, 3, "constant_declaration"],
                [0, 2, 3, "call_contract"],
            ]})),
            Some(json!({"groups": [[0, 3], [1], [2]]}))
        );
    }

    #[test]
    fn declines_invalid_spans_and_types() {
        for row in [
            json!([0, 3, 2, "call_contract"]),
            json!([false, 2, 3, "call_contract"]),
            json!([0, 2, 3, "other"]),
        ] {
            assert!(project(&json!({"rows": [row]})).is_none());
        }
    }
}
