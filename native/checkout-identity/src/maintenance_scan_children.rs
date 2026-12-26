//! owner: maintenance search-root child selection; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_agent_os_maintenance_policy_native;
//! verification: focused maintenance discovery tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let names = payload.get("names")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=4096).contains(&names.len()) {
        return None;
    }
    let mut indexes = Vec::new();
    for (index, entry) in names.iter().enumerate() {
        let name = entry.as_str()?;
        if name.is_empty() || name.contains('/') || name.contains('\0') {
            return None;
        }
        if !name.starts_with('.') && !matches!(name, "node_modules" | "build" | "dist" | "target") {
            indexes.push(index);
        }
    }
    Some(json!({"indexes": indexes}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_order_and_exact_case() {
        let names = json!([
            "z",
            ".hidden",
            "node_modules",
            "Build",
            "build",
            "dist",
            "target",
            "a"
        ]);
        assert_eq!(
            select(&json!({"names":names})),
            Some(json!({"indexes":[0,3,7]}))
        );
        assert_eq!(select(&json!({"names":["a","../other"]})), None);
        assert_eq!(select(&json!({"names":[false]})), None);
    }
}
