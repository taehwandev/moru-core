//! owner: authored-path classification from admitted Git path lists.
//! allowed imports: JSON and standard collections.
//! forbidden imports: Git, filesystem, subprocesses, admission and attestation.
//! callers/tests: agent_review_commit_range.py via the review-packet probe.
//! verification: ordered path indices across multiple integration parents.

use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn project(input: Value) -> Option<Value> {
    let paths = input.get("changed_paths")?.as_array()?;
    let rows = input.get("parent_differences")?.as_array()?;
    let paths: Vec<&str> = paths.iter().map(Value::as_str).collect::<Option<_>>()?;
    let mut authored: HashSet<&str> = paths.iter().copied().collect();
    for row in rows {
        let differing: HashSet<&str> = row
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        authored.retain(|path| differing.contains(path));
    }
    let indices: Vec<usize> = paths
        .iter()
        .enumerate()
        .filter_map(|(index, path)| authored.contains(path).then_some(index))
        .collect();
    Some(json!({"authored": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn intersects_all_parents_and_preserves_occurrences() {
        let paths = json!(["edited\nname", "side-a", "side-b", "edited\nname"]);
        assert_eq!(
            project(json!({
                "changed_paths": paths,
                "parent_differences": [
                    ["edited\nname", "side-a"], ["side-b", "edited\nname"]
                ]
            })),
            Some(json!({"authored": [0, 3]}))
        );
        assert_eq!(
            project(json!({"changed_paths": paths, "parent_differences": [[]]})),
            Some(json!({"authored": []}))
        );
        assert_eq!(
            project(json!({"changed_paths": paths, "parent_differences": []})),
            Some(json!({"authored": [0, 1, 2, 3]}))
        );
    }
}
