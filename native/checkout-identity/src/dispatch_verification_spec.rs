//! Owner: worker verification declaration validation.
//! Allowed: serde_json. Forbidden: receipts, gate authority, execution and writes.
//! Callers/tests: guarded completion dispatch, workflow_dispatch_verification, stub tests.
//! Verification: strict request shape, Python-compatible ASCII selectors and fallback.

use serde_json::{json, Value};

pub(crate) fn spec(payload: &Value) -> Option<Value> {
    let declaration = payload.get("declaration")?.as_object()?;
    let invalid = || json!({"required": true, "spec": {"invalid": true}});
    if declaration
        .keys()
        .any(|key| !matches!(key.as_str(), "required" | "selectors" | "test_directory"))
    {
        return Some(invalid());
    }
    let required = match declaration.get("required") {
        Some(value) => value.as_bool()?,
        None => true,
    };
    let selectors: &[Value] = match declaration.get("selectors") {
        Some(value) => value.as_array()?,
        None => &[],
    };
    let directory = match declaration.get("test_directory") {
        Some(value) => value.as_str()?,
        None => "tests",
    };
    if selectors.len() > 64
        || directory.is_empty()
        || directory.starts_with('/')
        || directory.split('/').any(|part| part == "..")
    {
        return Some(invalid());
    }
    for selector in selectors {
        let name = selector.as_str()?;
        // Rust's ASCII fast path leaves Python's Unicode identifier rules to Python.
        if !name.is_ascii() {
            return None;
        }
        if name.len() > 240 || !name.split('.').all(identifier) {
            return Some(invalid());
        }
    }
    Some(
        json!({"required": required, "spec": {"selectors": selectors, "test_directory": directory}}),
    )
}

fn identifier(part: &str) -> bool {
    let mut bytes = part.bytes();
    bytes
        .next()
        .is_some_and(|byte| byte == b'_' || byte.is_ascii_alphabetic())
        && bytes.all(|byte| byte == b'_' || byte.is_ascii_alphanumeric())
}
