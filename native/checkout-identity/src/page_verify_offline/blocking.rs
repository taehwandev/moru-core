//! owner: page verification blocking failure selection; allowed imports: JSON values;
//! forbidden imports: reporting, browser, provider, filesystem and network I/O;
//! callers/tests: blocking_failures and focused caller fixtures;
//! verification: unverified and unchecked failures do not block; original rows stay in Python.

use serde_json::Value;

pub(super) fn flags(results: &[Value]) -> Option<Vec<bool>> {
    results
        .iter()
        .map(|result| {
            let row = result.as_object()?;
            if row.get("verdict").and_then(Value::as_str) != Some("fail") {
                return Some(false);
            }
            match row.get("basis") {
                Some(Value::String(basis)) => {
                    Some(!matches!(basis.as_str(), "unverified" | "unchecked"))
                }
                None | Some(Value::Null) => Some(true),
                _ => None,
            }
        })
        .collect()
}
