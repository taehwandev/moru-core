//! owner: Figma next-depth traversal selection; allowed imports: serde_json and collections;
//! forbidden imports: provider and file I/O;
//! callers/tests: guarded extraction rows route, synthetic Figma flow fetch tests;
//! verification: offline Python fallback/stub parity and source route checks.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn select(input: &Value) -> Option<Value> {
    let [targets, visited] = input.as_array()?.as_slice() else {
        return None;
    };
    let mut seen = visited
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()?;
    let mut indices = Vec::new();
    for (index, target) in targets.as_array()?.iter().enumerate() {
        if seen.insert(target.as_str()?) {
            indices.push(index);
        }
    }
    Some(json!(indices))
}
