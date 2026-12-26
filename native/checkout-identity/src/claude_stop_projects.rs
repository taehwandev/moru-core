//! owner: Claude Stop project ordering; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_claude_stop_gate;
//! verification: focused Stop gate tests and rustfmt.

use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn select(payload: &Value) -> Option<Value> {
    let projects = payload.get("projects")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=4096).contains(&projects.len()) {
        return None;
    }
    let mut seen = HashSet::new();
    let mut indexes = Vec::new();
    for (index, project) in projects.iter().enumerate() {
        let name = project.as_str()?;
        if name.is_empty() || name.contains('\0') {
            return None;
        }
        if seen.insert(name) {
            indexes.push(index);
        }
    }
    Some(json!({"indexes": indexes}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_occurrence_wins_without_resolving_aliases() {
        let projects = json!(["/z", "/a", "/z", "/a/../z", "/a"]);
        assert_eq!(
            select(&json!({"projects": projects})),
            Some(json!({"indexes":[0,1,3]}))
        );
        assert_eq!(select(&json!({"projects":["/z",null]})), None);
    }
}
