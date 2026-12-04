//! owner: Figma flow response admission; allowed imports: serde_json;
//! forbidden imports: provider and file I/O;
//! callers/tests: guarded extraction rows route, synthetic Figma flow fetch tests;
//! verification: offline Python fallback/stub parity and source route checks.
use serde_json::{json, Value};

pub(super) fn admit(input: &Value) -> Option<Value> {
    let [error, status_prefix, nodes_are_mapping] = input.as_array()?.as_slice() else {
        return None;
    };
    let error = error.as_bool()?;
    let status_prefix = status_prefix.as_str()?;
    let nodes_are_mapping = nodes_are_mapping.as_bool()?;
    let decision = if error || matches!(status_prefix, "4" | "5") {
        "error"
    } else if nodes_are_mapping {
        "merge"
    } else {
        "malformed"
    };
    Some(json!([decision]))
}
